"""Сводка по всем моделям RouterAI: лучший провайдер и Intelligence Index.

Только чтение открытого API и публичных страниц сайта. Ничего не отправляется
в mesh-сеть или на телефон — результат лежит в локальном файле кэша.

Для каждого лимита контекста (200K, 500K, 1M) считаем нашу метрику
«заполнить 1M новых токенов» и берём самого дешёвого провайдера, который
этот лимит поддерживает.
"""

from __future__ import annotations

import json
import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from typing import Callable, Iterable

import httpx

from .config import data_dir
from .estimate import (
    FILL_TARGET,
    MILLION,
    SCENARIO_BY_KEY,
    TYPICAL_OUTPUT,
    Workload,
    _fill_windows,
    _totals,
    target_estimate,
)
from .models import ProviderQuote
from .parsers.routerai_api import (
    USER_AGENT,
    RouterAIAPI,
    RouterAIAPIError,
    _per_million,
)

LIMITS = (200_000, 500_000, 1_000_000)
LIMIT_LABELS = {200_000: "200K", 500_000: "500K", 1_000_000: "1M"}
SITE_BASE = "https://routerai.ru"
KEEP = 0.15
SCENARIO = SCENARIO_BY_KEY["normal"]

CACHE_VERSION = 1
CACHE_TTL_SECONDS = 24 * 3600
INTEL_TTL_SECONDS = 30 * 24 * 3600

SORT_PRICE = "price"
SORT_INTELLIGENCE = "intelligence"

MODALITY_LABELS = {
    "text": "текст",
    "image": "картинки",
    "file": "файлы",
    "audio": "аудио",
    "video": "видео",
}

_INTELLIGENCE_RE = re.compile(
    r"эта модель.*?data-column=\"aa_intelligence_index\"[^>]*"
    r"data-value=\"([0-9]+(?:\.[0-9]+)?)\"",
    re.S,
)

LogFn = Callable[[str], None]


@dataclass(frozen=True)
class BestPrice:
    """Лучшая цена заполнения 1M нового контекста при лимите."""

    price: float
    provider: str
    context: int


@dataclass
class SummaryRow:
    key: str
    title: str
    developer: str | None
    intelligence: float | None
    intel_at: float | None
    inputs: list[str] = field(default_factory=list)
    outputs: list[str] = field(default_factory=list)
    context: int | None = None
    providers: int = 0
    prices: dict[int, BestPrice] = field(default_factory=dict)

    @property
    def model_id(self) -> str:
        return self.key.split(":", 1)[1] if ":" in self.key else self.key

    @property
    def site_url(self) -> str:
        return f"{SITE_BASE}/models/{self.model_id}"

    def price_at(self, limit: int) -> float | None:
        item = self.prices.get(limit)
        return item.price if item else None

    def provider_at(self, limit: int) -> str | None:
        item = self.prices.get(limit)
        return item.provider if item else None

    def per_intelligence(self, limit: int) -> float | None:
        price = self.price_at(limit)
        if price is None or not self.intelligence:
            return None
        return price / self.intelligence

    def to_dict(self) -> dict:
        return {
            "key": self.key,
            "title": self.title,
            "developer": self.developer,
            "intelligence": self.intelligence,
            "intel_at": self.intel_at,
            "inputs": list(self.inputs),
            "outputs": list(self.outputs),
            "context": self.context,
            "providers": self.providers,
            "prices": {
                str(limit): {
                    "price": item.price,
                    "provider": item.provider,
                    "context": item.context,
                }
                for limit, item in self.prices.items()
            },
        }

    @classmethod
    def from_dict(cls, raw: dict) -> "SummaryRow":
        prices: dict[int, BestPrice] = {}
        for limit, item in (raw.get("prices") or {}).items():
            try:
                number = int(limit)
            except (TypeError, ValueError):
                continue
            prices[number] = BestPrice(
                price=float(item.get("price") or 0),
                provider=str(item.get("provider") or "—"),
                context=int(item.get("context") or 0),
            )
        return cls(
            key=str(raw.get("key") or ""),
            title=str(raw.get("title") or ""),
            developer=raw.get("developer"),
            intelligence=_maybe_float(raw.get("intelligence")),
            intel_at=_maybe_float(raw.get("intel_at")),
            inputs=[str(item) for item in raw.get("inputs") or []],
            outputs=[str(item) for item in raw.get("outputs") or []],
            context=int(raw["context"]) if raw.get("context") else None,
            providers=int(raw.get("providers") or 0),
            prices=prices,
        )


