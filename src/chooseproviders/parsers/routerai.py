from __future__ import annotations

import re
from datetime import date
from urllib.parse import urlparse

from bs4 import BeautifulSoup

from ..models import ModelMeta, ProviderQuote
from .base import BaseParser, ParsedModel, ParserError

_MONTHS = {
    "января": 1,
    "февраля": 2,
    "марта": 3,
    "апреля": 4,
    "мая": 5,
    "июня": 6,
    "июля": 7,
    "августа": 8,
    "сентября": 9,
    "октября": 10,
    "ноября": 11,
    "декабря": 12,
}

_NUMBER_RE = re.compile(r"-?\d+(?:[.,]\d+)?")


def parse_rub(text: str | None) -> float | None:
    """'4,24 ₽' -> 4.24; '1 234,56 ₽' -> 1234.56; '—' -> None."""
    if not text:
        return None
    cleaned = (
        text.replace("\xa0", " ")
        .replace("\u202f", " ")
        .replace("\u2009", " ")
        .replace("₽", " ")
        .replace("руб.", " ")
        .replace("руб", " ")
    )
    match = _NUMBER_RE.search(cleaned.replace(" ", ""))
    if not match:
        return None
    try:
        return round(float(match.group(0).replace(",", ".")), 4)
    except ValueError:
        return None


def parse_compact_number(text: str | None) -> float | None:
    """'157' -> 157.0; '0,9' -> 0.9; '393K' -> None."""
    if not text:
        return None
    match = _NUMBER_RE.search(text.replace(" ", ""))
    if not match:
        return None
    try:
        return float(match.group(0).replace(",", "."))
    except ValueError:
        return None


def _text(node) -> str:
    return node.get_text(" ", strip=True) if node is not None else ""


class RouterAIParser(BaseParser):
    id = "routerai"
    version = "2026-11-1"
    title = "RouterAI"

    def matches(self, url: str) -> bool:
        host = urlparse(url).netloc.lower()
        path = urlparse(url).path
        return host.endswith("routerai.ru") and path.startswith("/models/") and path.count("/") >= 3

    def model_key_for_url(self, url: str) -> str:
        parts = [p for p in urlparse(url).path.split("/") if p]
        # /models/<author>/<slug>
        if len(parts) >= 3 and parts[0] == "models":
            return f"routerai:{parts[1]}/{parts[2]}"
        return f"routerai:{urlparse(url).path}"

    def speed_url(self, url: str, endpoint_id: str) -> str | None:
        if not endpoint_id:
            return None
        return f"{url.rstrip('/')}/providers/{endpoint_id}"

    def parse_speed(self, html: str) -> float | None:
        soup = BeautifulSoup(html, "lxml")
        for stat in soup.select(".provider-modal__stat"):
            label = _text(stat.select_one(".provider-modal__stat-label")).lower()
            if not label.startswith("скорост"):
                continue
            value = _text(stat.select_one(".provider-modal__stat-value"))
            return parse_compact_number(value)
        return None

    def parse(self, html: str, url: str) -> ParsedModel:
        soup = BeautifulSoup(html, "lxml")
        warnings: list[str] = []

        title_node = soup.select_one("h1.model-hero__title")
        if title_node is None:
            raise ParserError("Не найдена карточка модели (h1.model-hero__title)")

        model_id = _text(soup.select_one("code.model-hero__id")) or None
        model_key = f"routerai:{model_id}" if model_id else self.model_key_for_url(url)

        facts: dict[str, str] = {}
        for fact in soup.select(".model-hero__fact"):
            label = _text(fact.select_one(".model-hero__fact-label")).rstrip(":").strip()
            value_node = fact.select_one(".model-hero__fact-value")
            if label and value_node is not None:
                facts[label] = _text(value_node)

        released = None
        time_node = soup.select_one(".model-hero__fact time[datetime]")
        if time_node is not None:
            released = time_node.get("datetime") or None
        if released is None and "Релиз" in facts:
            released = self._parse_release(facts["Релиз"])

        context_window = None
        output_limit = None
        speed_tps = None
        ttft_s = None
        for card in soup.select(".model-specs__card"):
            card_title = _text(card.select_one(".model-specs__card-title")).lower()
            rows: dict[str, str] = {}
            for row in card.select(".model-specs__row"):
                label = _text(row.select_one(".model-specs__row-label")).lower()
                number = _text(row.select_one(".model-specs__row-number")) or _text(
                    row.select_one(".model-specs__row-value")
                )
                if label:
                    rows[label] = number
            if "контекст" in card_title:
                context_window = rows.get("всего")
                output_limit = rows.get("на выход")
            elif "скорость" in card_title:
                speed_tps = parse_compact_number(rows.get("генерация"))
                ttft_s = parse_compact_number(rows.get("отклик"))

        modalities_in = [_text(n) for n in soup.select(".model-specs__badge_input")]
        modalities_out = [_text(n) for n in soup.select(".model-specs__badge_output")]
        features = [_text(n) for n in soup.select(".model-specs__chip")]

        quotes = self._parse_providers(soup, warnings)
        if not quotes:
            raise ParserError("Таблица провайдеров пуста — вероятно, изменилась разметка страницы")

        meta = ModelMeta(
            key=model_key,
            title=_text(title_node),
            developer=facts.get("Разработчик") or None,
            url=url,
            model_id=model_id,
            released=released,
            context_window=context_window,
            output_limit=output_limit,
            speed_tps=speed_tps,
            ttft_s=ttft_s,
            features=features,
            modalities_in=modalities_in,
            modalities_out=modalities_out,
        )
        return ParsedModel(meta=meta, quotes=quotes, warnings=warnings)

    def _parse_providers(self, soup: BeautifulSoup, warnings: list[str]) -> list[ProviderQuote]:
        quotes: list[ProviderQuote] = []
        for row in soup.select("tr.model-providers__row"):
            name_node = row.select_one(".model-providers__provider-name")
            name = _text(name_node)
            if not name:
                continue
            values = [_text(v) for v in row.select(".model-providers__value")]
            if len(values) < 2:
                warnings.append(f"Провайдер {name}: не хватает колонок с ценой")
                continue
            input_rub = parse_rub(values[0])
            output_rub = parse_rub(values[1])
            if input_rub is None or output_rub is None:
                warnings.append(f"Провайдер {name}: не удалось разобрать цену {values[:2]}")
                continue
            cache_read = parse_rub(values[2]) if len(values) > 2 else None
            context = values[3] if len(values) > 3 else None
            quotes.append(
                ProviderQuote(
                    provider=name,
                    endpoint_id=row.get("data-endpoint-id"),
                    input_rub=input_rub,
                    output_rub=output_rub,
                    cache_read_rub=cache_read,
                    context=context,
                    quant=_text(row.select_one(".model-providers__quant")) or None,
                )
            )
        return quotes

    @staticmethod
    def _parse_release(text: str) -> str | None:
        match = re.match(r"(\d{1,2})\s+([а-яё]+)\s+(\d{4})", text.strip().lower())
        if not match:
            return None
        day, month_name, year = match.groups()
        month = _MONTHS.get(month_name)
        if not month:
            return None
        try:
            return date(int(year), month, int(day)).isoformat()
        except ValueError:
            return None
