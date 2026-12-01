from __future__ import annotations

import os

import pytest

from chooseproviders.config import AppConfig
from chooseproviders.models import ModelMeta, ProviderQuote, Snapshot, utcnow
from chooseproviders.opencode import parse_jsonc
from chooseproviders.store import Store
from chooseproviders.ui.opencode_dialog import OpencodeDialog

CONFIG = """{
  // мой конфиг
  "model": "routerai/deepseek",
  "providers": {
    "routerai": {
      "name": "RouterAI",
      "settings": {"baseURL": "https://routerai.ru/api/v1", "apiKey": "sk-test"},
      "models": {
        "deepseek/deepseek-v4.1-flash-1017": {
          "name": "DS4.1",
          "body": {"provider": {"only": ["pearl-research"]}},
          "limit": {"context": 380000, "output": 64000}
        },
        "sber/gigachat-4": {"name": "gigachat"}
      }
    }
  },
  "mcp": {"keep": true}
}
"""


@pytest.fixture(scope="module")
def qt_app():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PyQt6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


@pytest.fixture(autouse=True)
def isolate_app_config(tmp_path, monkeypatch):
    """Диалог при сохранении сохраняет и config.json приложения — не трогаем настоящий."""
    import chooseproviders.config as config_module

    monkeypatch.setattr(config_module, "config_file", lambda: tmp_path / "app-config.json")


@pytest.fixture(autouse=True)
def no_modals(monkeypatch):
    """Модальные окна в тестах блокируют прогон — отвечаем «да» автоматически."""
    from PyQt6.QtWidgets import QMessageBox

    class Stub:
        StandardButton = QMessageBox.StandardButton
        ButtonRole = QMessageBox.ButtonRole

        @staticmethod
        def warning(*_args, **_kwargs):
            return QMessageBox.StandardButton.Ok

        @staticmethod
        def critical(*_args, **_kwargs):
            return QMessageBox.StandardButton.Ok

        @staticmethod
        def information(*_args, **_kwargs):
            return QMessageBox.StandardButton.Ok

        @staticmethod
        def question(*_args, **_kwargs):
            return QMessageBox.StandardButton.Yes

    monkeypatch.setattr("chooseproviders.ui.opencode_dialog.QMessageBox", Stub)


def make_snapshot() -> Snapshot:
    quotes = [
        ProviderQuote(provider="Wafer", input_rub=4.24, output_rub=58.0, cache_read_rub=1.18),
        ProviderQuote(
            provider="Pearl Research", input_rub=5.88, output_rub=35.0, cache_read_rub=0.35
        ),
        ProviderQuote(provider="Cloud RU", input_rub=8.0, output_rub=30.0, cache_read_rub=0.5),
    ]
    meta = ModelMeta(
        key="routerai:deepseek/deepseek-v4.1-flash-1017",
        title="DeepSeek",
        url="https://routerai.ru/models/deepseek/deepseek-v4.1-flash-1017",
    )
    snapshot = Snapshot(
        model_key=meta.key,
        source="routerai",
        url=meta.url,
        fetched_at=utcnow(),
        parser_version="1",
        author="test",
        meta=meta,
        quotes=quotes,
    )
    snapshot.ensure_id()
    return snapshot


@pytest.fixture
def setup(tmp_path, qt_app):
    store = Store(tmp_path / "prices.db")
    store.add_snapshot(make_snapshot())
    path = tmp_path / "opencode.jsonc"
    path.write_text(CONFIG, encoding="utf-8")
    config = AppConfig(watchlist=[], server_enabled=False)
    config.opencode_config_path = str(path)
    dialog = OpencodeDialog(config, store)
    yield dialog, path
    dialog._dirty = False
    dialog._advanced_dirty = False
    dialog.close()


def test_loads_providers(setup):
    dialog, _ = setup
    assert list(dialog.providers) == ["routerai"]
    assert dialog._current == "routerai"
    assert dialog.model_table.rowCount() == 2
    assert dialog.model_table.item(0, 0).text() == "deepseek/deepseek-v4.1-flash-1017"
    assert dialog.model_table.item(0, 7).text() == "pearl-research"
    assert dialog.base_url_edit.text() == "https://routerai.ru/api/v1"


def test_prices_use_pinned_provider(setup):
    dialog, _ = setup
    dialog._fill_costs_from_db()
    first, second = dialog._model_rows
    # привязка pearl-research важнее самого дешёвого (Wafer)
    assert first[1]["cost"] == {"input": 5.88, "output": 35.0, "cache_read": 0.35}
    # у второй модели нет данных в базе
    assert "cost" not in second[1]


def test_prices_fall_back_to_best_session(setup):
    dialog, _ = setup
    pins = dialog._model_rows[0][1]["body"]["provider"]["only"]
    assert pins == ["pearl-research"]
    dialog._model_rows[0][1]["body"]["provider"]["only"] = []
    dialog._fill_costs_from_db()
    # Wafer дешевле по входу (4.24), но при 97 % кэша сессия дороже:
    # Pearl Research выигрывает за счёт кэша 0.35 против 1.18 ₽/M.
    assert dialog._model_rows[0][1]["cost"]["input"] == 5.88


