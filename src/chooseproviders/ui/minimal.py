"""Минималистичный экран: топ-5 провайдеров и длина контекста.

Задача экрана — за пару секунд выбрать провайдера и поправить контекст.
Всё остальное (история, выход, лимиты, формула) остаётся в расширенном виде.
"""

from __future__ import annotations

from dataclasses import dataclass

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import QColor, QFont
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMenu,
    QPushButton,
    QSizePolicy,
    QSpinBox,
    QTabWidget,
    QTableWidget,
    QTableWidgetItem,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from . import theme

MINIMAL_COLUMNS = ["Провайдер", "Ток/с", "Квант", "Прогрев, ₽", "₽/M норм.", "1M, ₽"]


class TabStack(QTabWidget):
    """Вкладки, которые не требуют места под скрытую страницу.

    Иначе компактный экран цен растягивался бы до ширины редактора OpenCode.
    """

    def sizeHint(self):  # noqa: N802
        widget = self.currentWidget()
        return widget.sizeHint() if widget is not None else super().sizeHint()

    def minimumSizeHint(self):  # noqa: N802
        widget = self.currentWidget()
        return (
            widget.minimumSizeHint()
            if widget is not None
            else super().minimumSizeHint()
        )


@dataclass
class MinimalRow:
    provider: str
    speed_tps: float | None
    quant: str | None
    warmup: float
    cost_normal: float
    fill_cost: float = 0.0


def _fmt_money(value: float) -> str:
    return f"{value:,.2f}".replace(",", " ").replace(".", ",")


def _fmt_speed(value: float | None) -> str:
    if value is None:
        return "—"
    if abs(value - round(value)) < 0.05:
        return f"{int(round(value))}"
    return f"{value:.1f}".replace(".", ",")


