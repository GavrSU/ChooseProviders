"""Автозаполнение модели OpenCode по данным API RouterAI.

Новая модель должна запускаться без ручной возни: id, название, контекст,
выход, цены (включая запись в кэш) и возможности берутся из API. Поля, которых
в API нет, остаются пустыми и в JSON не попадают.
"""

from __future__ import annotations

from . import opencode
from .estimate import (
    DEFAULT_CONTEXT,
    SCENARIO_BY_KEY,
    TYPICAL_OUTPUT,
    best,
    parse_size,
    workload_from_limits,
)
from .models import ProviderQuote, Snapshot

ROUTERAI_BASE_URL = "https://routerai.ru/api/v1"
ROUTERAI_PACKAGE = "aisdk:@ai-sdk/openai-compatible"


def model_id_for(snapshot: Snapshot) -> str:
    """ID внутри провайдера: `deepseek/deepseek-v4.1-flash-1017`."""
    if snapshot.meta.model_id:
        return snapshot.meta.model_id
    return snapshot.model_key.split(":", 1)[-1]


def provider_id_for(providers: dict) -> str:
    """Провайдер, к которому добавлять модель routerai."""
    for provider_id, provider in providers.items():
        if not isinstance(provider, dict):
            continue
        settings = opencode.provider_settings(provider)
        if str(settings.get("baseURL") or "").lower().find("routerai.ru") >= 0:
            return provider_id
        if provider_id == "routerai" or str(provider.get("name") or "").lower() == "routerai":
            return provider_id
    return "routerai"


def default_routerai_provider() -> dict:
    return {
        "name": "RouterAI",
        "package": ROUTERAI_PACKAGE,
        "settings": {
            "baseURL": ROUTERAI_BASE_URL,
            "apiKey": "{env:ROUTERAI_API_KEY}",
        },
        "models": {},
    }


def _pin_matches(quote: ProviderQuote, pin: str) -> bool:
    """pin в OpenCode — это tag API, но старые конфиги хранили имя провайдера."""
    if quote.provider_tag and quote.provider_tag == pin:
        return True
    return opencode.slug(quote.provider) == opencode.slug(pin)


def _quote_tag(quote: ProviderQuote) -> str:
    return quote.provider_tag or opencode.slug(quote.provider)


_MODALITIES = {
    "text": "text",
    "image": "image",
    "audio": "audio",
    "video": "video",
    "file": "pdf",
    "pdf": "pdf",
}


def opencode_modalities(items: list[str]) -> list[str]:
    """Русские/серверные модальности -> значения, которые понимает OpenCode."""
    result: list[str] = []
    for item in items:
        mapped = _MODALITIES.get(str(item).strip().lower())
        if mapped and mapped not in result:
            result.append(mapped)
    return result


def _tools_supported(quote: ProviderQuote | None) -> bool:
    if quote is None or not quote.supported_parameters:
        return True
    return "tools" in quote.supported_parameters


def pick_quote(snapshot: Snapshot, pin: str | None = None) -> ProviderQuote | None:
    """Цена, которую ставить в cost: выбранный провайдер или лучший по сессии."""
    if pin:
        for quote in snapshot.quotes:
            if _pin_matches(quote, pin):
                return quote
    page_context = parse_size(snapshot.meta.context_window)
    page_output = parse_size(snapshot.meta.output_limit)
    workload, _source = workload_from_limits(None, None, page_context, page_output)
    item = best(snapshot.quotes, workload, SCENARIO_BY_KEY["normal"])
    if item is not None:
        for quote in snapshot.quotes:
            if quote.provider == item.provider:
                return quote
    return snapshot.cheapest_input()


def build_model(snapshot: Snapshot, pin: str | None = None) -> dict:
    """Собрать запись модели так, как её ждёт конфиг OpenCode."""
    model: dict = {}
    title = (snapshot.meta.title or "").strip()
    if title:
        model["name"] = title

    quote = pick_quote(snapshot, pin)
    if pin:
        tag = _quote_tag(quote) if quote is not None else opencode.slug(pin)
        model["body"] = {"provider": {"only": [tag]}}

    context = parse_size(snapshot.meta.context_window)
    if quote is not None and quote.context_length:
        context = quote.context_length
    output = parse_size(snapshot.meta.output_limit)
    if output is None and quote is not None and quote.max_completion_tokens:
        output = quote.max_completion_tokens
    if context and output:
        # OpenCode требует оба поля limit; частичный объект невалиден.
        model["limit"] = {"context": context, "output": output}

    if quote is not None:
        model["cost"] = {
            "input": round(quote.input_rub, 2),
            "output": round(quote.output_rub, 2),
        }
        if quote.cache_read_rub is not None:
            model["cost"]["cache_read"] = round(quote.cache_read_rub, 2)
        if quote.cache_write_rub is not None:
            model["cost"]["cache_write"] = round(quote.cache_write_rub, 2)
        if pin is None:
            model["body"] = {"provider": {"only": [_quote_tag(quote)]}}

    capabilities: dict = {"tools": _tools_supported(quote)}
    modalities_in = opencode_modalities(snapshot.meta.modalities_in)
    modalities_out = opencode_modalities(snapshot.meta.modalities_out)
    if modalities_in:
        capabilities["input"] = modalities_in
    if modalities_out:
        capabilities["output"] = modalities_out
    model["capabilities"] = capabilities
    return model


def ensure_model(
    providers: dict, snapshot: Snapshot, pin: str | None = None
) -> tuple[str, str, dict]:
    """Найти или создать провайдера и модель. Вернуть (provider_id, model_id, model)."""
    provider_id = provider_id_for(providers)
    provider = providers.get(provider_id)
    if not isinstance(provider, dict):
        provider = default_routerai_provider()
        providers[provider_id] = provider
    models = provider.get("models")
    if not isinstance(models, dict):
        models = {}
        provider["models"] = models
    model_id = model_id_for(snapshot)
    model = models.get(model_id)
    if not isinstance(model, dict):
        model = build_model(snapshot, pin)
        models[model_id] = model
    return provider_id, model_id, model


def default_context(snapshot: Snapshot) -> int:
    return parse_size(snapshot.meta.context_window) or DEFAULT_CONTEXT


def default_output(snapshot: Snapshot) -> int:
    return parse_size(snapshot.meta.output_limit) or TYPICAL_OUTPUT


def site_defaults(snapshot: Snapshot, pin: str | None = None) -> dict:
    """Значения, которые страница/программа считают правильными для модели."""
    quote = pick_quote(snapshot, None)
    best_quote = quote
    output = parse_size(snapshot.meta.output_limit)
    if output is None and best_quote is not None:
        output = best_quote.max_completion_tokens
    context = parse_size(snapshot.meta.context_window)
    if best_quote is not None and best_quote.context_length:
        context = best_quote.context_length
    return {
        "name": (snapshot.meta.title or "").strip() or None,
        "pin": _quote_tag(best_quote) if best_quote is not None else None,
        "context": context,
        "output": output,
        "tools": _tools_supported(best_quote),
        "modalities_in": opencode_modalities(snapshot.meta.modalities_in) or None,
        "modalities_out": opencode_modalities(snapshot.meta.modalities_out) or None,
        "cost": build_model(snapshot, pin).get("cost", {}),
        "release_date": snapshot.meta.released,
    }
