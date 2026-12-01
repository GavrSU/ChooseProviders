from __future__ import annotations

from dataclasses import dataclass

from PyQt6.QtCore import QAbstractTableModel, QModelIndex, QSortFilterProxyModel, Qt
from PyQt6.QtGui import QBrush, QFont

from ..config import ModelLimits
from ..estimate import fmt_int
from ..models import ProviderQuote, fmt_price
from . import theme

COLUMNS = [
    "Провайдер",
    "Вход, ₽",
    "Выход, ₽",
    "Кэш, ₽",
    "Ток/с",
    "Контекст",
    "Квант",
    "Прогрев, ₽",
    "₽/M плохой",
    "₽/M норм.",
    "₽/M хороший",
    "1M контекста, ₽",
]

COST_COLUMNS = {"bad": 8, "normal": 9, "good": 10}
COL_COST = COST_COLUMNS["normal"]
COL_SPEED = 4
COL_WARMUP = 7
COL_FILL = 11

SCENARIO_TITLES = {"bad": "Плохой", "normal": "Нормальный", "good": "Хороший"}


@dataclass
class Row:
    quote: ProviderQuote
    speed_tps: float | None = None

    def fits(self, limits: ModelLimits) -> bool:
        return limits.fits(self.quote.input_rub, self.quote.output_rub, self.quote.cache_read_rub)

    def exceeds(self, limits: ModelLimits) -> bool:
        return not self.fits(limits)

    def violation(self, limits: ModelLimits) -> str:
        reasons = []
        quote = self.quote
        if limits.input is not None and quote.input_rub > limits.input:
            reasons.append(f"вход {quote.input_rub:.2f} ₽ > {limits.input:.2f} ₽")
        if limits.output is not None and quote.output_rub > limits.output:
            reasons.append(f"выход {quote.output_rub:.2f} ₽ > {limits.output:.2f} ₽")
        if limits.cache is not None:
            if quote.cache_read_rub is None:
                reasons.append("кэш не указан")
            elif quote.cache_read_rub > limits.cache:
                reasons.append(f"кэш {quote.cache_read_rub:.2f} ₽ > {limits.cache:.2f} ₽")
        return "; ".join(reasons)


def _column_scenario(column: int) -> str | None:
    for key, index in COST_COLUMNS.items():
        if index == column:
            return key
    return None


def _fmt_speed(value: float | None) -> str:
    """134.0 -> '134'; 93.5 -> '93,5'; без данных — прочерк."""
    if value is None:
        return "—"
    if abs(value - round(value)) < 0.05:
        return f"{int(round(value))}"
    return f"{value:.1f}".replace(".", ",")


