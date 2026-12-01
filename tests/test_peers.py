from __future__ import annotations

import os
from datetime import timedelta

import pytest

from chooseproviders.models import utcnow
from chooseproviders.ui import theme
from chooseproviders.ui.peers import PeersView


@pytest.fixture(scope="module")
def qt_app():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PyQt6.QtWidgets import QApplication

    application = QApplication.instance() or QApplication([])
    yield application


def make_row(name: str, address: str, last, days: int = 3) -> dict:
    now = utcnow()
    return {
        "key": f"name:{name.lower()}",
        "name": name,
        "address": address,
        "source": "прямое",
        "first_seen": now - timedelta(days=days),
        "last_seen": last,
        "seen_count": 10,
        "active_days": days,
        "seen_hours": days * 4,
    }


def test_peers_view_marks_online_and_adds_configured(qt_app):
    now = utcnow()
    rows = [
        make_row("Alpha", "http://alpha:8787", now),
        make_row("Beta", "http://beta:8787", now - timedelta(hours=2)),
    ]
    view = PeersView()
    view.set_peers(
        rows,
        "HOME-PC",
        True,
        ["http://beta:8787", "http://gamma:8787"],
        now=now,
    )

    # Alpha, Beta и настроенный Gamma (Beta не дублируется)
    assert view.table.rowCount() == 3
    names = [view.table.item(index, 1).text() for index in range(3)]
    assert names[0] == "Alpha"
    assert set(names) == {"Alpha", "Beta", "gamma:8787"}

    colors = [view.table.item(index, 0).foreground().color().name() for index in range(3)]
    assert colors[0] == theme.success().name()
    assert colors[1] == theme.muted().name()
    assert colors[2] == theme.muted().name()

    assert view.table.item(0, 5).text() == "3"
    assert "В сети: 1 из 3" in view.hint.text()
    assert "HOME-PC" in view.self_label.text()
    assert "сервер включён" in view.self_label.text()


def test_peers_view_empty_state(qt_app):
    view = PeersView()
    view.set_peers([], "HOME-PC", False, [])
    assert view.table.rowCount() == 0
    assert not view.empty.isHidden()
    assert "сервер выключен" in view.self_label.text()