def _maybe_float(value) -> float | None:
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _is_chat(model: dict) -> bool:
    architecture = model.get("architecture") or {}
    outputs = [str(item) for item in architecture.get("output_modalities") or []]
    return outputs == ["text"]


def modalities(model: dict) -> list[str]:
    architecture = model.get("architecture") or {}
    return [str(item) for item in architecture.get("input_modalities") or []]


def modality_text(items: Iterable[str]) -> str:
    labels = [MODALITY_LABELS.get(item, item) for item in items]
    return ", ".join(dict.fromkeys(label for label in labels if label))


def quotes_from_endpoints(data: dict) -> list[ProviderQuote]:
    """Провайдеры и цены из ответа `GET /models/{id}/endpoints`."""
    quotes: list[ProviderQuote] = []
    for endpoint in data.get("endpoints") or []:
        if int(endpoint.get("status") or 0) < 0:
            continue
        pricing = endpoint.get("pricing") or {}
        units = endpoint.get("pricing_units") or {}
        input_rub = _per_million(pricing, units, "prompt")
        output_rub = _per_million(pricing, units, "completion")
        if input_rub is None or output_rub is None:
            continue
        if input_rub <= 0 or output_rub <= 0:
            continue
        quotes.append(
            ProviderQuote(
                provider=str(
                    endpoint.get("provider_name") or endpoint.get("tag") or "—"
                ),
                provider_tag=str(endpoint.get("tag") or "") or None,
                input_rub=input_rub,
                output_rub=output_rub,
                cache_read_rub=_per_million(pricing, units, "input_cache_read"),
                cache_write_rub=_per_million(pricing, units, "input_cache_write"),
                context=str(endpoint.get("context_length") or "") or None,
                context_length=endpoint.get("context_length"),
            )
        )
    return quotes


@dataclass(frozen=True)
class _Buckets:
    """Сколько токенов каждого вида уходит на 1M нового контекста.

    От цен провайдера не зависит, поэтому считается один раз на лимит.
    """

    cold: float
    cached: float
    missed: float
    output: float


@lru_cache(maxsize=8)
def _buckets(limit: int) -> _Buckets:
    workload = Workload(
        context=int(limit),
        output=TYPICAL_OUTPUT,
        cycles=3,
        keep=KEEP,
    )
    windows = _fill_windows(
        float(workload.context),
        workload.kept,
        float(workload.output),
        float(workload.output),
        float(FILL_TARGET),
    )
    # Цены не влияют на суммы токенов — подставляем нейтральные.
    neutral = ProviderQuote(provider="—", input_rub=1.0, output_rub=1.0)
    totals = _totals(neutral, windows, SCENARIO)
    return _Buckets(
        cold=totals.cold,
        cached=totals.cached,
        missed=totals.missed,
        output=totals.output + totals.comp_write,
    )


def fill_cost(quote: ProviderQuote, limit: int) -> float:
    """Сколько стоит заполнить 1M новых токенов при лимите `limit`, ₽."""
    buckets = _buckets(int(limit))
    input_price = quote.input_rub
    cache_price = (
        quote.cache_read_rub if quote.cache_read_rub is not None else input_price
    )
    cold_price = (
        quote.cache_write_rub if quote.cache_write_rub is not None else input_price
    )
    cost = (
        buckets.cold * cold_price
        + buckets.cached * cache_price
        + buckets.missed * input_price
        + buckets.output * quote.output_rub
    ) / MILLION
    return cost


