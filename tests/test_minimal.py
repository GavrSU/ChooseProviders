from __future__ import annotations

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication  # noqa: E402

from chooseproviders.ui.minimal import MinimalRow, MinimalView  # noqa: E402


@pytest.fixture(scope="module", autouse=True)
def qt_app():
    application = QApplication.instance() or QApplication([])
    yield application


def make_rows() -> list[MinimalRow]:
    return [
        MinimalRow("Ambient", 55, "fp4", 1.67, 0.63, 164.25),
        MinimalRow("Pareto Inference", 92, "fp8", 2.53, 0.64, 168.60),
        MinimalRow("Wafer", None, None, 1.34, 0.71, 176.84),
    ]


def test_rows_and_chosen_provider_highlight():
    view = MinimalView()
    view.set_models([("u1", "k1", "Model One")], "u1", "u1")
    view.set_model("k1", make_rows(), "Pareto Inference", 0.64)

    assert view.table.rowCount() == 3
    assert view.table.item(0, 0).text() == "Ambient"
    assert view.table.item(1, 0).text() == "✓ Pareto Inference"
    assert view.table.item(1, 0).font().bold()
    assert view.table.item(0, 1).text() == "55"
    assert view.table.item(2, 1).text() == "—"
    assert view.table.item(0, 3).text() == "1,67"
    assert view.table.item(0, 4).text() == "0,63"
    assert view.table.item(0, 5).text() == "164,25"
    assert "Выбран: Pareto Inference" in view.selected_label.text()
    assert "0,64" in view.selected_label.text()


def test_selected_provider_outside_top_five_is_reported():
    view = MinimalView()
    view.set_model("k1", make_rows(), "Missing", 0.9)
    assert "не в топ-5" in view.selected_label.text()


def test_choose_button_emits_provider():
    view = MinimalView()
    view.set_model("k1", make_rows(), None, None)
    captured: list[tuple[str, str]] = []
    view.provider_chosen.connect(lambda key, provider: captured.append((key, provider)))

    view.table.selectRow(0)
    view.choose_button.click()
    assert captured == [("k1", "Ambient")]


def test_limits_emit_on_change_but_not_on_set():
    view = MinimalView()
    view.set_model("k1", make_rows(), None, None)
    captured: list[tuple[str, int]] = []
    view.limits_changed.connect(lambda key, context: captured.append((key, context)))

    view.set_limits(380_000)
    assert captured == []
    assert view.context() == 380_000

    view.context_spin.setValue(390_000)
    assert captured[-1] == ("k1", 390_000)


def test_apply_button_emits_current_context():
    view = MinimalView()
    view.set_model("k1", make_rows(), None, None)
    view.set_limits(380_000)
    captured: list[tuple[str, int]] = []
    view.apply_requested.connect(lambda key, context: captured.append((key, context)))

    view.apply_button.click()
    assert captured == [("k1", 380_000)]


def test_model_menu_marks_chosen_model_and_emits_url():
    view = MinimalView()
    view.set_models(
        [("u1", "k1", "Model One"), ("u2", "k2", "Model Two")],
        "u1",
        "u2",
    )

    actions = view.model_button.menu().actions()
    assert "Model One" in actions[0].text()
    assert "Model Two" in actions[1].text()
    assert not actions[0].text().startswith("✓")
    assert actions[1].text().startswith("✓")
    assert view.model_button.text().startswith("Model One")

    captured: list[str] = []
    view.model_requested.connect(captured.append)
    actions[0].trigger()
    assert captured == ["u1"]


def test_clear_model_disables_config_fields():
    view = MinimalView()
    view.set_model("k1", make_rows(), None, None)
    assert view.context_spin.isEnabled()

    view.clear_model()
    assert not view.context_spin.isEnabled()
    assert not view.apply_button.isEnabled()
    assert not view.choose_button.isEnabled()
    assert view.table.rowCount() == 0


def test_graph_button_opens_prices_and_disables_without_model():
    view = MinimalView()
    assert not view.graph_button.isEnabled()

    view.set_model("k1", make_rows(), None, None)
    captured: list[int] = []
    view.graph_requested.connect(captured.append)
    assert view.graph_button.isEnabled()
    view.graph_button.click()
    assert captured == [0]

    view.clear_model()
    assert not view.graph_button.isEnabled()


def test_context_menu_opens_prices_and_simulation(monkeypatch):
    from PyQt6.QtCore import QPoint
    from PyQt6.QtWidgets import QMenu

    view = MinimalView()
    view.set_model("k1", make_rows(), None, None)
    captured: list[int] = []
    view.graph_requested.connect(captured.append)

    monkeypatch.setattr(QMenu, "exec", lambda self, *args: self.actions()[0])
    view._table_menu(QPoint(1, 1))
    monkeypatch.setattr(QMenu, "exec", lambda self, *args: self.actions()[1])
    view._table_menu(QPoint(1, 1))
    assert captured == [0, 1]


def test_notice_lives_in_selected_line_and_resets_with_model():
    view = MinimalView()
    view.set_model("k1", make_rows(), "Pareto Inference", 0.64)
    view.set_notice("контекст сохранён в opencode.jsonc")
    assert "Выбран: Pareto Inference" in view.selected_label.text()
    assert "контекст сохранён" in view.selected_label.text()

    # при смене модели старое сообщение не тянется за ней
    view.set_model("k2", make_rows(), None, None)
    assert "контекст сохранён" not in view.selected_label.text()
