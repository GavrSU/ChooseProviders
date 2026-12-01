from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from typing import Any

from pydantic import BaseModel, Field


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class ProviderQuote(BaseModel):
    """Цена одного провайдера за 1 млн токенов, в рублях."""

    provider: str
    endpoint_id: str | None = None
    input_rub: float
    output_rub: float
    cache_read_rub: float | None = None
    cache_write_rub: float | None = None
    cache_write_1h_rub: float | None = None
    context: str | None = None
    context_length: int | None = None
    quant: str | None = None
    # Идентификатор провайдера в RouterAI (для body.provider.only в OpenCode).
    provider_tag: str | None = None
    status: int = 0
    preferred: bool = False
    max_completion_tokens: int | None = None
    max_prompt_tokens: int | None = None
    supported_parameters: list[str] = Field(default_factory=list)


class ModelMeta(BaseModel):
    key: str
    title: str
    developer: str | None = None
    url: str = ""
    model_id: str | None = None
    released: str | None = None
    context_window: str | None = None
    output_limit: str | None = None
    speed_tps: float | None = None
    ttft_s: float | None = None
    features: list[str] = Field(default_factory=list)
    modalities_in: list[str] = Field(default_factory=list)
    modalities_out: list[str] = Field(default_factory=list)


def _quote_key(quote: ProviderQuote) -> tuple[str, str]:
    return (quote.provider_tag or quote.provider, quote.endpoint_id or "")


class Snapshot(BaseModel):
    """Атомарный результат одного парсинга страницы модели."""

    id: str = ""
    model_key: str
    source: str
    url: str
    fetched_at: datetime
    observed_at: datetime | None = None
    parser_version: str
    author: str
    meta: ModelMeta
    quotes: list[ProviderQuote]
    suspicious: list[str] = Field(default_factory=list)

    def compute_id(self) -> str:
        """Хеш содержимого: одинаковые цены -> одинаковый id, дубликаты схлопываются."""
        quotes = sorted(self.quotes, key=_quote_key)
        payload = {
            "model": self.model_key,
            "quotes": [
                {
                    "p": q.provider,
                    "t": q.provider_tag,
                    "e": q.endpoint_id,
                    "i": round(q.input_rub, 2),
                    "o": round(q.output_rub, 2),
                    "c": None if q.cache_read_rub is None else round(q.cache_read_rub, 2),
                    "cw": None if q.cache_write_rub is None else round(q.cache_write_rub, 2),
                    "cw1": None if q.cache_write_1h_rub is None else round(q.cache_write_1h_rub, 2),
                    "ctx": q.context,
                    "q": q.quant,
                }
                for q in quotes
            ],
        }
        blob = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:32]

    def ensure_id(self) -> str:
        if not self.id:
            self.id = self.compute_id()
        return self.id

    def to_json(self) -> dict[str, Any]:
        return self.model_dump(mode="json")

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> "Snapshot":
        return cls.model_validate(data)

    def cheapest_input(self) -> ProviderQuote | None:
        return min(self.quotes, key=lambda q: q.input_rub, default=None)

    def cheapest_output(self) -> ProviderQuote | None:
        return min(self.quotes, key=lambda q: q.output_rub, default=None)


class FetchResult(BaseModel):
    status: str  # fetched | skipped | error
    message: str = ""
    snapshot: Snapshot | None = None
    # страницу реально скачали и разобрали (даже если цены не изменились)
    checked: bool = False


def fmt_price(value: float | None) -> str:
    if value is None:
        return "—"
    text = f"{value:,.2f}".replace(",", "\u2009").replace(".", ",")
    return f"{text} ₽"


def age_seconds(moment: datetime | None) -> float:
    """Сколько секунд назад был момент; naive-время считаем UTC."""
    if moment is None:
        return float("inf")
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return (utcnow() - moment).total_seconds()


def fmt_age(moment: datetime | None) -> str:
    if moment is None:
        return "нет данных"
    seconds = int(age_seconds(moment))
    if seconds < 0:
        return "только что"
    if seconds < 60:
        return f"{seconds} с назад"
    minutes = seconds // 60
    if minutes < 60:
        return f"{minutes} мин назад"
    hours = minutes // 60
    if hours < 48:
        return f"{hours} ч назад"
    return f"{hours // 24} дн назад"


def fmt_until(moment: datetime | None) -> str:
    """«через 8 мин» — сколько осталось до момента; прошедшее считаем «сейчас»."""
    if moment is None:
        return "неизвестно"
    seconds = int(-age_seconds(moment))
    if seconds <= 30:
        return "сейчас"
    if seconds < 60:
        return f"через {seconds} с"
    minutes = seconds // 60
    if minutes < 60:
        return f"через {minutes} мин"
    hours = minutes // 60
    if hours < 24:
        return f"через {hours} ч"
    return f"через {hours // 24} дн"


def plural(count: int, one: str, few: str, many: str) -> str:
    count = abs(count)
    if count % 10 == 1 and count % 100 != 11:
        return one
    if 2 <= count % 10 <= 4 and not 12 <= count % 100 <= 14:
        return few
    return many
