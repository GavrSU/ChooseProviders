from __future__ import annotations

import json
import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication, QMessageBox  # noqa: E402

from chooseproviders import opencode  # noqa: E402
from chooseproviders import opencode_fill  # noqa: E402
from chooseproviders.config import AppConfig  # noqa: E402
from chooseproviders.models import ModelMeta, ProviderQuote, Snapshot, utcnow  # noqa: E402
from chooseproviders.store import Store  # noqa: E402
from chooseproviders.ui.opencode_view import OpenCodeView  # noqa: E402

URL = "https://routerai.ru/models/deepseek/test"
MODEL_KEY = "routerai:deepseek/test"


@pytest.fixture(scope="module", autouse=True)
def qt_app():
    application = QApplication.instance() or QApplication([])
    yield application


def make_snapshot() -> Snapshot:
    meta = ModelMeta(
        key=MODEL_KEY,
        title="Test Model",
        url=URL,
        model_id="deepseek/test",
        context_window="200K",
        output_limit="8K",
        modalities_in=["text", "image"],
        modalities_out=["text"],
    )
    snapshot = Snapshot(
        model_key=MODEL_KEY,
        source="routerai",
        url=URL,
        fetched_at=utcnow(),
        parser_version="1",
        author="test",
        meta=meta,
        quotes=[
            ProviderQuote(
                provider="A",
                input_rub=1.0,
                output_rub=10.0,
                cache_read_rub=0.1,
            ),
            ProviderQuote(
                provider="B",
                input_rub=2.0,
                output_rub=20.0,
                cache_read_rub=0.2,
            ),
        ],
    )
    snapshot.ensure_id()
    return snapshot


def write_config(path, providers: dict) -> None:
    path.write_text(
        json.dumps({"$schema": opencode.SCHEMA_URL, "providers": providers}, indent=2),
        encoding="utf-8",
    )


def test_path_line_range_finds_nested_value(tmp_path):
    path = tmp_path / "oc.jsonc"
    write_config(
        path,
        {
            "routerai": {
                "models": {
                    "deepseek/test": {
                        "limit": {"context": 200_000, "output": 8_000},
                    }
                }
            }
        },
    )
    text = path.read_text(encoding="utf-8")
    member = opencode.find_member(
        text, ["providers", "routerai", "models", "deepseek/test", "limit", "context"]
    )
    assert member is not None
    assert text[member.value_start:member.value_end] == "200000"
    line_range = opencode.path_line_range(
        text, ["providers", "routerai", "models", "deepseek/test", "limit", "context"]
    )
    assert line_range is not None
    start, end = line_range
    assert "200000" in text[start:end]
    assert opencode.find_member(text, ["providers", "missing"]) is None


def test_build_model_takes_everything_from_page():
    snapshot = make_snapshot()
    model = opencode_fill.build_model(snapshot)

    assert model["name"] == "Test Model"
    assert model["limit"] == {"context": 200_000, "output": 8_000}
    assert model["cost"] == {"input": 1.0, "output": 10.0, "cache_read": 0.1}
    assert model["capabilities"]["tools"] is True
    assert model["capabilities"]["input"] == ["text", "image"]
    assert model["body"]["provider"]["only"] == ["a"]


def test_view_edits_json_and_skips_empty_optional_fields(tmp_path):
    config_path = tmp_path / "oc.jsonc"
    write_config(
        config_path,
        {
            "routerai": {
                "name": "RouterAI",
                "settings": {"baseURL": "https://routerai.ru/api/v1", "apiKey": "k"},
                "models": {
                    "deepseek/test": {
                        "name": "Old",
                        "limit": {"context": 1000, "output": 100},
                    }
                },
            }
        },
    )
    config = AppConfig(
        peer_name="test",
        opencode_config_path=str(config_path),
        selected_providers={MODEL_KEY: "A"},
    )
    view = OpenCodeView(config, Store(tmp_path / "prices.db"), home=tmp_path)
    view.set_context(MODEL_KEY, make_snapshot())

    assert view._model_id == "deepseek/test"
    assert view._widgets["context"].text().replace(" ", "") == "1000"
    assert view._widgets["name"].text() == "Old"

    # правка основного параметра попадает во временный конфиг, реальный не меняется
    view._widgets["context"].setText("300000")
    view._schedule(view._specs["context"])
    view._flush()
    document = opencode.Document.load(config_path)
    model = document.providers["routerai"]["models"]["deepseek/test"]
    assert model["limit"]["context"] == 1000
    assert "300000" in view.temp_edit.toPlainText()
    assert view._dirty
    assert len(view.temp_edit.extraSelections()) == 1

    view.save()
    document = opencode.Document.load(config_path)
    model = document.providers["routerai"]["models"]["deepseek/test"]
    assert model["limit"]["context"] == 300_000
    assert "reasoning" not in model
    assert not view._dirty

    # пустое необязательное поле показывает зелёный предпросмотр справа
    view._preview(view._specs["reasoning"])
    assert not view.preview_label.isHidden()
    assert '"reasoning": true' in view.preview_label.text()

    # после заполнения строка появляется, после очистки — исчезает
    reasoning = view._widgets["reasoning"]
    reasoning.setCurrentIndex(reasoning.findData(True))
    view._schedule(view._specs["reasoning"])
    view._flush()
    assert "reasoning" in view.temp_edit.toPlainText()
    view.save()
    document = opencode.Document.load(config_path)
    model = document.providers["routerai"]["models"]["deepseek/test"]
    assert model["reasoning"] is True

    reasoning.setCurrentIndex(reasoning.findData(None))
    view._schedule(view._specs["reasoning"])
    view._flush()
    view.save()
    document = opencode.Document.load(config_path)
    model = document.providers["routerai"]["models"]["deepseek/test"]
    assert "reasoning" not in model


