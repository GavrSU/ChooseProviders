from __future__ import annotations

import os

import pytest
from PyQt6.QtCore import Qt

from chooseproviders.config import ModelLimits
from chooseproviders.models import ProviderQuote
from chooseproviders.ui import theme
from chooseproviders.ui.table import (
    COL_COST,
    COL_FILL,
    COL_SPEED,
    COL_WARMUP,
    COST_COLUMNS,
    LimitsProxyModel,
    ProviderTableModel,
    Row,
)

COL_PROVIDER = 0
COL_INPUT = 1


@pytest.fixture(scope="module", autouse=True)
def qt_app():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PyQt6.QtWidgets import QApplication

    application = QApplication.instance() or QApplication([])
    yield application


def make_row(input_price: float, output_price: float, cache: float | None = 1.0, provider="Alpha") -> Row:
    return Row(
        quote=ProviderQuote(
            provider=provider,
            input_rub=input_price,
            output_rub=output_price,
            cache_read_rub=cache,
        )
    )


def test_no_limits_passes_everything():
    row = make_row(100.0, 500.0)
    assert row.fits(ModelLimits())
    assert row.violation(ModelLimits()) == ""


def test_input_limit():
    row = make_row(10.0, 1.0)
    assert row.fits(ModelLimits(input=10.0))
    assert row.exceeds(ModelLimits(input=9.99))
    assert "вход" in row.violation(ModelLimits(input=9.99))


def test_output_limit():
    row = make_row(1.0, 30.0)
    assert row.fits(ModelLimits(output=30.0))
    assert row.exceeds(ModelLimits(output=29.0))
    assert "выход" in row.violation(ModelLimits(output=29.0))


def test_cache_limit():
    row = make_row(1.0, 1.0, cache=0.5)
    assert row.fits(ModelLimits(cache=0.5))
    assert row.exceeds(ModelLimits(cache=0.4))
    assert "кэш" in row.violation(ModelLimits(cache=0.4))


def test_missing_cache_with_limit():
    row = make_row(1.0, 1.0, cache=None)
    limits = ModelLimits(cache=1.0)
    assert row.exceeds(limits)
    assert "кэш не указан" in row.violation(limits)


def test_all_limits_reported():
    row = make_row(50.0, 60.0, cache=5.0)
    text = row.violation(ModelLimits(input=10.0, output=20.0, cache=1.0))
    assert "вход" in text and "выход" in text and "кэш" in text


def build_proxy(rows: list[Row], limits: ModelLimits, column: int, order) -> tuple[ProviderTableModel, LimitsProxyModel]:

    model = ProviderTableModel()
    model.set_rows(rows, limits)
    proxy = LimitsProxyModel()
    proxy.setSourceModel(model)
    proxy.sort(column, order)
    return model, proxy


def providers(model: ProviderTableModel, proxy: LimitsProxyModel) -> list[str]:
    return [
        model.row_at(proxy.mapToSource(proxy.index(index, 0)).row()).quote.provider
        for index in range(proxy.rowCount())
    ]


@pytest.fixture
def rows() -> list[Row]:
    return [
        make_row(5.0, 10.0, provider="Cheap"),
        make_row(100.0, 200.0, provider="Pricey"),
        make_row(8.0, 20.0, provider="Middle"),
    ]


def test_oversized_providers_go_bottom_ascending(rows):

    limits = ModelLimits(input=10.0)
    model, proxy = build_proxy(rows, limits, COL_INPUT, Qt.SortOrder.AscendingOrder)
    assert providers(model, proxy) == ["Cheap", "Middle", "Pricey"]


def test_oversized_providers_go_bottom_descending(rows):

    limits = ModelLimits(input=10.0)
    model, proxy = build_proxy(rows, limits, COL_INPUT, Qt.SortOrder.DescendingOrder)
    assert providers(model, proxy) == ["Middle", "Cheap", "Pricey"]


def test_oversized_providers_go_bottom_by_name(rows):

    limits = ModelLimits(input=10.0)
    model, proxy = build_proxy(rows, limits, COL_PROVIDER, Qt.SortOrder.DescendingOrder)
    # внутри проходящих — обычная сортировка по имени, Pricey внизу
    assert providers(model, proxy) == ["Middle", "Cheap", "Pricey"]


