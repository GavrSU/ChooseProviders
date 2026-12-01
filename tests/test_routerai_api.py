from __future__ import annotations

import pytest

from chooseproviders import opencode_fill
from chooseproviders.models import ModelMeta, ProviderQuote
from chooseproviders.parsers.routerai_api import NotChatModel, RouterAIAPI

URL = "https://routerai.ru/models/anthropic/claude-sonnet-5.5"

DATA = {
    "id": "anthropic/claude-sonnet-5.5",
    "name": "Anthropic: Claude Sonnet 5.5",
    "created": 1790618686,
    "architecture": {
        "input_modalities": ["text", "image", "file"],
        "output_modalities": ["text"],
    },
    "endpoints": [
        {
            "provider_name": "Anthropic",
            "tag": "anthropic",
            "country": "us",
            "context_length": 1_000_000,
            "max_completion_tokens": 128_000,
            "quantization": "unknown",
            "status": 0,
            "preferred": True,
            "supported_parameters": ["reasoning", "tools", "structured_outputs"],
            "pricing": {
                "prompt": 0.00021391032,
                "completion": 0.0010695516,
                "input_cache_read": 0.000010695516,
                "input_cache_write": 0.0002673879,
                "input_cache_write_1h": 0.00042782064,
                "web_search": 1.0695516,
            },
            "pricing_units": {
                "prompt": "token",
                "completion": "token",
                "input_cache_read": "token",
                "input_cache_write": "token",
                "input_cache_write_1h": "token",
                "web_search": "request",
            },
            "variable_pricings": [],
        },
        {
            "provider_name": "Old Provider",
            "tag": "old",
            "status": -5,
            "pricing": {"prompt": 0.1, "completion": 0.2},
            "pricing_units": {"prompt": "token", "completion": "token"},
        },
    ],
}


def test_api_maps_prices_cache_write_and_tags():
    parsed = RouterAIAPI().to_parsed(DATA, URL)
    assert parsed.meta.key == "routerai:anthropic/claude-sonnet-5.5"
    assert parsed.meta.title == "Claude Sonnet 5.5"
    assert parsed.meta.developer == "Anthropic"
    assert parsed.meta.context_window == "1M"
    assert parsed.meta.output_limit == "128K"
    assert parsed.meta.modalities_in == ["text", "image", "file"]
    assert len(parsed.quotes) == 1  # отрицательный status отброшен

    quote = parsed.quotes[0]
    assert quote.provider_tag == "anthropic"
    assert quote.input_rub == 213.9103
    assert quote.output_rub == 1069.5516
    assert quote.cache_read_rub == 10.6955
    assert quote.cache_write_rub == 267.3879
    assert quote.cache_write_1h_rub == 427.8206
    assert quote.preferred is True
    assert quote.context == "1M"
    assert quote.max_completion_tokens == 128_000


def test_api_rejects_non_chat_models():
    data = {
        "id": "microsoft/mai-image-2.7",
        "name": "Microsoft: MAI-Image-2.7",
        "architecture": {"output_modalities": ["image"]},
        "endpoints": [{"pricing": {"prompt": 0.1}, "pricing_units": {"prompt": "token"}}],
    }
    with pytest.raises(NotChatModel):
        RouterAIAPI().to_parsed(data, "https://routerai.ru/models/microsoft/mai-image-2.7")


def test_api_matches_html_endpoint_ids():
    html_quotes = [
        ProviderQuote(
            provider="Anthropic",
            endpoint_id="4534",
            input_rub=213.0,
            output_rub=1069.0,
            quant=None,
        )
    ]
    parsed = RouterAIAPI().to_parsed(DATA, URL, html_quotes=html_quotes)
    assert parsed.quotes[0].endpoint_id == "4534"


def test_opencode_fill_uses_api_fields():
    parsed = RouterAIAPI().to_parsed(DATA, URL)
    model = opencode_fill.build_model(parsed, None)
    assert model["cost"]["cache_write"] == 267.39
    assert model["body"]["provider"]["only"] == ["anthropic"]
    assert model["capabilities"]["input"] == ["text", "image", "pdf"]
    assert model["capabilities"]["output"] == ["text"]
    assert model["capabilities"]["tools"] is True
    assert model["limit"] == {"context": 1_000_000, "output": 128_000}