def test_create_from_snapshot_stages_required_parameters(tmp_path):
    config_path = tmp_path / "oc.jsonc"
    write_config(config_path, {})
    config = AppConfig(peer_name="test", opencode_config_path=str(config_path))
    view = OpenCodeView(config, Store(tmp_path / "prices.db"), home=tmp_path)
    snapshot = make_snapshot()

    view.set_context(snapshot.model_key, snapshot)
    assert view.create_from_snapshot(snapshot)

    # до «Сохранить в конфиг» реальный файл не меняется
    document = opencode.Document.load(config_path)
    assert "routerai" not in document.providers
    assert view._dirty

    view.save()
    document = opencode.Document.load(config_path)
    model = document.providers["routerai"]["models"]["deepseek/test"]
    assert model["name"] == "Test Model"
    assert model["limit"] == {"context": 200_000, "output": 8_000}
    assert model["cost"]["input"] == 1.0
    assert model["capabilities"]["tools"] is True
    assert model["body"]["provider"]["only"] == ["a"]
    assert view._widgets["context"].text().replace(" ", "") == "200000"
    assert view._widgets["cost_input"].text() == "1"
    assert "reasoning" not in model
    assert '"providers"' in view.temp_edit.toPlainText()


def test_switch_model_keeps_staged_changes_and_shows_new_model(tmp_path):
    config_path = tmp_path / "oc.jsonc"
    write_config(
        config_path,
        {
            "routerai": {
                "name": "RouterAI",
                "settings": {"baseURL": "https://routerai.ru/api/v1", "apiKey": "k"},
                "models": {
                    "deepseek/test": {"name": "First", "limit": {"context": 1000}},
                    "deepseek/other": {"name": "Second", "limit": {"context": 2000}},
                },
            }
        },
    )
    config = AppConfig(peer_name="test", opencode_config_path=str(config_path))
    view = OpenCodeView(config, Store(tmp_path / "prices.db"), home=tmp_path)
    view.set_context("routerai:deepseek/test", make_snapshot())
    view._widgets["context"].setText("300000")
    view._schedule(view._specs["context"])
    # переключаемся, не дожидаясь таймера: незавершённая правка должна
    # примениться к первой модели, а не потеряться или помешать переключению
    view.select_model_key("routerai:deepseek/other")

    assert view._model_id == "deepseek/other"
    assert view._widgets["name"].text() == "Second"
    assert view._widgets["context"].text().replace(" ", "") == "2000"
    # правка первой модели осталась во временном конфиге
    assert "300000" in view.temp_edit.toPlainText()
    assert view._dirty

    view.save()
    document = opencode.Document.load(config_path)
    assert document.providers["routerai"]["models"]["deepseek/test"]["limit"]["context"] == 300_000
    assert document.providers["routerai"]["models"]["deepseek/other"]["limit"]["context"] == 2000


def test_delete_model_stages_until_save(tmp_path, monkeypatch):
    config_path = tmp_path / "oc.jsonc"
    write_config(
        config_path,
        {
            "routerai": {
                "name": "RouterAI",
                "settings": {"baseURL": "https://routerai.ru/api/v1", "apiKey": "k"},
                "models": {
                    "deepseek/test": {"name": "First"},
                    "deepseek/other": {"name": "Second"},
                },
            }
        },
    )
    config = AppConfig(peer_name="test", opencode_config_path=str(config_path))
    view = OpenCodeView(config, Store(tmp_path / "prices.db"), home=tmp_path)
    view.set_context("routerai:deepseek/test", None)
    monkeypatch.setattr(
        "chooseproviders.ui.opencode_view.QMessageBox.question",
        lambda *args, **kwargs: QMessageBox.StandardButton.Yes,
    )

    view.delete_current_model()

    # удаление видно только во временном конфиге
    document = opencode.Document.load(config_path)
    models = document.providers["routerai"]["models"]
    assert "deepseek/test" in models
    assert view._dirty
    assert "deepseek/test" not in view.temp_edit.toPlainText()

    view.save()
    document = opencode.Document.load(config_path)
    models = document.providers["routerai"]["models"]
    assert "deepseek/test" not in models
    assert "deepseek/other" in models
    assert view._model_id == "deepseek/other"


