from __future__ import annotations

from pathlib import Path

import pytest

from chooseproviders.models import Snapshot, utcnow
from chooseproviders.parsers import parser_for_url
from chooseproviders.parsers.routerai import RouterAIParser, parse_rub

FIXTURE = Path(__file__).parent / "fixtures" / "routerai_model.html"
URL = "https://routerai.ru/models/deepseek/deepseek-v4.1-flash-1017"


@pytest.fixture(scope="module")
def parsed():
    html = FIXTURE.read_text(encoding="utf-8")
    return RouterAIParser().parse(html, URL)


def test_matches():
    parser = RouterAIParser()
    assert parser.matches(URL)
    assert parser.matches("https://routerai.ru/models/openai/gpt-5.3-codex")
    assert not parser.matches("https://routerai.ru/models")
    assert not parser.matches("https://example.com/models/a/b")


def test_model_key_from_url():
    parser = parser_for_url(URL)
    assert parser.model_key_for_url(URL) == "routerai:deepseek/deepseek-v4.1-flash-1017"


def test_meta(parsed):
    meta = parsed.meta
    assert meta.title == "DeepSeek V4.1 Flash 1017"
    assert meta.developer == "DeepSeek"
    assert meta.model_id == "deepseek/deepseek-v4.1-flash-1017"
    assert meta.context_window == "1M"
    assert meta.output_limit == "393K"
    assert meta.released == "2026-10-17"
    assert meta.speed_tps == 157
    assert meta.ttft_s == 0.9
    assert "Вызов инструментов" in meta.features
    assert meta.modalities_in == ["Текст", "Изображения"]


def test_quotes(parsed):
    quotes = parsed.quotes
    assert len(quotes) == 46
    cheapest = min(quotes, key=lambda q: q.input_rub)
    assert cheapest.provider == "Wafer"
    assert cheapest.input_rub == 4.24
    assert cheapest.output_rub == 58
    assert cheapest.cache_read_rub == 1.18
    assert cheapest.context == "1M"
    assert cheapest.quant == "mxfp4"

    sail = next(q for q in quotes if q.provider == "Sail Research")
    assert (sail.input_rub, sail.output_rub, sail.cache_read_rub) == (4.71, 11, 0.82)

    selectel = next(q for q in quotes if q.provider == "Selectel")
    assert selectel.input_rub == 271
    assert selectel.output_rub == 543


def test_all_prices_positive(parsed):
    assert all(q.input_rub > 0 and q.output_rub > 0 for q in parsed.quotes)


def test_speed_url():
    parser = RouterAIParser()
    assert parser.speed_url(URL, "4870") == f"{URL}/providers/4870"
    assert parser.speed_url(URL + "/", "4870") == f"{URL}/providers/4870"
    assert parser.speed_url(URL, "") is None


def test_parse_speed():
    html = """
    <div class="provider-modal__stat">
      <span class="provider-modal__stat-label">Скорость</span>
      <span class="provider-modal__stat-value">134 ток/с</span>
      <span class="provider-modal__stat-note">медиана за 7 дней</span>
    </div>
    <div class="provider-modal__stat">
      <span class="provider-modal__stat-label">Контекст</span>
      <span class="provider-modal__stat-value">1M</span>
    </div>
    """
    parser = RouterAIParser()
    assert parser.parse_speed(html) == 134.0
    assert parser.parse_speed('<div class="provider-modal__stat"></div>') is None
    assert parser.parse_speed("<html></html>") is None


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("4,24 ₽", 4.24),
        ("11 ₽", 11.0),
        ("1 234,56 ₽", 1234.56),
        ("1\u00a0234\u00a0567,5 ₽", 1234567.5),
        ("—", None),
        ("не поддерживается", None),
        ("", None),
    ],
)
def test_parse_rub(raw, expected):
    assert parse_rub(raw) == expected


def test_snapshot_id_is_stable(parsed):
    def build() -> Snapshot:
        return Snapshot(
            model_key=parsed.meta.key,
            source="routerai",
            url=URL,
            fetched_at=utcnow(),
            parser_version="1",
            author="test",
            meta=parsed.meta,
            quotes=[q.model_copy() for q in parsed.quotes],
        )

    first, second = build(), build()
    assert first.compute_id() == second.compute_id()
    assert len(first.compute_id()) == 32

    changed = build()
    changed.quotes[0].input_rub += 1
    assert changed.compute_id() != first.compute_id()
