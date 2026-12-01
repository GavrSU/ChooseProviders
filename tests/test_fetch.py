from __future__ import annotations

from chooseproviders.config import AppConfig
from chooseproviders.fetch import Fetcher, looks_truncated
from chooseproviders.models import ModelMeta, ProviderQuote, Snapshot, utcnow
from chooseproviders.parsers.base import ParsedModel
from chooseproviders.parsers.routerai_api import RouterAIAPI
from chooseproviders.store import Store

MODEL_KEY = "fake:model"


class FakeParser:
    id = "fake"
    version = "1"
    title = "Fake"

    def __init__(self, count: int):
        self.count = count

    def model_key_for_url(self, url: str) -> str:
        return MODEL_KEY

    def parse(self, html: str, url: str) -> ParsedModel:
        meta = ModelMeta(key=MODEL_KEY, title="Fake Model", url=url)
        quotes = [
            ProviderQuote(
                provider=f"Provider {index}",
                endpoint_id=str(index),
                input_rub=1.0 + index,
                output_rub=10.0,
            )
            for index in range(self.count)
        ]
        return ParsedModel(meta=meta, quotes=quotes, warnings=[])

    def speed_url(self, url: str, endpoint_id: str) -> str:
        return f"{url}/speed/{endpoint_id}"

    def parse_speed(self, html: str) -> float:
        return 100.0


def make_snapshot(count: int = 12) -> Snapshot:
    meta = ModelMeta(key=MODEL_KEY, title="Fake Model", url="https://example.com/model")
    snapshot = Snapshot(
        model_key=MODEL_KEY,
        source="fake",
        url=meta.url,
        fetched_at=utcnow(),
        parser_version="1",
        author="test",
        meta=meta,
        quotes=[
            ProviderQuote(provider=f"Provider {index}", input_rub=1.0 + index, output_rub=10.0)
            for index in range(count)
        ],
    )
    snapshot.ensure_id()
    return snapshot


def test_looks_truncated_threshold():
    assert looks_truncated(5, 46)
    assert looks_truncated(5, 10)
    assert not looks_truncated(6, 10)
    assert not looks_truncated(2, 3)


def test_partial_page_is_not_saved(tmp_path, monkeypatch):
    store = Store(tmp_path / "prices.db")
    store.add_snapshot(make_snapshot(12))

    parser = FakeParser(3)
    monkeypatch.setattr("chooseproviders.fetch.parser_for_url", lambda url: parser)
    fetcher = Fetcher(store, AppConfig(watchlist=[], server_enabled=False))
    monkeypatch.setattr(fetcher, "_download", lambda url: "<html></html>")

    result = fetcher.fetch("https://example.com/model", force=True)

    assert result.status == "error"
    assert "неполный" in result.message
    assert store.count_snapshots(MODEL_KEY) == 1
    latest = store.latest(MODEL_KEY)
    assert latest is not None
    assert len(latest.quotes) == 12


def test_speeds_are_fetched_once_and_cached(tmp_path, monkeypatch):
    store = Store(tmp_path / "prices.db")
    parser = FakeParser(3)
    monkeypatch.setattr("chooseproviders.fetch.parser_for_url", lambda url: parser)
    fetcher = Fetcher(store, AppConfig(watchlist=[], server_enabled=False))
    calls: list[str] = []

    def download(url: str, attempts: int = 3, timeout: float = 25.0) -> str:
        calls.append(url)
        return "<html></html>"

    monkeypatch.setattr(fetcher, "_download", download)

    result = fetcher.fetch("https://example.com/model", force=True)
    assert result.status == "fetched"
    assert store.provider_speeds(MODEL_KEY, ["0", "1", "2"]) == {
        "0": 100.0,
        "1": 100.0,
        "2": 100.0,
    }
    assert len([url for url in calls if "/speed/" in url]) == 3

    # второй раз скорость берётся из кэша, страницы провайдеров не качаются
    calls.clear()
    fetcher.fetch("https://example.com/model", force=True)
    assert [url for url in calls if "/speed/" in url] == []

class FakeRouterAIParser(FakeParser):
    id = "routerai"

    def model_key_for_url(self, url: str) -> str:
        return "routerai:author/model"

    def parse(self, html: str, url: str) -> ParsedModel:
        meta = ModelMeta(
            key="routerai:author/model",
            title="API Model",
            url=url,
            speed_tps=123.0,
        )
        quote = ProviderQuote(
            provider="Provider 0",
            endpoint_id="42",
            input_rub=1.0,
            output_rub=10.0,
        )
        return ParsedModel(meta=meta, quotes=[quote], warnings=[])


class FakeAPI(RouterAIAPI):
    version = "api-test"

    def __init__(self):
        pass

    def endpoints(self, model_id: str) -> dict:
        return {
            "id": "author/model",
            "name": "Author: API Model",
            "created": 1790000000,
            "architecture": {
                "input_modalities": ["text", "image", "file"],
                "output_modalities": ["text"],
            },
            "endpoints": [
                {
                    "provider_name": "Provider 0",
                    "tag": "provider-0",
                    "status": 0,
                    "preferred": True,
                    "context_length": 200000,
                    "max_completion_tokens": 32000,
                    "supported_parameters": ["tools"],
                    "pricing": {"prompt": 0.000002, "completion": 0.000005},
                    "pricing_units": {"prompt": "token", "completion": "token"},
                }
            ],
        }

def test_routerai_fetch_uses_api_prices_and_html_speed(tmp_path, monkeypatch):
    store = Store(tmp_path / "prices.db")
    parser = FakeRouterAIParser(1)
    monkeypatch.setattr("chooseproviders.fetch.parser_for_url", lambda url: parser)
    fetcher = Fetcher(
        store,
        AppConfig(watchlist=[], server_enabled=False),
        api=FakeAPI(),
    )
    monkeypatch.setattr(
        fetcher, "_download", lambda url, attempts=3, timeout=25.0: "<html></html>"
    )

    result = fetcher.fetch("https://routerai.ru/models/author/model", force=True)

    assert result.status == "fetched"
    snapshot = result.snapshot
    assert snapshot is not None
    assert snapshot.quotes[0].input_rub == 2.0
    assert snapshot.quotes[0].output_rub == 5.0
    assert snapshot.quotes[0].provider_tag == "provider-0"
    assert snapshot.quotes[0].endpoint_id == "42"
    assert snapshot.meta.speed_tps == 123.0
    assert store.provider_speeds("routerai:author/model", ["42"]) == {"42": 100.0}
