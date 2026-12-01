from __future__ import annotations

import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterable, Iterator

from .models import Snapshot, utcnow


def _utc_iso(value: datetime) -> str:
    """Единый формат для сравнения строк в SQLite: UTC с offset."""
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat()


PEER_HISTORY_DAYS = 30


def _peer_key(name: str, address: str) -> str:
    """Устойчивый ключ: имя важнее адреса, иначе один пир распадётся на два."""
    if name:
        return "name:" + name.casefold()
    return "addr:" + address.casefold().rstrip("/")


SCHEMA = """
PRAGMA journal_mode=WAL;

CREATE TABLE IF NOT EXISTS snapshots (
    id            TEXT PRIMARY KEY,
    model_key     TEXT NOT NULL,
    source        TEXT NOT NULL,
    url           TEXT NOT NULL,
    fetched_at    TEXT NOT NULL,
    observed_at   TEXT,
    parser_version TEXT NOT NULL,
    author        TEXT NOT NULL,
    meta_json     TEXT NOT NULL,
    payload_json  TEXT NOT NULL,
    first_seen_at TEXT NOT NULL,
    last_seen_at  TEXT NOT NULL,
    last_checked_at TEXT,
    seen_count    INTEGER NOT NULL DEFAULT 1,
    origin        TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_snapshots_model ON snapshots(model_key, first_seen_at DESC);
CREATE INDEX IF NOT EXISTS idx_snapshots_fetched ON snapshots(model_key, fetched_at DESC);

CREATE TABLE IF NOT EXISTS quotes (
    snapshot_id   TEXT NOT NULL REFERENCES snapshots(id) ON DELETE CASCADE,
    provider      TEXT NOT NULL,
    endpoint_id   TEXT,
    input_rub     REAL NOT NULL,
    output_rub    REAL NOT NULL,
    cache_read_rub REAL,
    cache_write_rub REAL,
    cache_write_1h_rub REAL,
    provider_tag  TEXT,
    context       TEXT,
    quant         TEXT,
    PRIMARY KEY (snapshot_id, provider)
);
CREATE INDEX IF NOT EXISTS idx_quotes_provider ON quotes(provider);

CREATE TABLE IF NOT EXISTS models (
    model_key  TEXT PRIMARY KEY,
    title      TEXT NOT NULL,
    developer  TEXT,
    url        TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

-- Скорость генерации провайдера (медиана за 7 дней со страницы провайдера).
-- Живёт отдельно от снимков: скорость меняется, но это не новая цена и не повод
-- создавать ещё один замер. Ключ — модель + провайдер: у того же провайдера
-- скорость зависит от модели.
CREATE TABLE IF NOT EXISTS provider_speeds (
    model_key   TEXT NOT NULL,
    endpoint_id TEXT NOT NULL,
    provider    TEXT NOT NULL,
    speed_tps   REAL,
    checked_at  TEXT NOT NULL,
    PRIMARY KEY (model_key, endpoint_id)
);

-- Подключённые компьютеры: агрегат для списка и почасовая история за 30 дней.
-- peer_key — устойчивый ключ (имя или адрес), name/address — что показывать.
CREATE TABLE IF NOT EXISTS peers (
    peer_key   TEXT PRIMARY KEY,
    name       TEXT NOT NULL,
    address    TEXT NOT NULL,
    source     TEXT NOT NULL,
    first_seen TEXT NOT NULL,
    last_seen  TEXT NOT NULL,
    seen_count INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX IF NOT EXISTS idx_peers_last_seen ON peers(last_seen DESC);

CREATE TABLE IF NOT EXISTS peer_history (
    peer_key TEXT NOT NULL,
    seen_at  TEXT NOT NULL,
    PRIMARY KEY (peer_key, seen_at)
);
CREATE INDEX IF NOT EXISTS idx_peer_history_seen ON peer_history(seen_at);
"""