def test_cache_limit_moves_rows_down(rows):

    rows[0].quote.cache_read_rub = 5.0
    rows[1].quote.cache_read_rub = 0.1
    model, proxy = build_proxy(
        rows, ModelLimits(cache=1.0), COL_INPUT, Qt.SortOrder.AscendingOrder
    )
    # Cheap выпадает по кэшу (5 ₽ > 1 ₽) и уходит вниз, оставшиеся — по входу
    assert providers(model, proxy) == ["Middle", "Pricey", "Cheap"]


def test_no_limits_keeps_plain_sorting(rows):

    model, proxy = build_proxy(rows, ModelLimits(), COL_INPUT, Qt.SortOrder.DescendingOrder)
    assert providers(model, proxy) == ["Pricey", "Middle", "Cheap"]


def test_model_counts_fitting(rows):
    model = ProviderTableModel()
    model.set_rows(rows, ModelLimits(input=10.0))
    assert model.count_fitting() == 2
    model.set_limits(ModelLimits())
    assert model.count_fitting() == 3


def test_cost_columns_display(rows):
    model = ProviderTableModel()
    model.set_rows(
        rows,
        ModelLimits(),
        costs={
            "bad": {"Cheap": 6.0, "Middle": 8.0},
            "normal": {"Cheap": 4.5, "Middle": 12.345},
            "good": {"Cheap": 3.0, "Middle": 9.0},
        },
    )
    assert model.headerData(COL_COST, Qt.Orientation.Horizontal) == "₽/M норм."
    assert model.headerData(COST_COLUMNS["bad"], Qt.Orientation.Horizontal) == "₽/M плохой"
    # выбранный сценарий выделен жирным
    assert model.headerData(COL_COST, Qt.Orientation.Horizontal, Qt.ItemDataRole.FontRole).bold()
    assert not model.headerData(
        COST_COLUMNS["bad"], Qt.Orientation.Horizontal, Qt.ItemDataRole.FontRole
    ).bold()

    assert model.data(model.index(0, COL_COST)) == "4,50"
    assert model.data(model.index(1, COL_COST)) == "—"
    assert model.data(model.index(2, COL_COST)) == "12,35"
    assert model.data(model.index(0, COST_COLUMNS["good"])) == "3,00"

    proxy = LimitsProxyModel()
    proxy.setSourceModel(model)
    proxy.sort(COL_COST, Qt.SortOrder.AscendingOrder)
    assert providers(model, proxy) == ["Cheap", "Middle", "Pricey"]


def test_fill_column_display(rows):
    model = ProviderTableModel()
    model.set_rows(
        rows,
        ModelLimits(),
        fill_costs={
            "normal": {"Cheap": 123.456, "Middle": 99.0},
        },
    )
    assert model.headerData(COL_FILL, Qt.Orientation.Horizontal) == "1M контекста, ₽"
    assert model.data(model.index(0, COL_FILL)) == "123,46"
    assert model.data(model.index(2, COL_FILL)) == "99,00"
    assert model.data(model.index(1, COL_FILL)) == "—"
    assert model.data(model.index(0, COL_FILL), Qt.ItemDataRole.UserRole) == 123.456


def test_best_cost_is_highlighted_per_scenario(rows):
    model = ProviderTableModel()
    model.set_rows(
        rows,
        ModelLimits(),
        costs={
            "bad": {"Cheap": 9.0, "Middle": 9.0, "Pricey": 1.0},
            "normal": {"Cheap": 4.0, "Middle": 2.0, "Pricey": 1.0},
            "good": {"Cheap": 0.5, "Middle": 2.0, "Pricey": 9.0},
        },
    )
    # «хороший» сценарий: дешёвый кэш выводит Cheap вперёд
    cheap_good = model.data(model.index(0, COST_COLUMNS["good"]), Qt.ItemDataRole.ForegroundRole)
    assert cheap_good.color().name() == theme.success().name()
    # «плохой»: побеждает Pricey
    pricey_bad = model.data(model.index(1, COST_COLUMNS["bad"]), Qt.ItemDataRole.ForegroundRole)
    assert pricey_bad.color().name() == theme.success().name()
    # обычная строка без подсветки: в «нормальном» побеждает Pricey
    assert model.data(model.index(0, COL_COST), Qt.ItemDataRole.ForegroundRole) is None