def test_reset_button_takes_site_value_and_cost_mode(tmp_path):
    config_path = tmp_path / "oc.jsonc"
    write_config(
        config_path,
        {
            "routerai": {
                "name": "RouterAI",
                "settings": {"baseURL": "https://routerai.ru/api/v1", "apiKey": "k"},
                "models": {
                    "deepseek/test": {
                        "name": "Old",
                        "limit": {"context": 1000, "output": 100},
                        "cost": {"input": 1.0, "output": 10.0, "cache_read": 0.1},
                    }
                },
            }
        },
    )
    config = AppConfig(peer_name="test", opencode_config_path=str(config_path))
    view = OpenCodeView(config, Store(tmp_path / "prices.db"), home=tmp_path)
    view.set_context("routerai:deepseek/test", make_snapshot())

    # цены совпали с расчётом программы — поля только для чтения
    assert view._cost_mode == "program"
    assert view._widgets["cost_input"].isReadOnly()

    # сброс контекста берёт значение со страницы
    view._reset_field(view._specs["context"])
    assert view._widgets["context"].text().replace(" ", "") == "200000"
    assert view._dirty

    # ручной режим разрешает ввод, «Из программы» возвращает расчёт
    view._set_cost_mode("manual", apply=False)
    assert not view._widgets["cost_input"].isReadOnly()
    view._widgets["cost_input"].setText("99")
    view._schedule(view._specs["cost_input"])
    view._flush()
    assert view._cost_mode == "manual"
    view._set_cost_mode("program", apply=True)
    assert view._widgets["cost_input"].text() == "1"
    assert view._cost_mode == "program"


def test_menu_contains_only_routerai_models_and_page_url(tmp_path):
    config_path = tmp_path / "oc.jsonc"
    write_config(
        config_path,
        {
            "routerai": {
                "settings": {"baseURL": "https://routerai.ru/api/v1"},
                "models": {
                    "deepseek/test": {"name": "First"},
                    "deepseek/other": {"name": "Second"},
                },
            },
            "ollama": {
                "settings": {"baseURL": "http://localhost:11434/v1"},
                "models": {"local/model": {"name": "Local"}},
            },
        },
    )
    config = AppConfig(peer_name="test", opencode_config_path=str(config_path))
    view = OpenCodeView(config, Store(tmp_path / "prices.db"), home=tmp_path)
    view.set_models([], None, None)
    texts = [action.text() for action in view.model_button.menu().actions() if action.text()]
    assert any("First" in text for text in texts)
    assert any("Second" in text for text in texts)
    assert not any("Local" in text for text in texts)
    # ссылка на страницу строится из baseURL и ID модели
    assert view.page_url_edit.text() == "https://routerai.ru/models/deepseek/test"


def test_external_config_change_is_picked_up_by_mtime(tmp_path):
    config_path = tmp_path / "oc.jsonc"
    write_config(
        config_path,
        {
            "routerai": {
                "settings": {"baseURL": "https://routerai.ru/api/v1"},
                "models": {"deepseek/test": {"name": "First"}},
            }
        },
    )
    config = AppConfig(peer_name="test", opencode_config_path=str(config_path))
    view = OpenCodeView(config, Store(tmp_path / "prices.db"), home=tmp_path)
    view.set_context("routerai:deepseek/test", make_snapshot())

    write_config(
        config_path,
        {
            "routerai": {
                "settings": {"baseURL": "https://routerai.ru/api/v1"},
                "models": {
                    "deepseek/test": {"name": "First"},
                    "deepseek/second": {"name": "Second"},
                },
            }
        },
    )
    view.doc.mtime = 0  # имитируем изменившийся файл
    view._check_disk_changes()

    texts = [action.text() for action in view.model_button.menu().actions() if action.text()]
    assert any("Second" in text for text in texts)
    assert "Second" in view.real_edit.toPlainText()




def test_wheel_does_not_change_combo_and_scrolls_form(tmp_path):
    from PyQt6.QtCore import QPoint, QPointF, Qt
    from PyQt6.QtGui import QWheelEvent
    from PyQt6.QtWidgets import QScrollArea

    config_path = tmp_path / "oc.jsonc"
    write_config(
        config_path,
        {
            "routerai": {
                "settings": {"baseURL": "https://routerai.ru/api/v1"},
                "models": {"deepseek/test": {"name": "Test"}},
            }
        },
    )
    config = AppConfig(peer_name="test", opencode_config_path=str(config_path))
    view = OpenCodeView(config, Store(tmp_path / "prices.db"), home=tmp_path)
    view.resize(560, 430)
    view.show()
    QApplication.processEvents()

    combo = view._widgets["tools"]
    combo.setCurrentIndex(1)
    scroll = view.findChild(QScrollArea)
    bar = scroll.verticalScrollBar()
    bar.setValue(0)
    pos = QPointF(combo.width() / 2, combo.height() / 2)
    event = QWheelEvent(
        pos,
        QPointF(combo.mapToGlobal(pos.toPoint())),
        QPoint(0, 0),
        QPoint(0, -120),
        Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier,
        Qt.ScrollPhase.NoScrollPhase,
        False,
    )
    QApplication.sendEvent(combo, event)

    assert combo.currentIndex() == 1  # выбор не изменился
    assert bar.value() > 0  # колесо прокрутило контейнер с параметрами
    view.close()
