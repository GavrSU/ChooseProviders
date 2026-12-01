"""Кто и когда парсит страницу с ценами.

Правило простое: в сети выбирается один узел, который умеет парсить (компьютер).
Он заранее объявляет план «обновлю цены в такое-то время», парсит, рассылает
снимки и объявляет следующий план. Всё детерминировано от общего состояния:
одинаковый набор узлов и одинаковое время последней проверки дают одинаковый
план на всех устройствах, поэтому договариваться напрямую не нужно.

Интервал между проверками — 10–20 минут, он тоже выводится из состояния,
поэтому все узлы называют одно и то же время.
"""

from __future__ import annotations

import hashlib
from datetime import datetime, timedelta, timezone

MIN_INTERVAL = 10 * 60
MAX_INTERVAL = 20 * 60
# план просрочен: владелец не спарсил — подхватывает следующий по старшинству
LATE_AFTER = 90
# нет валидного плана так долго при живом старшем узле — подхватываем сами
GRACE_AFTER = 60
# насколько далеко вперёд план вообще имеет смысл
HORIZON = 40 * 60


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def seed_key(value: str | None) -> str:
    """Один и тот же ключ для одного момента на всех устройствах.

    Время проверки в сети может быть записано по-разному: `...Z`,
    `...+00:00`, с микросекундами и без. Для выбора плана важен сам момент,
    а не запись, поэтому хешируем каноническую UTC-строку.
    """
    moment = parse_iso(value)
    if moment is None:
        return (value or "").strip().casefold()
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")


def interval_for(room: str, seed: str) -> int:
    """Интервал 10–20 минут для текущего состояния сети (в секундах)."""
    span = MAX_INTERVAL - MIN_INTERVAL
    return MIN_INTERVAL + int(_digest(f"{room}:interval:{seed}")[:8], 16) % (span + 1)


def priority(room: str, seed: str, name: str) -> str:
    """Старшинство узла: больше — раньше. Меняется после каждой проверки."""
    return _digest(f"{room}:next:{seed}:{name.strip().casefold()}")


def top_name(room: str, seed: str, names: list[str]) -> str | None:
    """Кто парсит следующим: самый старший узел из списка."""
    names = [name for name in names if name and name.strip()]
    if not names:
        return None
    return max(names, key=lambda name: priority(room, seed, name))


def next_at(check_at: datetime, room: str, seed: str, now: datetime | None = None) -> datetime:
    """Когда планировать следующую проверку после check_at."""
    now = now or datetime.now(timezone.utc)
    planned = check_at + timedelta(seconds=interval_for(room, seed))
    if planned <= now:
        planned = now + timedelta(seconds=30)
    return min(planned, now + timedelta(seconds=MAX_INTERVAL))


def plan_is_better(
    incoming: dict | None,
    current: dict | None,
    room: str,
    seed: str,
) -> bool:
    """Сравнить два плана: раньше время, при равенстве — старший владелец."""
    if not incoming:
        return False
    if not current:
        return True
    incoming_at = parse_iso(incoming.get("at"))
    current_at = parse_iso(current.get("at"))
    if incoming_at is None:
        return False
    if current_at is None:
        return True
    if abs((incoming_at - current_at).total_seconds()) <= 15:
        return priority(room, seed, str(incoming.get("owner") or "")) > priority(
            room, seed, str(current.get("owner") or "")
        )
    return incoming_at < current_at


def parse_iso(value: str | None) -> datetime | None:
    raw = (value or "").strip()
    if not raw:
        return None
    try:
        moment = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment


def iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).isoformat()