def test_best_cost_skips_providers_over_limit(rows):
    model = ProviderTableModel()
    # Pricey дороже лимита по входу, поэтому лучшим считается Middle
    model.set_rows(
        rows,
        ModelLimits(input=10.0),
        costs={"normal": {"Cheap": 4.0, "Pricey": 1.0, "Middle": 2.0}},
    )
    cheap = model.data(model.index(0, COL_COST), Qt.ItemDataRole.ForegroundRole)
    pricey = model.data(model.index(1, COL_COST), Qt.ItemDataRole.ForegroundRole)
    middle = model.data(model.index(2, COL_COST), Qt.ItemDataRole.ForegroundRole)
    assert cheap is None
    assert pricey.color().name() == theme.muted().name()
    assert middle.color().name() == theme.success().name()


def test_set_costs_recomputes_best(rows):
    model = ProviderTableModel()
    model.set_rows(rows, ModelLimits(), costs={"normal": {"Cheap": 4.0, "Middle": 2.0}})
    model.set_costs({"normal": {"Cheap": 1.0, "Middle": 9.0}}, "normal")
    cheap = model.data(model.index(0, COL_COST), Qt.ItemDataRole.ForegroundRole)
    middle = model.data(model.index(2, COL_COST), Qt.ItemDataRole.ForegroundRole)
    assert cheap.color().name() == theme.success().name()
    # обычно цвет берётся из темы — роль не переопределяется
    assert middle is None


def test_speed_column_display_and_sort(rows):
    rows[0].speed_tps = 134.0
    rows[1].speed_tps = None
    rows[2].speed_tps = 93.5
    model = ProviderTableModel()
    model.set_rows(rows, ModelLimits())

    assert model.headerData(COL_SPEED, Qt.Orientation.Horizontal) == "Ток/с"
    assert model.data(model.index(0, COL_SPEED)) == "134"
    assert model.data(model.index(1, COL_SPEED)) == "—"
    assert model.data(model.index(2, COL_SPEED)) == "93,5"
    unknown = model.data(model.index(1, COL_SPEED), Qt.ItemDataRole.ForegroundRole)
    assert unknown.color().name() == theme.muted().name()

    proxy = LimitsProxyModel()
    proxy.setSourceModel(model)
    # без скорости — всегда внизу, в обе стороны
    model.set_rows(rows, ModelLimits())
    proxy.sort(COL_SPEED, Qt.SortOrder.AscendingOrder)
    assert providers(model, proxy) == ["Middle", "Cheap", "Pricey"]
    proxy.sort(COL_SPEED, Qt.SortOrder.DescendingOrder)
    assert providers(model, proxy) == ["Cheap", "Middle", "Pricey"]


def test_warmup_column_shows_absolute_cost(rows):
    model = ProviderTableModel()
    model.set_rows(
        rows,
        ModelLimits(),
        costs={"normal": {"Cheap": 4.0, "Middle": 2.0}},
        warmup={"Cheap": 1.34, "Middle": 1.67},
        warmup_tokens=316_000,
    )

    assert model.headerData(COL_WARMUP, Qt.Orientation.Horizontal) == "Прогрев, ₽"
    assert model.data(model.index(0, COL_WARMUP)) == "1,34"
    assert model.data(model.index(1, COL_WARMUP)) == "—"
    assert model.data(model.index(2, COL_WARMUP)) == "1,67"

    tip = model.data(model.index(0, COL_WARMUP), Qt.ItemDataRole.ToolTipRole)
    assert "316 000" in tip
    assert "1,34" in tip

    # сортировка по прогреву: дешёвый — первым, без данных — в конце
    proxy = LimitsProxyModel()
    proxy.setSourceModel(model)
    proxy.sort(COL_WARMUP, Qt.SortOrder.AscendingOrder)
    assert providers(model, proxy) == ["Cheap", "Middle", "Pricey"]