def test_editing_model_cost_updates_dict(setup):
    dialog, _ = setup
    table = dialog.model_table
    table.item(1, 4).setText("2,5")
    table.item(1, 5).setText("7")
    table.item(1, 3).setText("5000")
    model = dialog._model_rows[1][1]
    assert model["cost"] == {"input": 2.5, "output": 7.0}
    assert model["limit"] == {"output": 5000}
    assert dialog._dirty


def test_invalid_number_is_reverted(setup):
    dialog, _ = setup
    table = dialog.model_table
    table.item(1, 4).setText("abc")
    assert table.item(1, 4).text() == ""
    assert "cost" not in dialog._model_rows[1][1]


def test_rename_model(setup):
    dialog, _ = setup
    table = dialog.model_table
    table.item(1, 0).setText("sber/gigachat-4-pro")
    assert dialog._model_rows[1][0] == "sber/gigachat-4-pro"
    assert "sber/gigachat-4-pro" in dialog.providers["routerai"]["models"]
    assert "sber/gigachat-4" not in dialog.providers["routerai"]["models"]


def test_duplicate_model_rejected(setup):
    dialog, _ = setup
    table = dialog.model_table
    table.item(1, 0).setText("deepseek/deepseek-v4.1-flash-1017")
    assert table.item(1, 0).text() == "sber/gigachat-4"


def test_rename_provider(setup):
    dialog, _ = setup
    dialog.id_edit.setText("my-router")
    dialog._on_id_edited()
    assert list(dialog.providers) == ["my-router"]
    assert dialog._current == "my-router"


def test_rename_provider_rejects_bad_id(setup):
    dialog, _ = setup
    dialog.id_edit.setText("плохой id")
    dialog._on_id_edited()
    assert list(dialog.providers) == ["routerai"]
    assert dialog.id_edit.text() == "routerai"


def test_advanced_applies_raw_json(setup):
    dialog, _ = setup
    data = dict(dialog.providers["routerai"])
    data["headers"] = {"X-Team": "platform"}
    dialog.advanced_edit.setPlainText(__import__("json").dumps(data))
    assert dialog._advanced_dirty
    assert dialog._apply_advanced(verbose=False)
    assert dialog.providers["routerai"]["headers"] == {"X-Team": "platform"}


def test_advanced_invalid_json_blocks(setup):
    dialog, _ = setup
    dialog.advanced_edit.setPlainText("{ broken")
    assert dialog._advanced_dirty
    assert not dialog._apply_advanced(verbose=False)
    assert dialog.providers["routerai"]["name"] == "RouterAI"


def test_save_keeps_other_keys_and_backup(setup):
    dialog, path = setup
    dialog._fill_costs_from_db()
    assert dialog._save()

    text = path.read_text(encoding="utf-8")
    data = parse_jsonc(text)
    assert "// мой конфиг" in text
    assert data["model"] == "routerai/deepseek"
    assert data["mcp"] == {"keep": True}
    cost = data["providers"]["routerai"]["models"]["deepseek/deepseek-v4.1-flash-1017"]["cost"]
    assert cost["input"] == 5.88

    backup = path.with_name(path.name + ".bak")
    assert backup.exists()
    assert parse_jsonc(backup.read_text(encoding="utf-8"))["providers"]["routerai"]["models"][
        "deepseek/deepseek-v4.1-flash-1017"
    ].get("cost") is None
    assert not dialog._dirty


def test_add_provider_and_save(setup):
    dialog, path = setup
    dialog._add_provider()
    assert len(dialog.providers) == 2
    dialog.id_edit.setText("gateway")
    dialog._on_id_edited()
    dialog.name_edit.setText("Шлюз")
    dialog.name_edit.textEdited.emit("Шлюз")
    assert dialog._save()

    data = parse_jsonc(path.read_text(encoding="utf-8"))
    assert data["providers"]["gateway"]["name"] == "Шлюз"
    assert data["providers"]["gateway"]["package"]


def test_missing_file_created_on_save(tmp_path, qt_app):
    config = AppConfig(watchlist=[], server_enabled=False)
    config.opencode_config_path = str(tmp_path / "sub" / "opencode.jsonc")
    store = Store(tmp_path / "prices.db")
    dialog = OpencodeDialog(config, store)
    assert not dialog.doc.exists
    dialog._add_provider()
    assert dialog._save()
    data = parse_jsonc((tmp_path / "sub" / "opencode.jsonc").read_text(encoding="utf-8"))
    assert data["$schema"].startswith("https://opencode.ai/")
    assert "new-provider" in data["providers"]
    dialog._dirty = False
    dialog.close()


def test_save_writes_app_config_to_isolated_path(setup, tmp_path):
    dialog, _ = setup
    assert dialog._save()
    isolated = (tmp_path / "app-config.json").read_text(encoding="utf-8")
    assert '"watchlist": []' in isolated
