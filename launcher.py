"""Точка входа для сборки EXE (PyInstaller)."""

from __future__ import annotations

import sys
from pathlib import Path

# при запуске из исходников без установки пакета
sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))

from chooseproviders.app import run_gui  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(run_gui())