class ProviderTableModel(QAbstractTableModel):
    def __init__(self) -> None:
        super().__init__()
        self._rows: list[Row] = []
        self._limits = ModelLimits()
        # сценарий -> провайдер -> ₽ за 1M токенов
        self._costs: dict[str, dict[str, float]] = {}
        self._best: dict[str, str] = {}
        self._best_fill: str | None = None
        self._selected = "normal"
        # провайдер -> стоимость прогрева текущего контекста, ₽
        self._warmup: dict[str, float] = {}
        self._warmup_tokens = 0
        # сценарий -> провайдер -> стоимость заполнения 1M новых токенов, ₽
        self._fill_costs: dict[str, dict[str, float]] = {}

    # ------------------------------------------------------------------ api

    def set_rows(
        self,
        rows: list[Row],
        limits: ModelLimits | None = None,
        costs: dict[str, dict[str, float]] | None = None,
        selected: str = "normal",
        warmup: dict[str, float] | None = None,
        warmup_tokens: int = 0,
        fill_costs: dict[str, dict[str, float]] | None = None,
    ) -> None:
        self.beginResetModel()
        self._rows = rows
        self._limits = limits or ModelLimits()
        self._costs = {key: dict(value) for key, value in (costs or {}).items()}
        self._selected = selected
        self._warmup = dict(warmup or {})
        self._warmup_tokens = warmup_tokens
        self._fill_costs = {
            key: dict(value) for key, value in (fill_costs or {}).items()
        }
        self._recompute_best()
        self.endResetModel()

    def set_limits(self, limits: ModelLimits) -> None:
        """Лимиты изменились — перекрасить и пересортировать строки."""
        self.beginResetModel()
        self._limits = limits
        self._recompute_best()
        self.endResetModel()

    def set_costs(
        self,
        costs: dict[str, dict[str, float]],
        selected: str = "normal",
        warmup: dict[str, float] | None = None,
        warmup_tokens: int = 0,
        fill_costs: dict[str, dict[str, float]] | None = None,
    ) -> None:
        """Пересчитать колонки ₽/M и прогрев (например, при смене условий сессии)."""
        self.beginResetModel()
        self._costs = {key: dict(value) for key, value in costs.items()}
        self._selected = selected
        self._warmup = dict(warmup or {})
        self._warmup_tokens = warmup_tokens
        self._fill_costs = {
            key: dict(value) for key, value in (fill_costs or {}).items()
        }
        self._recompute_best()
        self.endResetModel()

    def _recompute_best(self) -> None:
        self._best = {}
        for key, values in self._costs.items():
            eligible = [
                (provider, value)
                for provider, value in values.items()
                if any(
                    row.quote.provider == provider and row.fits(self._limits)
                    for row in self._rows
                )
            ]
            if not eligible:
                eligible = list(values.items())
            if eligible:
                self._best[key] = min(eligible, key=lambda pair: pair[1])[0]
        self._best_fill = None
        fill_values = self._fill_costs.get(self._selected, {})
        if fill_values:
            eligible_fill = [
                (provider, value)
                for provider, value in fill_values.items()
                if any(
                    row.quote.provider == provider and row.fits(self._limits)
                    for row in self._rows
                )
            ]
            if not eligible_fill:
                eligible_fill = list(fill_values.items())
            if eligible_fill:
                self._best_fill = min(eligible_fill, key=lambda pair: pair[1])[0]

    @property
    def limits(self) -> ModelLimits:
        return self._limits

    def row_at(self, index: int) -> Row | None:
        if 0 <= index < len(self._rows):
            return self._rows[index]
        return None

    def count_fitting(self) -> int:
        return sum(1 for row in self._rows if row.fits(self._limits))

    # -------------------------------------------------------------- qt model

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:  # noqa: N802
        return 0 if parent.isValid() else len(self._rows)

    def columnCount(self, parent: QModelIndex = QModelIndex()) -> int:  # noqa: N802
        return 0 if parent.isValid() else len(COLUMNS)

    def headerData(  # noqa: N802
        self, section: int, orientation: Qt.Orientation, role: int = Qt.ItemDataRole.DisplayRole
    ):
        if orientation != Qt.Orientation.Horizontal:
            return section + 1 if role == Qt.ItemDataRole.DisplayRole else None
        if role == Qt.ItemDataRole.DisplayRole:
            return COLUMNS[section]
        if role == Qt.ItemDataRole.FontRole:
            font = QFont()
            key = _column_scenario(section)
            font.setBold(key is not None and key == self._selected)
            return font
        if role == Qt.ItemDataRole.ToolTipRole:
            if section == COL_SPEED:
                return (
                    "Скорость генерации провайдера: медиана за 7 дней\n"
                    "со страницы провайдера (обновляется не чаще раза в 12 часов)."
                )
            if section == COL_WARMUP:
                return (
                    "Сколько стоит один раз прогреть кэш на текущий контекст:\n"
                    "токены контекста × цена записи (или входа). Это разовая плата, не ₽/M."
                )
            if section == COL_FILL:
                return (
                    "Сколько стоит добавить 1M новых токенов контекста при текущем лимите.\n"
                    "Учитываются компактизации, кэш и холодный первый запрос каждого окна.\n"
                    "Показан выбранный сценарий кэша."
                )
            key = _column_scenario(section)
            if key is not None:
                return f"Стоимость сессии в сценарии «{SCENARIO_TITLES[key]}», ₽ за 1M токенов"
        return None

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        row = self._rows[index.row()]
        column = index.column()
        quote = row.quote
        scenario = _column_scenario(column)

        if role == Qt.ItemDataRole.DisplayRole:
            if column == 0:
                return quote.provider
            if column == 1:
                return fmt_price(quote.input_rub)
            if column == 2:
                return fmt_price(quote.output_rub)
            if column == 3:
                return fmt_price(quote.cache_read_rub)
            if column == 4:
                return _fmt_speed(row.speed_tps)
            if column == 5:
                return quote.context or "—"
            if column == 6:
                return quote.quant or "—"
            if column == COL_WARMUP:
                value = self._warmup.get(quote.provider)
                return "—" if value is None else f"{value:,.2f}".replace(",", " ").replace(".", ",")
            if column == COL_FILL:
                value = self._fill_costs.get(self._selected, {}).get(quote.provider)
                return "—" if value is None else f"{value:,.2f}".replace(",", " ").replace(".", ",")
            if scenario is not None:
                value = self._costs.get(scenario, {}).get(quote.provider)
                return "—" if value is None else f"{value:,.2f}".replace(",", " ").replace(".", ",")
            return None

        if role == Qt.ItemDataRole.UserRole:
            if column == 1:
                return quote.input_rub
            if column == 2:
                return quote.output_rub
            if column == 3:
                return quote.cache_read_rub if quote.cache_read_rub is not None else float("inf")
            if column == COL_SPEED:
                return row.speed_tps if row.speed_tps is not None else 0.0
            if column == COL_WARMUP:
                return self._warmup.get(quote.provider, float("inf"))
            if column == COL_FILL:
                return self._fill_costs.get(self._selected, {}).get(
                    quote.provider, float("inf")
                )
            if scenario is not None:
                return self._costs.get(scenario, {}).get(quote.provider, float("inf"))
            return str(self.data(index, Qt.ItemDataRole.DisplayRole) or "").lower()

        if role == Qt.ItemDataRole.TextAlignmentRole:
            if column in (1, 2, 3, 4, COL_WARMUP, COL_FILL) or scenario is not None:
                return int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            return int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)

        if role == Qt.ItemDataRole.ForegroundRole:
            if not row.fits(self._limits):
                return QBrush(theme.muted())
            if scenario is not None and quote.provider == self._best.get(scenario):
                return QBrush(theme.success())
            if column == COL_FILL and quote.provider == self._best_fill:
                return QBrush(theme.success())
            if column == 3 and quote.cache_read_rub is None:
                return QBrush(theme.muted())
            if column == COL_SPEED and row.speed_tps is None:
                return QBrush(theme.muted())
            return None

        if role == Qt.ItemDataRole.ToolTipRole:
            speed = (
                f"Скорость: {_fmt_speed(row.speed_tps)} ток/с (медиана за 7 дней)"
                if row.speed_tps is not None
                else "Скорость: нет данных"
            )
            parts = [
                f"<b>{quote.provider}</b>",
                f"Вход: {fmt_price(quote.input_rub)}",
                f"Выход: {fmt_price(quote.output_rub)}",
                f"Кэш (чтение): {fmt_price(quote.cache_read_rub)}",
                f"Кэш (запись): {fmt_price(quote.cache_write_rub)}",
                speed,
                f"Контекст: {quote.context or '—'}",
                f"Квант: {quote.quant or '—'}",
            ]
            if quote.provider_tag:
                parts.append(f"Провайдер: {quote.provider_tag}")
            if quote.endpoint_id:
                parts.append(f"Endpoint: {quote.endpoint_id}")
            warmup = self._warmup.get(quote.provider)
            if warmup is not None:
                tokens = (
                    f" на {fmt_int(self._warmup_tokens)} токенов" if self._warmup_tokens else ""
                )
                money = f"{warmup:.2f}".replace(".", ",")
                parts.append(f"Прогрев кэша{tokens}: {money} ₽ (разово, по цене записи)")
            if scenario is not None:
                value = self._costs.get(scenario, {}).get(quote.provider)
                if value is not None:
                    parts.append(
                        f"Сценарий «{SCENARIO_TITLES[scenario]}»: {value:.2f} ₽ за 1M токенов"
                    )
            fill = self._fill_costs.get(self._selected, {}).get(quote.provider)
            if fill is not None:
                parts.append(
                    f"Заполнить 1M нового контекста: <b>{fill:.2f} ₽</b> "
                    f"(сценарий «{SCENARIO_TITLES[self._selected]}»)"
                )
            if row.exceeds(self._limits):
                parts.append(
                    f"<b style='color:{theme.danger().name()}'>"
                    f"Выше лимита: {row.violation(self._limits)}</b>"
                )
            return "<br>".join(parts)

        return None