class MinimalView(QWidget):
    model_requested = pyqtSignal(str)
    provider_chosen = pyqtSignal(str, str)  # model_key, provider
    limits_changed = pyqtSignal(str, int)  # model_key, context
    apply_requested = pyqtSignal(str, int)  # model_key, context
    advanced_requested = pyqtSignal()
    tab_changed = pyqtSignal(int)
    graph_requested = pyqtSignal(int)  # 0 — цены, 1 — симуляция

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._model_key = ""
        self._rows: list[MinimalRow] = []
        self._selected_provider: str | None = None
        self._selected_cost: float | None = None
        self._notice = ""
        self._notice_detail = ""
        self._syncing = False
        self._config_view = None
        self._build()

    # ------------------------------------------------------------------ ui

    def _build(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(6, 4, 6, 4)
        outer.setSpacing(4)

        self.tabs = TabStack()
        self.prices_tab = QWidget()
        layout = QVBoxLayout(self.prices_tab)
        layout.setContentsMargins(6, 2, 6, 2)
        layout.setSpacing(6)

        self.model_button = QToolButton()
        self.model_button.setObjectName("minimalModel")
        self.model_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.model_button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
        self.model_button.setToolTip("Выбрать модель")
        model_font = QFont(self.font())
        model_font.setPointSizeF(model_font.pointSizeF() + 2)
        model_font.setBold(True)
        self.model_button.setFont(model_font)
        self.graph_button = QPushButton("Графики")
        self.graph_button.setToolTip(
            "Графики цен и симуляция для текущей модели.\n"
            "То же меню — правый клик по строке провайдера."
        )
        self.graph_button.clicked.connect(lambda: self.graph_requested.emit(0))
        self.graph_button.setEnabled(False)
        self.advanced_button = QPushButton("Расширенный интерфейс")
        self.advanced_button.clicked.connect(self.advanced_requested.emit)

        top = QHBoxLayout()
        top.addWidget(self.model_button)
        top.addStretch(1)
        top.addWidget(self.graph_button)
        top.addWidget(self.advanced_button)
        layout.addLayout(top)

        self.selected_label = QLabel("Провайдер не выбран")
        self.selected_label.setStyleSheet(f"color: {theme.muted_css()};")
        # длинное сообщение не должно расширять компактное окно
        self.selected_label.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )

        self.network_label = QLabel()
        self.network_label.setStyleSheet(f"color: {theme.muted_css()};")
        self.network_label.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )
        self.network_label.setToolTip(
            "Синхронизация — последний обмен данными с устройствами.\n"
            "Цены — когда сайт проверял любой компьютер сети; в скобках — кто именно.\n"
            "След. — когда цены проверит следующий узел по общему плану."
        )

        self.table = QTableWidget(0, len(MINIMAL_COLUMNS))
        self.table.setHorizontalHeaderLabels(MINIMAL_COLUMNS)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(34)
        self.table.setShowGrid(False)
        self.table.setAlternatingRowColors(True)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.table.itemSelectionChanged.connect(self._sync_choose_button)
        self.table.cellDoubleClicked.connect(lambda *_: self._choose())
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._table_menu)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for column in range(1, len(MINIMAL_COLUMNS)):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
            alignment = (
                Qt.AlignmentFlag.AlignHCenter
                if column == 2
                else Qt.AlignmentFlag.AlignRight
            )
            self.table.horizontalHeaderItem(column).setTextAlignment(
                alignment | Qt.AlignmentFlag.AlignVCenter
            )
        header.setHighlightSections(False)
        header.setMinimumSectionSize(62)
        self.table.horizontalHeaderItem(0).setTextAlignment(
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        )
        self.table.horizontalHeaderItem(0).setToolTip(
            "Двойной клик по строке — выбрать провайдера"
        )
        self.table.horizontalHeaderItem(1).setToolTip(
            "Скорость генерации: медиана за 7 дней со страницы провайдера"
        )
        self.table.horizontalHeaderItem(3).setToolTip(
            "Сколько стоит один раз прогреть кэш на текущий контекст"
        )
        self.table.horizontalHeaderItem(4).setToolTip(
            "Стоимость сессии в нормальном сценарии, ₽ за 1M токенов"
        )
        self.table.horizontalHeaderItem(5).setToolTip(
            "Сколько стоит заполнить 1M новых токенов контекста\n"
            "при текущем лимите, с компактизациями и кэшем"
        )

        # единственная строка под таблицей: контекст + действия
        context_label = QLabel("Контекст, ток.")
        self.context_spin = QSpinBox()
        self.context_spin.setRange(1_000, 2_000_000)
        self.context_spin.setSingleStep(1_000)
        self.context_spin.setGroupSeparatorShown(True)
        self.context_spin.valueChanged.connect(self._on_limits_changed)
        self.choose_button = QPushButton("Выбрать провайдера")
        self.choose_button.setToolTip(
            "Запомнить провайдера и привязать к нему модель в OpenCode\n"
            "(body.provider.only). Если модели нет в конфиге — выбор\n"
            "останется только в приложении."
        )
        self.choose_button.setEnabled(False)
        self.choose_button.clicked.connect(self._choose)
        self.apply_button = QPushButton("Применить")
        self.apply_button.setToolTip(
            "Записать limit.context этой модели в opencode.json(c).\n"
            "Таблица пересчитывается сразу, кнопка нужна только для записи."
        )
        self.apply_button.clicked.connect(self._apply)

        bottom = QHBoxLayout()
        bottom.setSpacing(6)
        bottom.addWidget(context_label)
        bottom.addWidget(self.context_spin)
        bottom.addStretch(1)
        bottom.addWidget(self.choose_button)
        bottom.addWidget(self.apply_button)

        # всё содержимое — одной колонкой без пустых полос между блоками
        layout.addWidget(self.selected_label)
        layout.addWidget(self.network_label)
        layout.addWidget(self.table)
        layout.addLayout(bottom)
        layout.addStretch(1)

        self.tabs.addTab(self.prices_tab, "Цены")
        self.tabs.currentChanged.connect(self.tab_changed.emit)
        outer.addWidget(self.tabs)

        self.clear_model()

    def add_config_tab(self, widget: QWidget) -> None:
        self._config_view = widget
        self.tabs.addTab(widget, "OpenCode")

    def current_tab(self) -> int:
        return self.tabs.currentIndex()

    def set_current_tab(self, index: int) -> None:
        self.tabs.setCurrentIndex(index)

    def set_network(self, text: str) -> None:
        self.network_label.setText(text)

    def apply_theme(self) -> None:
        self.selected_label.setStyleSheet(f"color: {theme.muted_css()};")
        self.network_label.setStyleSheet(f"color: {theme.muted_css()};")
        if self._config_view is not None:
            self._config_view.apply_theme()
        # выбранная строка красится одинаково во всех ячейках, включая текущую
        base = theme.base()
        accent = theme.accent()
        mix = QColor(
            round(base.red() * 0.75 + accent.red() * 0.25),
            round(base.green() * 0.75 + accent.green() * 0.25),
            round(base.blue() * 0.75 + accent.blue() * 0.25),
        )
        text = theme.text().name()
        self.table.setStyleSheet(
            "QTableWidget {"
            f" selection-background-color: {mix.name()};"
            f" selection-color: {text};"
            " outline: 0;"
            "}"
            "QTableWidget::item:selected {"
            f" background: {mix.name()};"
            f" color: {text};"
            "}"
        )

    # ------------------------------------------------------------------ api

    def set_models(
        self,
        entries: list[tuple[str, str, str]],
        current_url: str | None,
        chosen_url: str | None,
    ) -> None:
        """Кнопка сверху: текущая модель + меню со всеми моделями."""
        menu = QMenu(self)
        title = "Нет модели"
        for url, _key, item_title in entries:
            mark = "✓  " if url == chosen_url else "     "
            action = menu.addAction(mark + item_title)
            action.setData(url)
            action.triggered.connect(
                lambda _checked=False, value=url: self.model_requested.emit(value)
            )
            if url == current_url:
                title = item_title
        self.model_button.setMenu(menu)
        # длинное название модели не должно распирать окно
        shown = title if len(title) <= 26 else title[:25] + "…"
        self.model_button.setText(f"{shown}  ▾")
        self.model_button.setToolTip(f"Выбрать модель\nСейчас: {title}")
        if self._config_view is not None:
            self._config_view.set_models(entries, current_url, chosen_url)

    def set_model(
        self,
        model_key: str,
        rows: list[MinimalRow],
        selected_provider: str | None,
        selected_cost: float | None,
    ) -> None:
        if model_key != self._model_key:
            # сообщение о прошлой модели к новой не относится
            self._notice = ""
            self._notice_detail = ""
        self._model_key = model_key
        previous_row = self.table.currentRow()
        previous_provider = (
            self._rows[previous_row].provider
            if 0 <= previous_row < len(self._rows)
            else None
        )
        self._rows = list(rows)
        self._selected_provider = selected_provider

        self.table.setRowCount(0)
        self.table.setRowCount(len(self._rows))
        chosen_font = QFont(self.font())
        chosen_font.setBold(True)

        chosen_row = -1
        for index, row in enumerate(self._rows):
            chosen = row.provider == selected_provider
            if chosen:
                chosen_row = index
            cells = (
                ("✓ " if chosen else "") + row.provider,
                _fmt_speed(row.speed_tps),
                row.quant or "—",
                _fmt_money(row.warmup),
                _fmt_money(row.cost_normal),
                _fmt_money(row.fill_cost),
            )
            for column, text in enumerate(cells):
                item = QTableWidgetItem(text)
                if column in (1, 3, 4, 5):
                    item.setTextAlignment(
                        Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
                    )
                elif column == 2:
                    item.setTextAlignment(
                        Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter
                    )
                if chosen:
                    item.setFont(chosen_font)
                self.table.setItem(index, column, item)

        target = -1
        if previous_provider is not None:
            target = next(
                (
                    index
                    for index, row in enumerate(self._rows)
                    if row.provider == previous_provider
                ),
                -1,
            )
        if target < 0:
            target = chosen_row
        if target >= 0:
            self.table.selectRow(target)
        else:
            self.table.clearSelection()
        self._selected_cost = selected_cost
        self._update_selected_label(selected_cost)
        self._sync_choose_button()
        self._fit_table_height()
        self.context_spin.setEnabled(True)
        self.apply_button.setEnabled(True)
        self.graph_button.setEnabled(True)

    def set_limits(self, context: int) -> None:
        self._syncing = True
        self.context_spin.setValue(max(self.context_spin.minimum(), int(context)))
        self._syncing = False

    def context(self) -> int:
        return self.context_spin.value()

    def set_notice(self, text: str, detail: str = "") -> None:
        """Короткое сообщение в той же строке, что и выбранный провайдер.

        Строка состояния в компактном окне скрыта, поэтому результат записи
        в OpenCode показываем здесь — без лишней строки под таблицей.
        Полный путь к файлу уходит в подсказку.
        """
        self._notice = text
        self._notice_detail = detail
        self._update_selected_label(self._selected_cost)

    def clear_model(self) -> None:
        self._model_key = ""
        self._rows = []
        self._selected_provider = None
        self._selected_cost = None
        self._notice = ""
        self._notice_detail = ""
        self.table.setRowCount(0)
        self.selected_label.setText("Нет данных по модели")
        self.choose_button.setEnabled(False)
        self.context_spin.setEnabled(False)
        self.apply_button.setEnabled(False)
        self.graph_button.setEnabled(False)
        self._fit_table_height()

    # -------------------------------------------------------------- служебное

    def _fit_table_height(self) -> None:
        """Таблица по высоте ровно на 5 строк — без пустого белого поля."""
        rows = max(1, self.table.rowCount())
        header = self.table.horizontalHeader().sizeHint().height()
        row_height = self.table.verticalHeader().defaultSectionSize()
        self.table.setFixedHeight(
            header + rows * row_height + 2 * self.table.frameWidth() + 2
        )

    def _update_selected_label(self, selected_cost: float | None) -> None:
        tooltip = ""
        if not self._selected_provider:
            text = "Провайдер не выбран — двойной клик по строке"
            if self._notice:
                text += f" · {self._notice}"
        else:
            in_top = any(row.provider == self._selected_provider for row in self._rows)
            parts = [f"Выбран: {self._selected_provider}"]
            if selected_cost is not None:
                parts.append(f"1M: {_fmt_money(selected_cost)} ₽")
            if not in_top:
                parts.append("не в топ-5")
            if self._notice:
                parts.append(self._notice)
            text = " · ".join(parts)
        if self._notice_detail:
            tooltip = f"{text}\n{self._notice_detail}"
        else:
            tooltip = text
        self.selected_label.setText(text)
        self.selected_label.setToolTip(tooltip)

    def _sync_choose_button(self) -> None:
        self.choose_button.setEnabled(
            bool(self._model_key) and self.table.currentRow() >= 0
        )

    def _table_menu(self, pos) -> None:
        if not self._model_key:
            return
        menu = QMenu(self)
        graph_action = menu.addAction("Посмотреть график")
        sim_action = menu.addAction("Симуляция работы")
        chosen = menu.exec(self.table.viewport().mapToGlobal(pos))
        if chosen == graph_action:
            self.graph_requested.emit(0)
        elif chosen == sim_action:
            self.graph_requested.emit(1)

    def _choose(self) -> None:
        row = self.table.currentRow()
        if not self._model_key or row < 0 or row >= len(self._rows):
            return
        self.provider_chosen.emit(self._model_key, self._rows[row].provider)

    def _on_limits_changed(self, _value: int) -> None:
        if self._syncing or not self._model_key:
            return
        self.limits_changed.emit(self._model_key, self.context())

    def _apply(self) -> None:
        if not self._model_key:
            return
        self.apply_requested.emit(self._model_key, self.context())
