from __future__ import annotations

import time

import pytest

from chooseproviders.models import ProviderQuote
from chooseproviders.summary import (
    LIMITS,
    SORT_INTELLIGENCE,
    BestPrice,
    SummaryRow,
    best_price,
    build_summary,
    fill_cost,
    load_cache,
    prices_for,
    quotes_from_endpoints,
    reference_fill_cost,
    save_cache,
    sort_rows,
)


def quote(
    provider: str,
    input_rub: float,
    output_rub: float,
    context: int | None = None,
    cache_read: float | None = None,
    cache_write: float | None = None,
) -> ProviderQuote:
    return ProviderQuote(
        provider=provider,
        input_rub=input_rub,
        output_rub=output_rub,
        cache_read_rub=cache_read,
        cache_write_rub=cache_write,
        context_length=context,
    )


def make_rows() -> list[SummaryRow]:
    return [
        SummaryRow(
            "routerai:a",
            "Zeta",
            "Zed",
            20.0,
            None,
            prices={1_000_000: BestPrice(100.0, "A", 1_048_576)},
        ),
        SummaryRow(
            "routerai:b",
            "Alpha",
            "Al",
            40.0,
            None,
            prices={1_000_000: BestPrice(200.0, "B", 1_048_576)},
        ),
        SummaryRow(
            "routerai:c",
            "Beta",
            None,
            None,
            None,
            prices={1_000_000: BestPrice(50.0, "C", 1_048_576)},
        ),
    ]


def test_fast_fill_cost_matches_main_formula():
    sample = quote("A", 5.88, 35.30, 1_048_576, 0.353, 8.83)
    for limit in LIMITS:
        assert fill_cost(sample, limit) == pytest.approx(
            reference_fill_cost(sample, limit)
        )


def test_best_price_respects_context_limit():
    small = quote("Small", 0.1, 0.1, 300_000)
    big = quote("Big", 10.0, 10.0, 1_048_576)
    assert best_price([small, big], 200_000).provider == "Small"
    assert best_price([small, big], 500_000).provider == "Big"
    assert best_price([small, big], 1_000_000).provider == "Big"
    assert best_price([small], 1_000_000) is None


def test_prices_for_collects_each_supported_limit():
    big = quote("Big", 10.0, 10.0, 1_048_576)
    prices = prices_for([big])
    assert set(prices) == set(LIMITS)


def test_sort_by_price_puts_missing_price_last():
    rows = make_rows()
    assert [row.title for row in sort_rows(rows, 1_000_000)] == [
        "Beta",
        "Zeta",
        "Alpha",
    ]


def test_sort_by_intelligence_uses_ratio_and_bounds():
    rows = make_rows()
    # 100/20 = 5, 200/40 = 5 -> при равенстве решает цена (100 < 200)
    assert [row.title for row in sort_rows(rows, 1_000_000, SORT_INTELLIGENCE)] == [
        "Zeta",
        "Alpha",
    ]
    assert [
        row.title
        for row in sort_rows(rows, 1_000_000, SORT_INTELLIGENCE, 30.0, 50.0)
    ] == ["Alpha"]
    assert sort_rows(rows, 1_000_000, SORT_INTELLIGENCE, 90.0, 100.0) == []


def test_quotes_from_endpoints_skips_disabled_and_missing_prices():
    data = {
        "endpoints": [
            {
                "provider_name": "Off",
                "status": -1,
                "pricing": {"prompt": 0.000001, "completion": 0.000002},
                "pricing_units": {"prompt": "token", "completion": "token"},
            },
            {
                "provider_name": "NoPrice",
                "status": 0,
                "pricing": {"prompt": 0.000001},
                "pricing_units": {"prompt": "token"},
            },
            {
                "provider_name": "Good",
                "status": 0,
                "context_length": 1_000_000,
                "pricing": {
                    "prompt": 0.000005,
                    "completion": 0.00002,
                    "input_cache_read": 0.0000003,
                },
                "pricing_units": {
                    "prompt": "token",
                    "completion": "token",
                    "input_cache_read": "token",
                },
            },
        ]
    }
    quotes = quotes_from_endpoints(data)
    assert [item.provider for item in quotes] == ["Good"]
    assert quotes[0].context_length == 1_000_000
    assert quotes[0].cache_read_rub == pytest.approx(0.3)


def test_cache_roundtrip(tmp_path):
    rows = make_rows()
    rows[1].intelligence = 32.6
    rows[1].intel_at = 123.5
    rows[1].inputs = ["text", "image"]
    path = tmp_path / "summary.json"
    save_cache(rows, 999.0, path)

    loaded, updated = load_cache(path)
    assert updated == 999.0
    assert len(loaded) == 3
    alpha = next(row for row in loaded if row.title == "Alpha")
    assert alpha.intelligence == 32.6
    assert alpha.intel_at == 123.5
    assert alpha.inputs == ["text", "image"]
    assert alpha.prices[1_000_000].provider == "B"


class FakeResponse:
    text = (
        '<span class="model-compare__model-author">эта модель</span>'
        '<td data-column="aa_intelligence_index" data-value="32.6">32,6</td>'
    )

    def raise_for_status(self) -> None:
        return None


class FakeClient:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def get(self, url: str) -> FakeResponse:
        self.calls.append(url)
        return FakeResponse()


class FakeAPI:
    def __init__(self) -> None:
        self.models_data = [
            {
                "id": "vendor/chat",
                "name": "Vendor: Chat Model",
                "context_length": 1_000_000,
                "architecture": {
                    "input_modalities": ["text", "image"],
                    "output_modalities": ["text"],
                },
            },
            {
                "id": "vendor/image",
                "name": "Vendor: Image Model",
                "context_length": 32_000,
                "architecture": {
                    "input_modalities": ["text"],
                    "output_modalities": ["image"],
                },
            },
        ]
        self.endpoints_data = {
            "vendor/chat": {
                "endpoints": [
                    {
                        "provider_name": "Cheap",
                        "status": 0,
                        "context_length": 1_000_000,
                        "pricing": {"prompt": 0.000001, "completion": 0.000001},
                        "pricing_units": {
                            "prompt": "token",
                            "completion": "token",
                        },
                    },
                    {
                        "provider_name": "Pricey",
                        "status": 0,
                        "context_length": 1_000_000,
                        "pricing": {"prompt": 0.00001, "completion": 0.00001},
                        "pricing_units": {
                            "prompt": "token",
                            "completion": "token",
                        },
                    },
                ]
            }
        }

    def models(self) -> list[dict]:
        return self.models_data

    def endpoints(self, model_id: str) -> dict:
        return self.endpoints_data[model_id]


def test_build_summary_filters_non_chat_and_fetches_intelligence():
    api = FakeAPI()
    client = FakeClient()
    rows = build_summary(api=api, client=client, max_workers=2)

    assert [row.title for row in rows] == ["Chat Model"]
    row = rows[0]
    assert row.developer == "Vendor"
    assert row.intelligence == 32.6
    assert row.inputs == ["text", "image"]
    assert row.key == "routerai:vendor/chat"
    assert row.prices[1_000_000].provider == "Cheap"
    assert client.calls == ["https://routerai.ru/models/vendor/chat"]


def test_build_summary_reuses_fresh_cached_intelligence():
    api = FakeAPI()
    client = FakeClient()
    previous = [
        SummaryRow(
            "routerai:vendor/chat",
            "Chat Model",
            "Vendor",
            11.0,
            time.time(),
        )
    ]
    rows = build_summary(
        api=api, previous=previous, client=client, max_workers=2
    )
    assert rows[0].intelligence == 11.0
    assert client.calls == []
