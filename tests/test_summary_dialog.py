from __future__ import annotations

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication  # noqa: E402

from chooseproviders.summary import BestPrice, SummaryRow  # noqa: E402
from chooseproviders.ui.summary_dialog import (  # noqa: E402
    COL_MODEL,
    COL_PRICE,
    COL_PROVIDER,
    COL_RATIO,
    SummaryWindow,
)


@pytest.fixture(scope="module", autouse=True)
def qt_app():
    application = QApplication.instance() or QApplication([])
    yield application


def make_rows() -> list[SummaryRow]:
    return [
        SummaryRow(
            "routerai:a",
            "Zeta",
            "Zed",
            20.0,
            None,
            inputs=["text"],
            prices={
                200_000: BestPrice(50.0, "A200", 200_000),
                1_000_000: BestPrice(100.0, "A1M", 1_048_576),
            },
        ),
        SummaryRow(
            "routerai:b",
            "Alpha",
            "Al",
            40.0,
            None,
            inputs=["text", "image"],
            prices={
                200_000: BestPrice(120.0, "B200", 200_000),
                1_000_000: BestPrice(200.0, "B1M", 1_048_576),
            },
        ),
        SummaryRow(
            "routerai:c",
            "Beta",
            None,
            None,
            None,
            inputs=["text"],
            prices={1_000_000: BestPrice(50.0, "C1M", 1_048_576)},
        ),
    ]


def make_window(tmp_path, **kwargs) -> SummaryWindow:
    return SummaryWindow(
        rows=make_rows(),
        updated=1000.0,
        auto_refresh=False,
        path=tmp_path / "summary.json",
        **kwargs,
    )


def test_table_sorted_by_price_for_default_limit(tmp_path):
    window = make_window(tmp_path)
    titles = [
        window.table.item(row, COL_MODEL).text()
        for row in range(window.table.rowCount())
    ]
    assert titles == ["Beta", "Zeta", "Alpha"]
    assert window.table.horizontalHeaderItem(COL_PROVIDER).text() == "Провайдер (1M)"
    assert window.table.item(0, COL_PROVIDER).text() == "C1M"
    window.close()


def test_intelligence_mode_filters_by_bounds(tmp_path):
    window = make_window(tmp_path)
    window.mode_combo.setCurrentIndex(1)
    assert window.table.rowCount() == 2
    assert window.table.item(0, COL_MODEL).text() == "Zeta"
    assert window.intel_from.isEnabled()

    window.intel_from.setValue(30.0)
    window.intel_to.setValue(50.0)
    assert window.table.rowCount() == 1
    assert window.table.item(0, COL_MODEL).text() == "Alpha"
    assert window.table.item(0, COL_RATIO).text() == "5,00"
    window.close()


def test_limit_switch_updates_provider_column(tmp_path):
    window = make_window(tmp_path)
    window.limit_combo.setCurrentIndex(0)
    assert window.table.horizontalHeaderItem(COL_PROVIDER).text() == "Провайдер (200K)"
    titles = [
        window.table.item(row, COL_MODEL).text()
        for row in range(window.table.rowCount())
    ]
    assert titles == ["Zeta", "Alpha", "Beta"]
    assert window.table.item(0, COL_PROVIDER).text() == "A200"
    # у Beta нет провайдера на 200K — цена и провайдер пустые
    assert window.table.item(2, COL_PRICE[200_000]).text() == "—"
    assert window.table.item(2, COL_PROVIDER).text() == "—"
    window.close()


def test_model_cell_keeps_model_key_for_opening_site(tmp_path):
    from PyQt6.QtCore import Qt

    window = make_window(tmp_path)
    item = window.table.item(0, COL_MODEL)
    assert item.data(Qt.ItemDataRole.UserRole) == "routerai:c"
    window.close()
