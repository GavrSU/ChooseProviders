from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def isolated_config(tmp_path, monkeypatch):
    """Ни один тест не должен писать в настоящий config.json пользователя."""
    monkeypatch.setenv("CHOOSEPROVIDERS_CONFIG", str(tmp_path / "config.json"))
