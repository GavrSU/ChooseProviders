from __future__ import annotations

from dataclasses import dataclass, field

from ..models import ModelMeta, ProviderQuote


class ParserError(Exception):
    """Страница не соответствует ожидаемой структуре."""


@dataclass
class ParsedModel:
    meta: ModelMeta
    quotes: list[ProviderQuote] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


class BaseParser:
    id: str = "base"
    version: str = "1"
    title: str = "Base"

    def matches(self, url: str) -> bool:
        raise NotImplementedError

    def model_key_for_url(self, url: str) -> str:
        raise NotImplementedError

    def parse(self, html: str, url: str) -> ParsedModel:
        raise NotImplementedError

    def speed_url(self, url: str, endpoint_id: str) -> str | None:
        """Страница, где видна скорость провайдера (если парсер её знает)."""
        return None

    def parse_speed(self, html: str) -> float | None:
        """Токенов в секунду со страницы провайдера; None — не нашли."""
        return None
