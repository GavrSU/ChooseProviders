from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Callable, Sequence

from ..models import Snapshot

LogFn = Callable[[str], None]

_SLUG_RE = re.compile(r"[^A-Za-z0-9._-]+")


def _slug(model_key: str) -> str:
    return _SLUG_RE.sub("_", model_key)[:120]


class FolderTransport:
    """Общая папка (Syncthing, OneDrive, Dropbox, сетевая шара).

    Работает как store-and-forward: файлы лежат, пока кто-нибудь их не заберёт.
    """

    name = "папка"

    def __init__(self, root: str | Path, log: LogFn | None = None):
        self.root = Path(root).expanduser()
        self.log = log or (lambda _: None)

    @property
    def available(self) -> bool:
        return bool(str(self.root)) and self.root.is_dir()

    def _snapshot_dir(self) -> Path:
        return self.root / "snapshots"

    def pull(self) -> list[Snapshot]:
        if not self.available:
            return []
        snapshots: list[Snapshot] = []
        for path in self._snapshot_dir().rglob("*.json"):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                snapshots.append(Snapshot.from_json(data))
            except (OSError, ValueError) as exc:
                self.log(f"Папка: пропущен файл {path.name}: {exc}")
        return snapshots

    def push(self, snapshots: Sequence[Snapshot]) -> int:
        if not self.available:
            return 0
        directory = self._snapshot_dir()
        directory.mkdir(parents=True, exist_ok=True)
        written = 0
        for snapshot in snapshots:
            target = directory / _slug(snapshot.model_key)
            target.mkdir(parents=True, exist_ok=True)
            path = target / f"{snapshot.ensure_id()}.json"
            if path.exists():
                continue
            tmp = path.with_suffix(".json.tmp")
            tmp.write_text(
                json.dumps(snapshot.to_json(), ensure_ascii=False, indent=1),
                encoding="utf-8",
            )
            os.replace(tmp, path)
            written += 1
        return written