class LimitsProxyModel(QSortFilterProxyModel):
    """Сортировка, в которой провайдеры вне лимита всегда уходят вниз.

    Внутри групп «проходят / не проходят» работает обычная сортировка по колонке.
    """

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setSortRole(Qt.ItemDataRole.UserRole)
        self.setDynamicSortFilter(True)

    def lessThan(self, left: QModelIndex, right: QModelIndex) -> bool:  # noqa: N802
        model = self.sourceModel()
        if isinstance(model, ProviderTableModel):
            left_row = model.row_at(left.row())
            right_row = model.row_at(right.row())
            if left_row is not None and right_row is not None:
                if left.column() == COL_SPEED and (
                    (left_row.speed_tps is None) != (right_row.speed_tps is None)
                ):
                    # Провайдеры без скорости всегда внизу, как и не прошедшие лимит.
                    if self.sortOrder() == Qt.SortOrder.AscendingOrder:
                        return right_row.speed_tps is None
                    return left_row.speed_tps is None
                left_fits = left_row.fits(model.limits)
                right_fits = right_row.fits(model.limits)
                if left_fits != right_fits:
                    # Не прошедшие лимит всегда ниже, независимо от направления сортировки.
                    if self.sortOrder() == Qt.SortOrder.AscendingOrder:
                        return left_fits
                    return not left_fits
        return super().lessThan(left, right)
