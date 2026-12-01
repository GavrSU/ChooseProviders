"""Открытый API RouterAI: модели, провайдеры и цены.

HTML-страница остаётся источником только для скорости (её в API нет). Цены,
лимиты, квантование и теги провайдеров берём из:
`GET /api/v1/models/{author}/{slug}/endpoints`.
"""

from __future__ import annotations

import time
from datetime import datetime, timezone
from typing import Callable

import httpx

from ..estimate import parse_size
from ..models import ModelMeta, ProviderQuote
from .base import ParsedModel, ParserError

API_BASE = "https://routerai.ru/api/v1"
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/140.0 Safari/537.36 ChooseProviders/0.2"
)
MILLION = 1_000_000

LogFn = Callable[[str], None]

_FEATURE_LABELS = (
    ("reasoning", "Режим рассуждений"),
    ("include_reasoning", "Режим рассуждений"),
    ("tools", "Вызов инструментов"),
    ("structured_outputs", "Структурированный вывод"),
    ("response_format", "Структурированный вывод"),
)


class RouterAIAPIError(RuntimeError):
    """API временно недоступен или ответил ошибкой."""


class NotChatModel(ParserError):
    """Модель не является текстовой чат-моделью."""


def _format_size(value: int | None) -> str | None:
    if not value:
        return None
    if value >= MILLION:
        text = f"{value / MILLION:.2f}".rstrip("0").rstrip(".")
        return f"{text}M"
    if value >= 1000:
        return f"{round(value / 1000)}K"
    return str(value)


def _per_million(pricing: dict, units: dict, key: str) -> float | None:
    if key not in pricing:
        return None
    if units.get(key) != "token":
        return None
    try:
        return round(float(pricing[key]) * MILLION, 4)
    except (TypeError, ValueError):
        return None