def best_price(quotes: list[ProviderQuote], limit: int) -> BestPrice | None:
    """Самый дешёвый провайдер, который поддерживает этот лимит."""
    best: BestPrice | None = None
    for quote in quotes:
        if (quote.context_length or 0) < limit:
            continue
        price = fill_cost(quote, limit)
        if price <= 0:
            continue
        if best is None or price < best.price:
            best = BestPrice(
                price=price,
                provider=quote.provider,
                context=int(quote.context_length or 0),
            )
    return best


def prices_for(quotes: list[ProviderQuote], limits: Iterable[int] = LIMITS) -> dict:
    result: dict[int, BestPrice] = {}
    for limit in limits:
        best = best_price(quotes, limit)
        if best is not None:
            result[int(limit)] = best
    return result


def fetch_intelligence(
    client: httpx.Client, model_id: str, log: LogFn | None = None
) -> float | None:
    """Intelligence Index (Artificial Analysis) с публичной страницы модели."""
    url = f"{SITE_BASE}/models/{model_id}"
    try:
        response = client.get(url)
        response.raise_for_status()
    except httpx.HTTPError as exc:
        if log:
            log(f"Ум: {model_id} — {exc.__class__.__name__}")
        return None
    match = _INTELLIGENCE_RE.search(response.text)
    if not match:
        return None
    try:
        return float(match.group(1))
    except ValueError:
        return None


def _split_name(name: str) -> tuple[str | None, str]:
    if ": " in name:
        developer, title = name.split(": ", 1)
        return developer, title
    return None, name


def build_summary(
    api: RouterAIAPI | None = None,
    previous: list[SummaryRow] | None = None,
    log: LogFn | None = None,
    limits: Iterable[int] = LIMITS,
    max_workers: int = 8,
    client: httpx.Client | None = None,
) -> list[SummaryRow]:
    """Собрать сводку: все текстовые модели, провайдеры, ум, модальности."""
    log = log or (lambda _text: None)
    api = api or RouterAIAPI(log=log)
    limits = tuple(int(item) for item in limits)
    old = {row.key: row for row in previous or []}
    now = time.time()

    models = api.models()
    # `~author/...-latest` — указатель на свежий снапшот: цены те же, строка лишняя.
    chat = [
        model
        for model in models
        if _is_chat(model) and not str(model.get("id") or "").startswith("~")
    ]
    log(f"Сводка: {len(chat)} текстовых моделей из {len(models)}")

    own_client = client is None
    client = client or httpx.Client(
        timeout=httpx.Timeout(25.0, connect=10.0),
        follow_redirects=True,
        headers={"User-Agent": USER_AGENT, "Accept": "text/html"},
    )

    def one(model: dict) -> SummaryRow | None:
        model_id = str(model.get("id") or "")
        if not model_id:
            return None
        key = f"routerai:{model_id}"
        try:
            data = api.endpoints(model_id)
        except RouterAIAPIError:
            return None
        quotes = quotes_from_endpoints(data)
        if not quotes:
            return None

        cached_row = old.get(key)
        intelligence = None
        intel_at = None
        if cached_row is not None:
            intelligence = cached_row.intelligence
            intel_at = cached_row.intel_at
        fresh = (
            intelligence is not None
            and intel_at is not None
            and now - intel_at < INTEL_TTL_SECONDS
        )
        if not fresh:
            fetched = fetch_intelligence(client, model_id)
            if fetched is not None:
                intelligence = fetched
                intel_at = now
            elif cached_row is not None:
                intelligence = cached_row.intelligence
                intel_at = cached_row.intel_at

        developer, title = _split_name(str(model.get("name") or model_id))
        context = model.get("context_length")
        return SummaryRow(
            key=key,
            title=title,
            developer=developer,
            intelligence=intelligence,
            intel_at=intel_at,
            inputs=modalities(model),
            outputs=list((model.get("architecture") or {}).get("output_modalities") or []),
            context=int(context) if context else None,
            providers=len(quotes),
            prices=prices_for(quotes, limits),
        )

    rows: list[SummaryRow] = []
    try:
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            futures = {pool.submit(one, model): model for model in chat}
            done = 0
            for future in as_completed(futures):
                done += 1
                try:
                    row = future.result()
                except Exception as exc:  # noqa: BLE001
                    log(f"Сводка: ошибка {exc.__class__.__name__}")
                    row = None
                if row is not None:
                    rows.append(row)
                else:
                    model = futures[future]
                    old_row = old.get(f"routerai:{model.get('id')}")
                    if old_row is not None:
                        rows.append(old_row)
                if done % 25 == 0 or done == len(chat):
                    log(f"Сводка: {done} из {len(chat)}")
    finally:
        if own_client:
            client.close()

    rows.sort(key=lambda item: item.title.lower())
    return rows