class Store:
    def __init__(self, path: Path | str):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        with self._connect() as conn:
            conn.executescript(SCHEMA)
            self._migrate(conn)

    @staticmethod
    def _migrate(conn: sqlite3.Connection) -> None:
        """Добавить поля, появившиеся после первых версий базы."""
        columns = {row["name"] for row in conn.execute("PRAGMA table_info(snapshots)")}
        if "last_checked_at" not in columns:
            conn.execute("ALTER TABLE snapshots ADD COLUMN last_checked_at TEXT")
            # для старых строк считаем проверкой момент замера
            conn.execute("UPDATE snapshots SET last_checked_at = fetched_at")

        quote_columns = {row["name"] for row in conn.execute("PRAGMA table_info(quotes)")}
        for name, sql_type in (
            ("cache_write_rub", "REAL"),
            ("cache_write_1h_rub", "REAL"),
            ("provider_tag", "TEXT"),
        ):
            if name not in quote_columns:
                conn.execute(f"ALTER TABLE quotes ADD COLUMN {name} {sql_type}")

        # ранняя версия таблицы скоростей не разделяла провайдеров по моделям
        speed_columns = {
            row["name"] for row in conn.execute("PRAGMA table_info(provider_speeds)")
        }
        if speed_columns and "model_key" not in speed_columns:
            conn.execute("DROP TABLE provider_speeds")
            conn.execute(
                """
                CREATE TABLE provider_speeds (
                    model_key   TEXT NOT NULL,
                    endpoint_id TEXT NOT NULL,
                    provider    TEXT NOT NULL,
                    speed_tps   REAL,
                    checked_at  TEXT NOT NULL,
                    PRIMARY KEY (model_key, endpoint_id)
                )
                """
            )

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.path, timeout=30, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    # ---------------------------------------------------------------- snapshots

    def add_snapshot(self, snapshot: Snapshot, origin: str = "local") -> tuple[str, str]:
        """Вернуть (status, id), где status — new или duplicate."""
        snapshot.ensure_id()
        now = utcnow().isoformat()
        checked = now if origin == "local" else None
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT id FROM snapshots WHERE id = ?", (snapshot.id,)).fetchone()
            if row:
                conn.execute(
                    """
                    UPDATE snapshots
                    SET last_seen_at = ?, seen_count = seen_count + 1,
                        last_checked_at = COALESCE(?, last_checked_at)
                    WHERE id = ?
                    """,
                    (now, checked, snapshot.id),
                )
                return "duplicate", snapshot.id

            conn.execute(
                """
                INSERT INTO snapshots (id, model_key, source, url, fetched_at, observed_at,
                                       parser_version, author, meta_json, payload_json,
                                       first_seen_at, last_seen_at, last_checked_at,
                                       seen_count, origin)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?)
                """,
                (
                    snapshot.id,
                    snapshot.model_key,
                    snapshot.source,
                    snapshot.url,
                    _utc_iso(snapshot.fetched_at),
                    _utc_iso(snapshot.observed_at) if snapshot.observed_at else None,
                    snapshot.parser_version,
                    snapshot.author,
                    snapshot.meta.model_dump_json(),
                    snapshot.model_dump_json(),
                    now,
                    now,
                    checked,
                    origin,
                ),
            )
            conn.executemany(
                """
                INSERT OR REPLACE INTO quotes
                    (snapshot_id, provider, endpoint_id, input_rub, output_rub,
                     cache_read_rub, cache_write_rub, cache_write_1h_rub,
                     provider_tag, context, quant)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        snapshot.id,
                        q.provider,
                        q.endpoint_id,
                        q.input_rub,
                        q.output_rub,
                        q.cache_read_rub,
                        q.cache_write_rub,
                        q.cache_write_1h_rub,
                        q.provider_tag,
                        q.context,
                        q.quant,
                    )
                    for q in snapshot.quotes
                ],
            )
            conn.execute(
                """
                INSERT INTO models (model_key, title, developer, url, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(model_key) DO UPDATE SET
                    title = excluded.title,
                    developer = excluded.developer,
                    url = excluded.url,
                    updated_at = excluded.updated_at
                """,
                (
                    snapshot.model_key,
                    snapshot.meta.title,
                    snapshot.meta.developer,
                    snapshot.meta.url,
                    now,
                ),
            )
            return "new", snapshot.id

    def latest(self, model_key: str) -> Snapshot | None:
        rows = self.recent_snapshots(model_key, limit=1)
        return rows[0] if rows else None

    def recent_snapshots(self, model_key: str, limit: int = 2) -> list[Snapshot]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                """
                SELECT payload_json FROM snapshots
                WHERE model_key = ?
                ORDER BY COALESCE(observed_at, fetched_at) DESC, first_seen_at DESC
                LIMIT ?
                """,
                (model_key, limit),
            ).fetchall()
        return [Snapshot.model_validate_json(row["payload_json"]) for row in rows]

    def previous(self, model_key: str) -> Snapshot | None:
        rows = self.recent_snapshots(model_key, limit=2)
        return rows[1] if len(rows) > 1 else None

    def last_seen(self, model_key: str) -> datetime | None:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT MAX(last_seen_at) AS ts FROM snapshots WHERE model_key = ?",
                (model_key,),
            ).fetchone()
        if not row or not row["ts"]:
            return None
        return datetime.fromisoformat(row["ts"])

    def last_checked(self, model_key: str) -> datetime | None:
        """Когда мы сами последний раз проверяли страницу (не приём от пира)."""
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT MAX(last_checked_at) AS ts FROM snapshots WHERE model_key = ?",
                (model_key,),
            ).fetchone()
        if not row or not row["ts"]:
            return None
        return datetime.fromisoformat(row["ts"])

    def is_fresh(self, model_key: str, ttl: timedelta) -> bool:
        """Достаточно ли свежи данные: своя проверка или свежий замер пира."""
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT MAX(COALESCE(last_checked_at, fetched_at)) AS ts "
                "FROM snapshots WHERE model_key = ?",
                (model_key,),
            ).fetchone()
        if not row or not row["ts"]:
            return False
        return utcnow() - datetime.fromisoformat(row["ts"]) < ttl

    def snapshots_since(self, since: datetime, limit: int = 5000) -> list[Snapshot]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                """
                SELECT payload_json FROM snapshots
                WHERE COALESCE(observed_at, fetched_at) >= ?
                ORDER BY COALESCE(observed_at, fetched_at) DESC
                LIMIT ?
                """,
                (_utc_iso(since), limit),
            ).fetchall()
        return [Snapshot.model_validate_json(row["payload_json"]) for row in rows]

    def count_snapshots(self, model_key: str | None = None) -> int:
        with self._lock, self._connect() as conn:
            if model_key:
                row = conn.execute(
                    "SELECT COUNT(*) AS c FROM snapshots WHERE model_key = ?", (model_key,)
                ).fetchone()
            else:
                row = conn.execute("SELECT COUNT(*) AS c FROM snapshots").fetchone()
            return int(row["c"])

    # ------------------------------------------------------- скорость провайдеров

    def provider_speeds(self, model_key: str, endpoint_ids: Iterable[str]) -> dict[str, float]:
        """Скорость генерации по endpoint_id; неизвестные просто отсутствуют."""
        ids = [str(item) for item in endpoint_ids if item]
        if not ids:
            return {}
        marks = ",".join("?" * len(ids))
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                f"SELECT endpoint_id, speed_tps FROM provider_speeds "
                f"WHERE model_key = ? AND endpoint_id IN ({marks})",
                [model_key, *ids],
            ).fetchall()
        return {
            row["endpoint_id"]: float(row["speed_tps"])
            for row in rows
            if row["speed_tps"] is not None
        }

    def fresh_speed_ids(
        self, model_key: str, endpoint_ids: Iterable[str], max_age: timedelta
    ) -> set[str]:
        """Какие из провайдеров опрашивались недавно — их скорость можно не качать."""
        ids = [str(item) for item in endpoint_ids if item]
        if not ids:
            return set()
        marks = ",".join("?" * len(ids))
        since = _utc_iso(utcnow() - max_age)
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                f"SELECT endpoint_id FROM provider_speeds "
                f"WHERE model_key = ? AND endpoint_id IN ({marks}) AND checked_at >= ?",
                [model_key, *ids, since],
            ).fetchall()
        return {row["endpoint_id"] for row in rows}

    def set_provider_speed(
        self,
        model_key: str,
        endpoint_id: str,
        provider: str,
        speed_tps: float | None,
    ) -> None:
        """Запомнить скорость; None тоже сохраняем, чтобы не дёргать страницу заново."""
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO provider_speeds
                    (model_key, endpoint_id, provider, speed_tps, checked_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(model_key, endpoint_id) DO UPDATE SET
                    provider = excluded.provider,
                    speed_tps = excluded.speed_tps,
                    checked_at = excluded.checked_at
                """,
                (model_key, endpoint_id, provider, speed_tps, _utc_iso(utcnow())),
            )

    # ------------------------------------------------------- подключённые пиры

    def record_peer(
        self,
        name: str,
        address: str = "",
        source: str = "",
        seen_at: datetime | None = None,
    ) -> None:
        """Запомнить контакт с компьютером и почасовую историю за 30 дней."""
        name = (name or "").strip()
        address = (address or "").strip()
        if not name and not address:
            return
        when = seen_at or utcnow()
        stamp = _utc_iso(when)
        # история — не чаще одного раза в час на пира, иначе база распухнет
        bucket = _utc_iso(when.replace(minute=0, second=0, microsecond=0))
        key = _peer_key(name, address)
        cutoff = _utc_iso(when - timedelta(days=PEER_HISTORY_DAYS))
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO peers
                    (peer_key, name, address, source, first_seen, last_seen, seen_count)
                VALUES (?, ?, ?, ?, ?, ?, 1)
                ON CONFLICT(peer_key) DO UPDATE SET
                    name = CASE WHEN excluded.name <> '' THEN excluded.name
                                ELSE peers.name END,
                    address = CASE WHEN excluded.address <> '' THEN excluded.address
                                   ELSE peers.address END,
                    source = CASE WHEN excluded.source <> '' THEN excluded.source
                                  ELSE peers.source END,
                    last_seen = excluded.last_seen,
                    seen_count = peers.seen_count + 1
                """,
                (key, name or address, address, source, stamp, stamp),
            )
            conn.execute(
                "INSERT OR IGNORE INTO peer_history (peer_key, seen_at) VALUES (?, ?)",
                (key, bucket),
            )
            conn.execute("DELETE FROM peer_history WHERE seen_at < ?", (cutoff,))
            conn.execute("DELETE FROM peers WHERE last_seen < ?", (cutoff,))

    def peers(self, days: int = PEER_HISTORY_DAYS) -> list[dict]:
        """Список компьютеров с активностью за последние `days` дней."""
        cutoff = _utc_iso(utcnow() - timedelta(days=days))
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                """
                SELECT p.peer_key, p.name, p.address, p.source,
                       p.first_seen, p.last_seen, p.seen_count,
                       (SELECT COUNT(DISTINCT substr(h.seen_at, 1, 10))
                          FROM peer_history h
                         WHERE h.peer_key = p.peer_key AND h.seen_at >= ?) AS active_days,
                       (SELECT COUNT(*)
                          FROM peer_history h
                         WHERE h.peer_key = p.peer_key AND h.seen_at >= ?) AS seen_hours
                FROM peers p
                WHERE p.last_seen >= ?
                ORDER BY p.last_seen DESC
                """,
                (cutoff, cutoff, cutoff),
            ).fetchall()
        return [
            {
                "key": row["peer_key"],
                "name": row["name"],
                "address": row["address"],
                "source": row["source"],
                "first_seen": datetime.fromisoformat(row["first_seen"]),
                "last_seen": datetime.fromisoformat(row["last_seen"]),
                "seen_count": int(row["seen_count"]),
                "active_days": int(row["active_days"]),
                "seen_hours": int(row["seen_hours"]),
            }
            for row in rows
        ]

    def prune_peers(self, days: int = PEER_HISTORY_DAYS) -> None:
        cutoff = _utc_iso(utcnow() - timedelta(days=days))
        with self._lock, self._connect() as conn:
            conn.execute("DELETE FROM peer_history WHERE seen_at < ?", (cutoff,))
            conn.execute("DELETE FROM peers WHERE last_seen < ?", (cutoff,))

    # ------------------------------------------------------------------ models

    def models(self) -> list[dict]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                """
                SELECT m.model_key, m.title, m.developer, m.url, m.updated_at,
                       (SELECT COUNT(*) FROM snapshots s WHERE s.model_key = m.model_key) AS snapshots
                FROM models m
                ORDER BY m.updated_at DESC
                """
            ).fetchall()
        return [dict(row) for row in rows]

    # ---------------------------------------------------------------- history

    def history(self, model_key: str, provider: str, limit: int = 500) -> list[dict]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM (
                    SELECT COALESCE(s.observed_at, s.fetched_at) AS at,
                           q.input_rub, q.output_rub, q.cache_read_rub,
                           q.cache_write_rub
                    FROM quotes q
                    JOIN snapshots s ON s.id = q.snapshot_id
                    WHERE s.model_key = ? AND q.provider = ?
                    ORDER BY COALESCE(s.observed_at, s.fetched_at) DESC
                    LIMIT ?
                )
                ORDER BY at ASC
                """,
                (model_key, provider, limit),
            ).fetchall()
        return [dict(row) for row in rows]

    def providers(self, model_key: str) -> list[str]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                """
                SELECT DISTINCT q.provider
                FROM quotes q
                JOIN snapshots s ON s.id = q.snapshot_id
                WHERE s.model_key = ?
                ORDER BY q.provider
                """,
                (model_key,),
            ).fetchall()
        return [row["provider"] for row in rows]

    # ------------------------------------------------------------------- meta

    def set_meta(self, key: str, value: str) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO meta (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, value),
            )

    def get_meta(self, key: str) -> str | None:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return row["value"] if row else None