class RouterAIAPI:
    id = "routerai"
    version = "2026-11-30-api"

    def __init__(
        self,
        base_url: str = API_BASE,
        timeout: float = 25.0,
        log: LogFn | None = None,
    ):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.log = log or (lambda _text: None)

    def _get(self, path: str, attempts: int = 3) -> dict:
        last_error: Exception | None = None
        url = f"{self.base_url}{path}"
        for attempt in range(1, attempts + 1):
            try:
                with httpx.Client(
                    follow_redirects=True,
                    timeout=httpx.Timeout(
                        self.timeout, connect=min(10.0, self.timeout)
                    ),
                    headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
                ) as client:
                    response = client.get(url)
                if response.status_code == 404:
                    raise RouterAIAPIError("модель не найдена в API")
                response.raise_for_status()
                return response.json()
            except (httpx.HTTPError, ValueError, KeyError) as exc:
                last_error = exc
                if attempt < attempts:
                    delay = 1.5 * attempt
                    self.log(
                        f"API: {exc.__class__.__name__}, повтор через {delay:.1f} с"
                    )
                    time.sleep(delay)
        raise RouterAIAPIError(f"API RouterAI недоступен: {last_error}")

    def endpoints(self, model_id: str) -> dict:
        payload = self._get(f"/models/{model_id}/endpoints")
        data = payload.get("data")
        if not isinstance(data, dict):
            raise RouterAIAPIError("API вернул ответ без data")
        return data

    def models(self) -> list[dict]:
        payload = self._get("/models")
        data = payload.get("data")
        return data if isinstance(data, list) else []

    @staticmethod
    def _match_endpoint_ids(
        quotes: list[ProviderQuote], html_quotes: list[ProviderQuote] | None
    ) -> None:
        """Подставить endpoint_id из HTML: он нужен для ссылки на скорость."""
        if not html_quotes:
            return
        remaining = list(html_quotes)
        for quote in quotes:
            candidates = [item for item in remaining if item.provider == quote.provider]
            if not candidates:
                continue

            def score(item: ProviderQuote) -> tuple[float, float]:
                distance = abs(item.input_rub - quote.input_rub) + abs(
                    item.output_rub - quote.output_rub
                )
                if quote.quant and item.quant:
                    distance -= 100.0 if quote.quant == item.quant else 0.0
                quote_ctx = parse_size(quote.context)
                item_ctx = parse_size(item.context)
                if quote_ctx and item_ctx and quote_ctx == item_ctx:
                    distance -= 50.0
                return distance, item.input_rub

            best = min(candidates, key=score)
            quote.endpoint_id = best.endpoint_id
            remaining.remove(best)

    def to_parsed(
        self,
        data: dict,
        url: str,
        html_meta: ModelMeta | None = None,
        html_quotes: list[ProviderQuote] | None = None,
    ) -> ParsedModel:
        architecture = data.get("architecture") or {}
        outputs = [str(item) for item in architecture.get("output_modalities") or []]
        if outputs and outputs != ["text"]:
            raise NotChatModel(
                "Модель не является текстовой чат-моделью "
                f"(выход: {', '.join(outputs)})."
            )

        endpoints = data.get("endpoints") or []
        if not endpoints:
            raise ParserError("У модели нет доступных провайдеров")

        quotes: list[ProviderQuote] = []
        for endpoint in endpoints:
            status = int(endpoint.get("status") or 0)
            if status < 0:
                # API помечает endpoint как временно деприоритизированный.
                # На странице модели такие строки не показываются.
                continue
            pricing = endpoint.get("pricing") or {}
            units = endpoint.get("pricing_units") or {}
            input_rub = _per_million(pricing, units, "prompt")
            output_rub = _per_million(pricing, units, "completion")
            if input_rub is None or output_rub is None:
                continue
            context = _format_size(endpoint.get("context_length"))
            quant = str(endpoint.get("quantization") or "").strip().lower()
            quotes.append(
                ProviderQuote(
                    provider=str(endpoint.get("provider_name") or endpoint.get("tag") or "—"),
                    provider_tag=str(endpoint.get("tag") or "") or None,
                    endpoint_id=None,
                    input_rub=input_rub,
                    output_rub=output_rub,
                    cache_read_rub=_per_million(
                        pricing, units, "input_cache_read"
                    ),
                    cache_write_rub=_per_million(
                        pricing, units, "input_cache_write"
                    ),
                    cache_write_1h_rub=_per_million(
                        pricing, units, "input_cache_write_1h"
                    ),
                    context=context,
                    context_length=endpoint.get("context_length"),
                    quant=None if quant in ("", "unknown") else quant,
                    status=status,
                    preferred=bool(endpoint.get("preferred")),
                    max_completion_tokens=endpoint.get("max_completion_tokens"),
                    max_prompt_tokens=endpoint.get("max_prompt_tokens"),
                    supported_parameters=list(endpoint.get("supported_parameters") or []),
                )
            )
        if not quotes:
            raise ParserError("API не дал ни одной цены за токены")

        self._match_endpoint_ids(quotes, html_quotes)

        # У RouterAI бывают одинаковые display-name у разных tag
        # (OpenAI и OpenAI/priority). Делаем подпись уникальной, чтобы
        # таблица, история и выбор провайдера не схлопывали строки.
        name_counts: dict[str, int] = {}
        for quote in quotes:
            name_counts[quote.provider] = name_counts.get(quote.provider, 0) + 1
        for quote in quotes:
            if name_counts.get(quote.provider, 0) <= 1:
                continue
            tag = quote.provider_tag or ""
            suffix = tag.split("/", 1)[1] if "/" in tag else ""
            if suffix:
                quote.provider = f"{quote.provider} · {suffix}"

        model_id = str(data.get("id") or "").strip()
        api_name = str(data.get("name") or "").strip()
        developer = None
        title = api_name
        if ": " in api_name:
            developer, title = api_name.split(": ", 1)

        preferred = next((q for q in quotes if q.preferred), quotes[0])
        released = None
        created = data.get("created")
        if isinstance(created, (int, float)) and created > 0:
            released = datetime.fromtimestamp(
                created, tz=timezone.utc
            ).date().isoformat()

        features = [
            label
            for key, label in _FEATURE_LABELS
            if key in preferred.supported_parameters
        ]
        first_pricing = endpoints[0].get("pricing") or {}
        if "input_cache_read" in first_pricing:
            features.append("Кэш промпта")
        if "web_search" in first_pricing:
            features.append("Веб-поиск")

        # HTML нужен только для скорости: её в API нет.
        meta = ModelMeta(
            key=f"routerai:{model_id}",
            title=title or model_id,
            developer=developer,
            url=url,
            model_id=model_id,
            released=released,
            context_window=preferred.context,
            output_limit=_format_size(preferred.max_completion_tokens),
            speed_tps=html_meta.speed_tps if html_meta else None,
            ttft_s=html_meta.ttft_s if html_meta else None,
            features=list(dict.fromkeys(features)),
            modalities_in=list(architecture.get("input_modalities") or []),
            modalities_out=list(architecture.get("output_modalities") or []),
        )
        return ParsedModel(meta=meta, quotes=quotes, warnings=[])
