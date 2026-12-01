from __future__ import annotations

from typing import Protocol, Sequence

from ..models import Snapshot


class SyncTransport(Protocol):
    name: str

    def pull(self) -> list[Snapshot]:
        """Забрать снимки из канала. Ошибки канала не должны ронять синхронизацию."""

    def push(self, snapshots: Sequence[Snapshot]) -> int:
        """Отдать свои снимки в канал. Вернуть количество отправленных."""
