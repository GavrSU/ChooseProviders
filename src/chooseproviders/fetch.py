from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from typing import Callable

import httpx

from .config import AppConfig
from .models import FetchResult, Snapshot, utcnow
from .parsers import ParserError, parser_for_url
from .parsers.routerai_api import (
    NotChatModel,
    RouterAIAPI,
    RouterAIAPIError,
)
from .store import Store

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0 Safari/537.36 ChooseProviders/0.1"
)

LogFn = Callable[[str], None]


def _noop(_: str) -> None:
    pass


def looks_truncated(new_count: int, previous_count: int) -> bool:
    """Похоже ли, что страница распарсилась частично.

    Небольшие колебания (провайдер добавился/ушёл) нормальны. Но если было 46
    строк, а стало 5 — это почти наверняка сломанная разметка, а не рынок.
    """
    return previous_count >= 10 and new_count < previous_count * 0.6


class Fetcher:
    # Скорость — медиана за 7 дней, она почти не меняется: обновляем раз в 12 часов.
    SPEED_TTL = timedelta(hours=12)
    SPEED_WORKERS = 6

    def __init__(
        self,
        store: Store,
        config: AppConfig,
        log: LogFn | None = None,
        api: RouterAIAPI | None = None,
    ):
        self.store = store
        self.config = config
        self.log = log or _noop
        self.api = api or RouterAIAPI(log=self.log)

    def _client(self, timeout: float = 25.0) -> httpx.Client:
        return httpx.Client(
            follow_redirects=True,
            timeout=httpx.Timeout(timeout, connect=min(10.0, timeout)),
            headers={"User-Agent": USER_AGENT, "Accept-Language": "ru-RU,ru;q=0.9,en;q=0.6"},
        )

    def _download(self, url: str, attempts: int = 3, timeout: float = 25.0) -> str:
        last_error: Exception | None = None
        with self._client(timeout) as client:
            for attempt in range(1, attempts + 1):
                try:
                    response = client.get(url)
                    response.raise_for_status()
                    return response.text
                except httpx.HTTPError as exc:
                    last_error = exc
                    if attempt < attempts:
                        delay = 1.5 * attempt
                        self.log(f"Сеть: {exc.__class__.__name__}, повтор через {delay:.1f} с")
                        time.sleep(delay)
        raise RuntimeError(f"Не удалось загрузить страницу: {last_error}")

    def fetch(self, url: str, force: bool = False, author: str | None = None) -> FetchResult:
        parser = parser_for_url(url)
        model_key = parser.model_key_for_url(url)
        ttl = timedelta(minutes=max(1, self.config.ttl_minutes))

        if not force and self.store.is_fresh(model_key, ttl):
            return FetchResult(status="skipped", message=f"Свежие данные есть (TTL {ttl.total_seconds() / 60:.0f} мин)")

        self.log(f"Загрузка {url}")
        html: str | None = None
        html_error: Exception | None = None
        try:
            html = self._download(url)
        except Exception as exc:  # noqa: BLE001 - хотим показать ошибку в UI
            html_error = exc

        if parser.id == "routerai":
            model_id = model_key.split(":", 1)[-1]
            try:
                data = self.api.endpoints(model_id)
            except RouterAIAPIError as exc:
                if html is None:
                    return FetchResult(status="error", message=str(html_error or exc))
                self.log(f"API: {exc}; цены беру из HTML, скорость — со страницы")
            else:
                html_meta = None
                html_quotes = None
                if html is not None:
                    try:
                        html_parsed = parser.parse(html, url)
                    except Exception as exc:  # noqa: BLE001 - скорость не критична
                        self.log(f"Скорость: HTML не разобран ({exc})")
                    else:
                        html_meta = html_parsed.meta
                        html_quotes = html_parsed.quotes
                try:
                    parsed = self.api.to_parsed(
                        data, url, html_meta=html_meta, html_quotes=html_quotes
                    )
                except NotChatModel as exc:
                    return FetchResult(status="error", message=f"API: {exc}")
                except ParserError as exc:
                    return FetchResult(status="error", message=f"API: {exc}")
                return self._record(
                    parser, parsed, url, author, version=self.api.version
                )

        if html is None:
            return FetchResult(
                status="error", message=str(html_error or "Не удалось загрузить страницу")
            )

        try:
            parsed = parser.parse(html, url)
        except ParserError as exc:
            return FetchResult(status="error", message=f"Парсер: {exc}")
        except Exception as exc:  # noqa: BLE001
            return FetchResult(status="error", message=f"Неожиданная ошибка парсера: {exc}")
        return self._record(parser, parsed, url, author)

    def _record(
        self,
        parser,
        parsed,
        url: str,
        author: str | None,
        version: str | None = None,
    ) -> FetchResult:
        model_key = parsed.meta.key
        previous = self.store.latest(model_key)
        if previous is not None and looks_truncated(len(parsed.quotes), len(previous.quotes)):
            message = (
                f"Похоже на неполный парсинг: {len(parsed.quotes)} провайдеров "
                f"вместо {len(previous.quotes)}. Снимок не сохранён, чтобы не потерять данные."
            )
            self.log(message)
            return FetchResult(status="error", message=message)

        snapshot = Snapshot(
            model_key=parsed.meta.key,
            source=parser.id,
            url=url,
            fetched_at=utcnow(),
            observed_at=None,
            parser_version=version or parser.version,
            author=author or self.config.peer_name,
            meta=parsed.meta,
            quotes=parsed.quotes,
        )

        warnings = list(parsed.warnings)
        warnings.extend(self._validate(snapshot))
        snapshot.suspicious = warnings
        snapshot.ensure_id()

        status, _ = self.store.add_snapshot(snapshot, origin="local")
        self.log(
            f"Готово: {snapshot.meta.title}, провайдеров {len(snapshot.quotes)}, "
            f"лучший вход {min(q.input_rub for q in snapshot.quotes):.2f} ₽"
            + ("" if status == "new" else " (без изменений)")
        )
        if warnings:
            self.log("Проверка данных: " + "; ".join(warnings))
        self._enrich_speeds(parser, parsed, url)
        return FetchResult(
            status="fetched" if status == "new" else "skipped",
            message="Обновлено" if status == "new" else "Цены не изменились",
            snapshot=snapshot,
            checked=True,
        )

    def _enrich_speeds(self, parser, parsed, url: str) -> None:
        """Дописать скорость провайдеров с их страниц (не чаще раза в 12 часов).

        Скорости нет в таблице модели: она лежит на странице каждого провайдера.
        Ошибки здесь не должны ломать обновление цен, поэтому всё глушим.
        """
        items = [
            (q.endpoint_id, q.provider)
            for q in parsed.quotes
            if q.endpoint_id and parser.speed_url(url, q.endpoint_id) is not None
        ]
        if not items:
            return
        try:
            fresh = self.store.fresh_speed_ids(
                parsed.meta.key, [eid for eid, _ in items], self.SPEED_TTL
            )
        except Exception as exc:  # noqa: BLE001 - кэш скоростей не критичен
            self.log(f"Скорости: не удалось прочитать кэш ({exc})")
            return

        todo = [(eid, provider) for eid, provider in items if eid not in fresh]
        if not todo:
            return

        def grab(pair: tuple[str, str]) -> tuple[str, str, float | None] | None:
            endpoint_id, provider = pair
            page = parser.speed_url(url, endpoint_id)
            if page is None:
                return None
            try:
                html = self._download(page, attempts=1, timeout=8.0)
            except Exception:  # noqa: BLE001 - страница провайдера необязательна
                return None
            try:
                return endpoint_id, provider, parser.parse_speed(html)
            except Exception:  # noqa: BLE001
                return None

        updated = 0
        try:
            with ThreadPoolExecutor(max_workers=self.SPEED_WORKERS) as pool:
                for item in pool.map(grab, todo):
                    if item is None:
                        continue
                    endpoint_id, provider, speed = item
                    self.store.set_provider_speed(
                        parsed.meta.key, endpoint_id, provider, speed
                    )
                    updated += 1
        except Exception as exc:  # noqa: BLE001
            self.log(f"Скорости: не удалось обновить ({exc})")
            return
        self.log(f"Скорости: обновлено {updated} из {len(todo)} провайдеров")

    def _validate(self, snapshot: Snapshot) -> list[str]:
        warnings: list[str] = []
        if len(snapshot.quotes) < 3:
            warnings.append(f"подозрительно мало провайдеров: {len(snapshot.quotes)}")

        for quote in snapshot.quotes:
            if quote.input_rub <= 0 or quote.output_rub <= 0:
                warnings.append(f"{quote.provider}: неположительная цена")
            if quote.input_rub > 100_000 or quote.output_rub > 100_000:
                warnings.append(f"{quote.provider}: цена выглядит нереальной")
            if quote.cache_read_rub is not None and quote.cache_read_rub > quote.input_rub * 5:
                warnings.append(f"{quote.provider}: кэш дороже входа более чем в 5 раз")

        previous = self.store.latest(snapshot.model_key)
        if previous is None:
            return warnings

        before = {q.provider: q for q in previous.quotes}
        for quote in snapshot.quotes:
            old = before.get(quote.provider)
            if old is None or old.input_rub <= 0:
                continue
            ratio = quote.input_rub / old.input_rub
            if ratio > 3 or ratio < 1 / 3:
                warnings.append(
                    f"{quote.provider}: вход изменился в {ratio:.1f}× "
                    f"({old.input_rub:.2f} → {quote.input_rub:.2f} ₽)"
                )
        return warnings


def fetch_all(store: Store, config: AppConfig, force: bool = False, log: LogFn | None = None) -> list[FetchResult]:
    fetcher = Fetcher(store, config, log)
    results = []
    for url in list(config.watchlist):
        results.append(fetcher.fetch(url, force=force))
    return results