# --------------------------------------------------------------------- кэш


def cache_file() -> Path:
    return data_dir() / "model_summary.json"


def load_cache(path: Path | None = None) -> tuple[list[SummaryRow], float | None]:
    path = path or cache_file()
    if not path.exists():
        return [], None
    try:
        raw = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError):
        return [], None
    if not isinstance(raw, dict) or raw.get("version") != CACHE_VERSION:
        return [], None
    rows: list[SummaryRow] = []
    for item in raw.get("rows") or []:
        if isinstance(item, dict):
            try:
                rows.append(SummaryRow.from_dict(item))
            except (TypeError, ValueError):
                continue
    updated = _maybe_float(raw.get("updated"))
    return rows, updated


def save_cache(
    rows: list[SummaryRow],
    updated: float | None = None,
    path: Path | None = None,
) -> None:
    path = path or cache_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "version": CACHE_VERSION,
        "updated": float(updated if updated is not None else time.time()),
        "rows": [row.to_dict() for row in rows],
    }
    tmp = path.with_suffix(".tmp")
    tmp.write_text(
        json.dumps(payload, ensure_ascii=False),
        encoding="utf-8",
    )
    tmp.replace(path)


def cache_age(updated: float | None) -> float | None:
    if updated is None:
        return None
    return max(0.0, time.time() - updated)


def fmt_updated(updated: float | None) -> str:
    if updated is None:
        return "нет данных"
    moment = datetime.fromtimestamp(updated, tz=timezone.utc).astimezone()
    return moment.strftime("%d.%m %H:%M")


# ------------------------------------------------------------------- сортировка


def sort_rows(
    rows: Iterable[SummaryRow],
    limit: int,
    mode: str = SORT_PRICE,
    intel_min: float | None = None,
    intel_max: float | None = None,
) -> list[SummaryRow]:
    """Порядок таблицы: по нашей цене или по цене за единицу ума."""
    items = list(rows)
    if mode == SORT_INTELLIGENCE:
        low = 0.0 if intel_min is None else float(intel_min)
        high = float("inf") if intel_max is None else float(intel_max)
        ranked: list[tuple[float, float, str, SummaryRow]] = []
        for row in items:
            price = row.price_at(limit)
            intelligence = row.intelligence
            if price is None or not intelligence:
                continue
            if not (low <= intelligence <= high):
                continue
            ranked.append((price / intelligence, price, row.title.lower(), row))
        ranked.sort(key=lambda item: item[:3])
        return [item[3] for item in ranked]

    def key(row: SummaryRow) -> tuple[bool, float, str]:
        price = row.price_at(limit)
        return (price is None, price if price is not None else 0.0, row.title.lower())

    return sorted(items, key=key)


# Проверка, что быстрый расчёт совпадает с основным (используется в тестах).
def reference_fill_cost(quote: ProviderQuote, limit: int) -> float:
    workload = Workload(
        context=int(limit),
        output=TYPICAL_OUTPUT,
        cycles=3,
        keep=KEEP,
    )
    point = target_estimate(quote, workload, SCENARIO, float(FILL_TARGET))
    return point.fill_per_million
