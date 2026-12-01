from __future__ import annotations

import argparse
import sys

from . import __version__
from .app import run_gui
from .config import AppConfig, database_file
from .fetch import Fetcher
from .models import fmt_price
from .store import Store
from .sync import SyncService


def _headless(args: argparse.Namespace) -> int:
    store = Store(database_file())
    config = AppConfig.load()

    def log(text: str) -> None:
        print(text, flush=True)

    if args.list:
        for row in store.models():
            latest = store.latest(row["model_key"])
            best = latest.cheapest_input() if latest else None
            price = fmt_price(best.input_rub) if best else "—"
            print(f"{row['title']}\n  {row['url']}\n  лучший вход: {price} ({best.provider if best else '—'})")
        return 0

    if args.fetch:
        fetcher = Fetcher(store, config, log)
        result = fetcher.fetch(args.fetch, force=args.force)
        print(result.message, flush=True)
        return 0 if result.status != "error" else 1

    if args.fetch_all:
        fetcher = Fetcher(store, config, log)
        results = [fetcher.fetch(url, force=args.force) for url in list(config.watchlist)]
        errors = sum(1 for result in results if result.status == "error")
        fetched = sum(1 for result in results if result.status == "fetched")
        print(f"Готово: обновлено моделей {fetched}, ошибок {errors}", flush=True)
        return 0 if errors == 0 else 1

    service = SyncService(store, config, log)
    stats = service.run(force=args.force)
    print(f"Готово: обновлено моделей {stats['fetched']}, ошибок {stats['errors']}", flush=True)
    return 0 if stats["errors"] == 0 else 1


def main(argv: list[str] | None = None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

    parser = argparse.ArgumentParser(
        prog="chooseproviders",
        description="Мониторинг цен провайдеров LLM с синхронизацией между компьютерами.",
    )
    parser.add_argument("--version", action="version", version=f"ChooseProviders {__version__}")
    parser.add_argument("--fetch", metavar="URL", help="спарсить одну страницу и выйти (без GUI)")
    parser.add_argument("--fetch-all", action="store_true", help="спарсить все модели из списка (без GUI)")
    parser.add_argument("--sync", action="store_true", help="синхронизироваться с другими клиентами и обновить устаревшее")
    parser.add_argument("--list", action="store_true", help="показать модели и лучшие цены")
    parser.add_argument("--force", action="store_true", help="игнорировать TTL")
    parser.add_argument("--gui", action="store_true", help="открыть интерфейс (по умолчанию)")
    args = parser.parse_args(argv)

    if args.list or args.fetch or args.fetch_all or args.sync:
        return _headless(args)

    return run_gui()


if __name__ == "__main__":
    raise SystemExit(main())
