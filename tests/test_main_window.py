from __future__ import annotations

import json
import os
from datetime import timedelta

import pytest
from PyQt6.QtCore import QEvent, QPointF, Qt
from PyQt6.QtGui import QMouseEvent

from chooseproviders import opencode
from chooseproviders.config import AppConfig
from chooseproviders.models import ModelMeta, ProviderQuote, Snapshot, utcnow
from chooseproviders.store import Store
from chooseproviders.ui.main_window import Card, MainWindow
from chooseproviders.ui.peers import PeersView

URL = "https://routerai.ru/models/deepseek/test"


def make_snapshot() -> Snapshot:
    meta = ModelMeta(key="routerai:deepseek/test", title="Test", url=URL)
    snapshot = Snapshot(
        model_key=meta.key,
        source="routerai",
        url=URL,
        fetched_at=utcnow(),
        parser_version="1",
        author="test",
        meta=meta,
        quotes=[ProviderQuote(provider="A", input_rub=1.0, output_rub=2.0)],
    )
    snapshot.ensure_id()
    return snapshot


def test_models_come_only_from_opencode_config(tmp_path, qt_app, monkeypatch):
    monkeypatch.setattr(AppConfig, "save", lambda self: None)
    store = Store(tmp_path / "prices.db")
    # старая/тестовая модель осталась в базе, но её нет в конфиге
    store.add_snapshot(make_snapshot())
    config_path = tmp_path / "oc.jsonc"
    config_path.write_text(
        json.dumps(
            {
                "providers": {
                    "routerai": {
                        "name": "RouterAI",
                        "settings": {"baseURL": "https://routerai.ru/api/v1"},
                        "models": {"deepseek/only": {"name": "Only"}},
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    config = AppConfig(
        watchlist=[URL],
        hidden_models=[URL],
        opencode_config_path=str(config_path),
        server_enabled=False,
    )
    window = MainWindow(store, config, home=tmp_path)
    try:
        entries = window._model_entries()
        assert [entry[0] for entry in entries] == [
            "https://routerai.ru/models/deepseek/only"
        ]
        assert entries[0][2] == "Only"
        # watchlist и выбранная модель подтянуты к конфигу
        assert window.config.watchlist == ["https://routerai.ru/models/deepseek/only"]
        assert window.config.selected_model == "https://routerai.ru/models/deepseek/only"
        assert window.config.hidden_models == []
    finally:
        window.close()


@pytest.fixture(scope="module")
def qt_app():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PyQt6.QtWidgets import QApplication

    application = QApplication.instance() or QApplication([])
    yield application


def test_price_card_shows_shared_check_and_author(tmp_path, qt_app):
    store = Store(tmp_path / "prices.db")
    old = make_snapshot()
    old.fetched_at = utcnow() - timedelta(hours=3)
    store.add_snapshot(old, origin="peer")

    class FakeSync:
        def price_state(self):
            return {
                "at": utcnow().isoformat(),
                "by": "test",
                "plan_at": (utcnow() + timedelta(minutes=8)).isoformat(),
                "plan_by": "test",
            }

    window = MainWindow.__new__(MainWindow)
    window.store = store
    window.config = AppConfig(peer_name="test")
    window.sync = FakeSync()
    window.card_updated = Card("Цены проверены")
    window._render_updated(old)

    # крупная цифра — общая проверка сети, а не возраст самих цен
    assert window.card_updated.value.text() in {"0 с назад", "только что"}
    assert "обновил этот компьютер" in window.card_updated.sub.text()
    assert "след. через" in window.card_updated.sub.text()
    # возраст текущих значений остался в подсказке
    assert "держатся 3 ч" in window.card_updated.toolTip()

    # возраст пересчитывается по таймеру, не дожидаясь перезапуска
    old.fetched_at = utcnow() - timedelta(hours=5)
    window._render_updated(old)
    assert "держатся 5 ч" in window.card_updated.toolTip()


def test_price_line_names_author_and_plan():
    window = MainWindow.__new__(MainWindow)
    window.config = AppConfig(peer_name="Me")

    class FakeSync:
        def price_state(self):
            return {
                "at": (utcnow() - timedelta(minutes=4, seconds=40)).isoformat(),
                "by": "HOME-PC",
                "plan_at": (utcnow() + timedelta(minutes=8)).isoformat(),
                "plan_by": "HOME-PC",
            }

    window.sync = FakeSync()
    line = window._price_line()
    assert "цены: 4 мин назад" in line
    assert "обновил HOME-PC" in line
    assert "след. через" in line
    assert "(HOME-PC)" in line


def test_peers_tab_shows_who_parses_prices_next(tmp_path, qt_app):
    view = PeersView()
    rows = [
        {
            "key": "1",
            "name": "HOME-PC",
            "address": "http://10.0.0.2:8787",
            "source": "прямое",
            "last_seen": utcnow(),
            "first_seen": utcnow() - timedelta(days=2),
            "seen_count": 5,
            "active_days": 2,
            "seen_hours": 3,
        }
    ]
    prices = {
        "at": (utcnow() - timedelta(minutes=4, seconds=40)).isoformat(),
        "by": "HOME-PC",
        "plan_at": (utcnow() + timedelta(minutes=8, seconds=40)).isoformat(),
        "plan_by": "HOME-PC",
    }
    view.set_peers(
        rows,
        "Me",
        True,
        [],
        cloud_state="подключено · узлов 1",
        last_sync=utcnow(),
        prices=prices,
    )
    assert view.table.columnCount() == 7
    assert view.table.horizontalHeaderItem(6).text() == "Цены"
    assert view.table.item(0, 6).text() == "через 8 мин"
    assert "цены: 4 мин назад (HOME-PC)" in view.hint.text()
    assert "след. через 8 мин (HOME-PC)" in view.hint.text()

def test_minimal_view_top5_and_provider_choice(tmp_path, qt_app, monkeypatch):
    monkeypatch.setattr(AppConfig, "save", lambda self: None)
    monkeypatch.setenv("OPENCODE_CONFIG", str(tmp_path / "oc.jsonc"))
    store = Store(tmp_path / "prices.db")
    meta = ModelMeta(key="routerai:deepseek/test", title="Test", url=URL)
    snapshot = Snapshot(
        model_key=meta.key,
        source="routerai",
        url=URL,
        fetched_at=utcnow(),
        parser_version="1",
        author="test",
        meta=meta,
        quotes=[
            ProviderQuote(
                provider="A",
                endpoint_id="1",
                input_rub=1.0,
                output_rub=10.0,
                cache_read_rub=0.1,
                quant="fp8",
            ),
            ProviderQuote(
                provider="B",
                endpoint_id="2",
                input_rub=2.0,
                output_rub=20.0,
                cache_read_rub=0.2,
                quant="fp4",
            ),
            ProviderQuote(
                provider="C",
                endpoint_id="3",
                input_rub=3.0,
                output_rub=30.0,
                cache_read_rub=0.3,
            ),
        ],
    )
    snapshot.ensure_id()
    store.add_snapshot(snapshot)

    config = AppConfig(
        peer_name="test",
        watchlist=[URL],
        server_enabled=False,
        selected_model=URL,
        selected_providers={},
        opencode_config_path=str(tmp_path / "oc.jsonc"),
        minimal_ui=True,
    )
    (tmp_path / "oc.jsonc").write_text(
        json.dumps(
            {
                "providers": {
                    "routerai": {
                        "name": "RouterAI",
                        "models": {
                            "deepseek/test": {
                                "name": "Test",
                                "body": {"provider": {"only": ["b"]}},
                                "limit": {"context": 200_000, "output": 8_000},
                            }
                        },
                    }
                }
            }
        ),
        encoding="utf-8",
    )

    window = MainWindow(store, config, home=tmp_path)
    view = window.minimal

    # приложение помнит, что последним был минимальный экран
    assert window.views.currentWidget() is view
    assert view.table.rowCount() == 3
    assert view.table.item(0, 0).text() == "A"
    # выбранный провайдер берётся из body.provider.only конфига OpenCode
    assert "Выбран: B" in view.selected_label.text()
    assert view.context() == 200_000
    # в минимальном режиме окно заметно компактнее расширенного
    # (+18 % по высоте на запас под нижнюю строку, но всё ещё компактно)
    assert window.width() <= 760 and window.height() <= 490
    # строка состояния и статус peer в компактном окне скрыты, в расширенном — видны
    assert window.statusBar().isHidden()
    assert not window._status_action.isVisible()

    config.select_provider("routerai:deepseek/test", "")
    view.table.selectRow(0)
    view.choose_button.click()
    assert config.selected_provider("routerai:deepseek/test") == "A"
    assert view.table.item(0, 0).text() == "✓ A"

    document = opencode.Document.load(tmp_path / "oc.jsonc")
    model = document.providers["routerai"]["models"]["deepseek/test"]
    assert model["body"]["provider"]["only"] == ["a"]

    window._show_advanced()
    assert window.views.currentWidget() is window.advanced
    assert not window.statusBar().isHidden()
    assert window._status_action.isVisible()
    item = window.model_list.currentItem()
    assert item is not None and item.text().startswith("✓ ")

    # кнопка в расширенном виде пишет того же провайдера в конфиг OpenCode
    combo_index = window.provider_combo.findText("C")
    assert combo_index >= 0
    window.provider_combo.setCurrentIndex(combo_index)
    window.choose_provider_button.click()
    assert config.selected_provider("routerai:deepseek/test") == "C"
    document = opencode.Document.load(tmp_path / "oc.jsonc")
    model = document.providers["routerai"]["models"]["deepseek/test"]
    assert model["body"]["provider"]["only"] == ["c"]

    window._show_minimal()
    assert window.views.currentWidget() is view
    window.close()


def test_titlebar_is_frameless_and_drags_window(tmp_path, qt_app, monkeypatch):
    monkeypatch.setattr(AppConfig, "save", lambda self: None)
    store = Store(tmp_path / "prices.db")
    store.add_snapshot(make_snapshot())
    config = AppConfig(peer_name="test", watchlist=[URL], server_enabled=False)

    window = MainWindow(store, config, home=tmp_path)
    # системного заголовка больше нет: шапку рисуем сами
    assert window.windowFlags() & Qt.WindowType.FramelessWindowHint
    assert window._min_button is not None
    assert window._max_button is not None
    assert window._close_button is not None

    window.move(100, 100)
    start = window.pos()
    bar = window._titlebar
    bar.mousePressEvent(
        QMouseEvent(
            QEvent.Type.MouseButtonPress,
            QPointF(10, 10),
            QPointF(start.x() + 10, start.y() + 4),
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
    )
    bar.mouseMoveEvent(
        QMouseEvent(
            QEvent.Type.MouseMove,
            QPointF(10, 10),
            QPointF(start.x() + 60, start.y() + 34),
            Qt.MouseButton.NoButton,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
    )
    assert (window.x(), window.y()) == (start.x() + 50, start.y() + 30)
    window.close()

def test_advanced_has_connected_computers_tab(tmp_path, qt_app, monkeypatch):
    monkeypatch.setattr(AppConfig, "save", lambda self: None)
    store = Store(tmp_path / "prices.db")
    store.add_snapshot(make_snapshot())
    store.record_peer("Remote-PC", "http://remote:8787", source="прямое")

    config = AppConfig(peer_name="Me", watchlist=[URL], server_enabled=False)
    window = MainWindow(store, config, home=tmp_path)
    try:
        assert window.tabs.indexOf(window.peers_view) >= 0
        window._refresh_peers()
        assert window.peers_view.table.rowCount() == 1
        assert window.peers_view.table.item(0, 1).text() == "Remote-PC"
    finally:
        window.close()


def test_direct_config_edit_updates_prices_list(tmp_path, qt_app, monkeypatch):
    monkeypatch.setattr(AppConfig, "save", lambda self: None)
    config_path = tmp_path / "oc.jsonc"

    def write(models):
        config_path.write_text(
            json.dumps(
                {
                    "providers": {
                        "routerai": {
                            "settings": {"baseURL": "https://routerai.ru/api/v1"},
                            "models": models,
                        }
                    }
                }
            ),
            encoding="utf-8",
        )

    write({"deepseek/first": {"name": "First"}})
    config = AppConfig(
        opencode_config_path=str(config_path),
        server_enabled=False,
    )
    window = MainWindow(Store(tmp_path / "prices.db"), config, home=tmp_path)
    try:
        assert window.model_list.count() == 1

        # пользователь вручную добавил модель в opencode.jsonc
        write(
            {
                "deepseek/first": {"name": "First"},
                "deepseek/second": {"name": "Second"},
            }
        )
        window.opencode_view.doc.mtime = 0
        window.opencode_view._check_disk_changes()

        titles = [
            window.model_list.item(i).text() for i in range(window.model_list.count())
        ]
        assert any("Second" in title for title in titles)
        assert "https://routerai.ru/models/deepseek/second" in window.config.watchlist
    finally:
        window.close()
