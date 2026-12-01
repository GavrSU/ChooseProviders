from __future__ import annotations

import ctypes
import html
import sys
from ctypes import wintypes
from datetime import datetime

from PyQt6.QtCore import QEvent, QSize, Qt, QThreadPool, QTimer, pyqtSignal
from PyQt6.QtGui import QAction, QFont, QGuiApplication, QKeySequence
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSizePolicy,
    QSplitter,
    QStackedWidget,
    QStyle,
    QTableView,
    QTabWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from .. import opencode
from ..config import AppConfig, ModelLimits, database_file
from ..estimate import (
    DEFAULT_CONTEXT,
    SCENARIO_BY_KEY,
    SCENARIOS,
    TYPICAL_OUTPUT,
    Workload,
    best,
    parse_size,
    rank,
    warmup_cost,
    workload_from_limits,
)
from ..fetch import Fetcher
from ..models import FetchResult, Snapshot, fmt_age, fmt_until
from ..parsers import ParserError, parser_for_url
from ..store import Store
from ..sync import SyncService
from ..sync.schedule import parse_iso
from . import theme
from .chart import PriceChart
from .cost_panel import CostPanel
from .graph_dialog import GraphWindow
from .minimal import MinimalRow, MinimalView
from .opencode_dialog import OpencodeDialog
from .opencode_view import OpenCodeView
from .peers import PeersView
from .settings_dialog import SettingsDialog
from .summary_dialog import SummaryWindow
from .table import COL_COST, COL_FILL, COLUMNS, LimitsProxyModel, ProviderTableModel, Row
from .title_bar import TitleBar
from .workers import Worker


def muted_style() -> str:
    return f"color: {theme.muted_css()};"


class Card(QFrame):
    def __init__(self, title: str, parent=None):
        super().__init__(parent)
        self.setFrameShape(QFrame.Shape.StyledPanel)
        self.setMinimumHeight(96)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 10, 12, 14)
        layout.setSpacing(2)
        self.caption = QLabel(title)
        self.value = QLabel("—")
        value_font = QFont()
        value_font.setPointSizeF(value_font.pointSizeF() + 3)
        value_font.setBold(True)
        self.value.setFont(value_font)
        self.sub = QLabel("")
        layout.addWidget(self.caption)
        layout.addWidget(self.value)
        layout.addWidget(self.sub)
        self.apply_theme()

    def apply_theme(self) -> None:
        style = muted_style()
        self.caption.setStyleSheet(style)
        self.sub.setStyleSheet(style)

    def set(self, value: str, sub: str = "") -> None:
        self.value.setText(value)
        self.sub.setText(sub)


class LimitCard(QFrame):
    """Карточка с ручным лимитом цены; 0 означает «без лимита»."""

    changed = pyqtSignal(float)

    def __init__(self, title: str, parent=None):
        super().__init__(parent)
        self.setFrameShape(QFrame.Shape.StyledPanel)
        self.setMinimumHeight(96)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 10, 12, 12)
        layout.setSpacing(4)

        self.caption = QLabel(title)

        self.spin = QDoubleSpinBox()
        self.spin.setRange(0, 100000)
        self.spin.setDecimals(2)
        self.spin.setSingleStep(0.5)
        self.spin.setSpecialValueText("без лимита")
        self.spin.setSuffix(" ₽")
        self.spin.setKeyboardTracking(False)
        self.spin.setMinimumWidth(110)
        self.spin.setToolTip(
            "Порог в ₽ за 1M токенов.\n"
            "0 — без лимита.\n"
            "Хранится отдельно для каждой модели и не синхронизируется с другими компьютерами."
        )
        spin_font = QFont()
        spin_font.setPointSizeF(spin_font.pointSizeF() + 1)
        spin_font.setBold(True)
        self.spin.setFont(spin_font)

        self.sub = QLabel("")

        layout.addWidget(self.caption)
        layout.addWidget(self.spin)
        layout.addWidget(self.sub)

        self.spin.valueChanged.connect(self.changed.emit)
        self.apply_theme()

    def apply_theme(self) -> None:
        style = muted_style()
        self.caption.setStyleSheet(style)
        self.sub.setStyleSheet(style)

    def value(self) -> float | None:
        value = self.spin.value()
        return value if value > 0 else None

    def set_value(self, value: float | None) -> None:
        self.spin.blockSignals(True)
        self.spin.setValue(value or 0.0)
        self.spin.blockSignals(False)

    def set_sub(self, text: str) -> None:
        self.sub.setText(text)


class ViewStack(QStackedWidget):
    """Стек страниц, который не требует высоты скрытой страницы.

    Обычный QStackedWidget считает минимум по всем страницам, поэтому
    компактное окно не смогло бы стать меньше расширенного.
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


class MainWindow(QMainWindow):
    log_message = pyqtSignal(str)
    activity = pyqtSignal(str)

    def __init__(self, store: Store, config: AppConfig, home=None):
        super().__init__()
        self.store = store
        self.config = config
        self.home = home
        self.sync = SyncService(
            store, config, log=self.log_message.emit, on_activity=self.activity.emit
        )
        self.pool = QThreadPool.globalInstance()
        self._workers: list[Worker] = []
        self._busy = 0
        self._peer_worker: Worker | None = None
        self._current_url: str | None = None
        self._current_key: str | None = None
        self._current_title_text: str = ""
        self._current_snapshot: Snapshot | None = None
        self._minimal_key: str | None = None
        self._minimal_pin: str | None = None
        self._minimal_prices_size: QSize | None = None
        self._advanced_size: QSize | None = None
        self._advanced_maximized = False
        self._config_entries_stamp: tuple | None = None
        self._config_entries_cache: list[tuple[str, str, str, str]] = []
        self._graph_windows: list[GraphWindow] = []
        self._summary_window: SummaryWindow | None = None

        self.setWindowTitle("ChooseProviders — цены провайдеров")
        self._titlebar: TitleBar | None = None
        self._max_button: QToolButton | None = None
        # системный заголовок с названием и иконкой не нужен: шапку рисуем сами
        self.setWindowFlag(Qt.WindowType.FramelessWindowHint, True)
        self.resize(1320, 860)

        self.log_message.connect(self._append_log)
        self.activity.connect(self._on_activity)
        self._activity_note = ""
        self._activity_timer = QTimer(self)
        self._activity_timer.setSingleShot(True)
        self._activity_timer.setInterval(700)
        self._activity_timer.timeout.connect(self._apply_activity)
        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.setInterval(500)
        self._save_timer.timeout.connect(self._save_config)
        self._oc_limits: dict[str, tuple[int | None, int | None]] | None = None
        self._oc_limits_stamp: float | None = None
        self._build_ui()
        self._apply_theme()
        app = QGuiApplication.instance()
        if app is not None:
            app.paletteChanged.connect(self._on_palette_changed)
        self._update_status()
        self._refresh_models()
        self._restore_view()

        if config.server_enabled:
            self.sync.start_server()
        self.sync.start_background()

        self._timer = QTimer(self)
        self._timer.timeout.connect(self._auto_sync)
        self._timer.start(10 * 60 * 1000)

        # Возраст данных пересчитываем сами: иначе «0 с назад» висит до перезапуска.
        self._age_timer = QTimer(self)
        self._age_timer.timeout.connect(self._tick_ages)
        self._age_timer.start(15 * 1000)

        # Пинг пиров чаще синхронизации: зелёная точка должна гаснуть вовремя.
        self._peer_timer = QTimer(self)
        self._peer_timer.timeout.connect(self._check_peers)
        self._peer_timer.start(max(10, self.config.peer_check_seconds) * 1000)

        self._peer_refresh_timer = QTimer(self)
        self._peer_refresh_timer.timeout.connect(self._refresh_peers)
        self._peer_refresh_timer.start(15 * 1000)

        self._refresh_peers()
        QTimer.singleShot(1200, self._check_peers)

        QTimer.singleShot(400, self._startup_sync)

    # ------------------------------------------------------------------ ui

    def _build_ui(self) -> None:
        toolbar = TitleBar("Основное", self)
        toolbar.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
        toolbar.setIconSize(QSize(14, 14))
        self._titlebar = toolbar
        self.addToolBar(toolbar)
        self._style_titlebar()

        self.act_refresh = QAction("Обновить цены", self)
        self.act_refresh.setShortcut(QKeySequence("F5"))
        self.act_refresh.setToolTip(
            "Проверить routerai сейчас, обновить цены и сразу разослать всем "
            "устройствам. Обычно сайт проверяет один из компьютеров сам — "
            "каждые 10–20 минут."
        )
        self.act_refresh.triggered.connect(self._update_prices)
        toolbar.addAction(self.act_refresh)

        self.act_sync = QAction("Синхронизировать", self)
        self.act_sync.setShortcut(QKeySequence("Ctrl+R"))
        self.act_sync.setToolTip(
            "Забрать свежие данные у всех устройств и отдать своё. Если цены "
            "устарели, страница тоже будет проверена. Ничего не удаляет."
        )
        self.act_sync.triggered.connect(self._sync)
        toolbar.addAction(self.act_sync)

        self.act_add = QAction("Добавить модель", self)
        self.act_add.setShortcut(QKeySequence("Ctrl+N"))
        self.act_add.setToolTip("Добавить модель в конфиг OpenCode")
        self.act_add.triggered.connect(self._add_model)
        toolbar.addAction(self.act_add)

        self.act_opencode = QAction("OpenCode", self)
        self.act_opencode.setShortcut(QKeySequence("Ctrl+O"))
        self.act_opencode.setToolTip("Провайдеры в конфиге OpenCode (opencode.jsonc)")
        self.act_opencode.triggered.connect(self._open_opencode)
        toolbar.addAction(self.act_opencode)

        self.act_minimal = QAction("Минималистичный", self)
        self.act_minimal.setToolTip("Компактный экран: топ-5 провайдеров и конфиг модели")
        self.act_minimal.triggered.connect(self._show_minimal)
        toolbar.addAction(self.act_minimal)

        self.act_summary = QAction("Сводка", self)
        self.act_summary.setShortcut(QKeySequence("Ctrl+M"))
        self.act_summary.setToolTip(
            "Локальная таблица всех моделей: лучший провайдер по цене 1M при "
            "лимитах 200K/500K/1M, Intelligence Index и ввод.\n"
            "В mesh и на телефон ничего не отправляется."
        )
        self.act_summary.triggered.connect(self._open_summary)
        toolbar.addAction(self.act_summary)

        spacer = QWidget()
        spacer.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        toolbar.addWidget(spacer)

        self.status_label = QLabel()
        self.status_label.setContentsMargins(0, 0, 14, 0)
        self._status_action = toolbar.addWidget(self.status_label)

        self.act_settings = QAction("Настройки", self)
        self.act_settings.triggered.connect(self._open_settings)
        toolbar.addAction(self.act_settings)

        edge = QWidget()
        edge.setFixedWidth(6)
        toolbar.addWidget(edge)
        self._add_window_controls(toolbar)

        splitter = QSplitter(Qt.Orientation.Horizontal)

        left = QWidget()
        left_layout = QVBoxLayout(left)
        left_layout.setContentsMargins(8, 8, 4, 8)
        self.models_caption = QLabel("Модели")
        left_layout.addWidget(self.models_caption)
        self.model_list = QListWidget()
        self.model_list.setMinimumWidth(280)
        self.model_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.model_list.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.model_list.currentItemChanged.connect(self._on_model_changed)
        self.model_list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.model_list.customContextMenuRequested.connect(self._model_context_menu)
        left_layout.addWidget(self.model_list, 1)
        buttons = QHBoxLayout()
        add_button = QPushButton("+")
        add_button.setFixedWidth(36)
        add_button.setToolTip("Добавить модель в конфиг OpenCode")
        add_button.clicked.connect(self._add_model)
        remove_button = QPushButton("−")
        remove_button.setFixedWidth(36)
        remove_button.setToolTip(
            "Удалить модель из конфига OpenCode (сначала во временный конфиг)"
        )
        remove_button.clicked.connect(self._remove_model)
        self.choose_model_button = QPushButton("Выбрать модель")
        self.choose_model_button.setToolTip(
            "Запомнить модель как выбранную: она откроется при запуске,\n"
            "а в списке будет отмечена галочкой."
        )
        self.choose_model_button.clicked.connect(self._choose_model)
        buttons.addWidget(add_button)
        buttons.addWidget(remove_button)
        buttons.addWidget(self.choose_model_button)
        buttons.addStretch(1)
        left_layout.addLayout(buttons)

        right = QWidget()
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(4, 8, 8, 8)

        self.header = QLabel("Выберите модель слева или добавьте URL страницы.")
        self.header.setWordWrap(True)
        self.header.setTextFormat(Qt.TextFormat.RichText)
        right_layout.addWidget(self.header)

        self.sync_line = QLabel()
        self.sync_line.setWordWrap(True)
        self.sync_line.setStyleSheet(muted_style())
        right_layout.addWidget(self.sync_line)

        cards = QHBoxLayout()
        self.card_limit_in = LimitCard("Лимит входа")
        self.card_limit_out = LimitCard("Лимит выхода")
        self.card_limit_cache = LimitCard("Лимит кэша")
        self.card_fit = Card("Подходят")
        self.card_updated = Card("Цены проверены")
        self._cards = (
            self.card_limit_in,
            self.card_limit_out,
            self.card_limit_cache,
            self.card_fit,
            self.card_updated,
        )
        for card in self._cards:
            cards.addWidget(card, 1)
        for card in (self.card_limit_in, self.card_limit_out, self.card_limit_cache):
            card.changed.connect(self._on_limit_changed)
        right_layout.addLayout(cards)

        self.table_model = ProviderTableModel()
        self.proxy = LimitsProxyModel(self)
        self.proxy.setSourceModel(self.table_model)
        self.table = QTableView()
        self.table.setModel(self.proxy)
        self.table.setSortingEnabled(True)
        self.table.sortByColumn(COL_FILL, Qt.SortOrder.AscendingOrder)
        self.table.verticalHeader().setVisible(False)
        self.table.setAlternatingRowColors(True)
        self.table.setWordWrap(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        table_header = self.table.horizontalHeader()
        table_header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for column in range(1, len(COLUMNS)):
            table_header.setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
        right_layout.addWidget(self.table, 1)

        self.tabs = QTabWidget()
        self.tabs.setMinimumHeight(300)

        self.cost_panel = CostPanel()
        self.cost_panel.changed.connect(self._on_cost_changed)
        self.cost_panel.scenario_changed.connect(self._on_scenario_changed)
        self.cost_panel.pull_requested.connect(self._pull_workload)
        self.tabs.addTab(self.cost_panel, "Стоимость")

        history = QWidget()
        history_layout = QVBoxLayout(history)
        history_layout.setContentsMargins(6, 6, 6, 6)
        top_row = QHBoxLayout()
        self.provider_label = QLabel("Провайдер:")
        top_row.addWidget(self.provider_label)
        self.provider_combo = QComboBox()
        self.provider_combo.setMinimumWidth(220)
        self.provider_combo.currentIndexChanged.connect(self._update_chart)
        top_row.addWidget(self.provider_combo)
        self.choose_provider_button = QPushButton("Выбрать провайдера")
        self.choose_provider_button.setToolTip(
            "Записать body.provider.only текущей модели в конфиг OpenCode.\n"
            "Смена провайдера в списке только показывает его историю цен."
        )
        self.choose_provider_button.clicked.connect(self._choose_provider_current)
        top_row.addWidget(self.choose_provider_button)
        top_row.addStretch(1)
        history_layout.addLayout(top_row)
        self.chart = PriceChart()
        history_layout.addWidget(self.chart, 1)
        self.tabs.addTab(history, "История цен")

        self.peers_view = PeersView()
        self.peers_view.refresh_requested.connect(self._check_peers)
        self.tabs.addTab(self.peers_view, "Устройства")

        self.log_view = QPlainTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setMaximumBlockCount(3000)
        self.tabs.addTab(self.log_view, "Журнал")

        right_layout.addWidget(self.tabs)

        splitter.addWidget(left)
        splitter.addWidget(right)
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([300, 1000])

        self.advanced = splitter
        self.minimal = MinimalView()
        self.opencode_view = OpenCodeView(
            self.config, self.store, log=self._append_log, home=self.home
        )
        self.minimal.add_config_tab(self.opencode_view)
        self.minimal.model_requested.connect(self._on_minimal_model)
        self.minimal.provider_chosen.connect(self._on_minimal_provider)
        self.minimal.limits_changed.connect(self._on_minimal_limits)
        self.minimal.apply_requested.connect(self._on_minimal_apply)
        self.minimal.advanced_requested.connect(self._show_advanced)
        self.minimal.tab_changed.connect(self._on_minimal_tab)
        self.minimal.graph_requested.connect(self._on_minimal_graph)
        self.opencode_view.model_requested.connect(self._on_minimal_model)
        self.opencode_view.add_requested.connect(self._add_model_from_config)
        self.opencode_view.site_requested.connect(self._fetch_site_for_config)
        self.opencode_view.saved.connect(self._on_opencode_saved)
        self.opencode_view.config_changed.connect(self._on_opencode_external_change)
        self.opencode_view.advanced_requested.connect(self._show_advanced)

        self.views = ViewStack()
        self.views.addWidget(self.minimal)
        self.views.addWidget(self.advanced)
        self.views.setCurrentWidget(self.advanced)
        self.setCentralWidget(self.views)

        self.statusBar().showMessage(f"База: {database_file()}")

    # ------------------------------------------------------------- шапка окна

    def _add_window_controls(self, toolbar: TitleBar) -> None:
        """Свернуть / развернуть / закрыть — вместо системных кнопок."""
        toolbar.addSeparator()
        self._min_button = self._window_button(
            QStyle.StandardPixmap.SP_TitleBarMinButton,
            "Свернуть",
            self.showMinimized,
        )
        self._max_button = self._window_button(
            QStyle.StandardPixmap.SP_TitleBarMaxButton,
            "Развернуть",
            toolbar.toggle_maximize,
        )
        self._close_button = self._window_button(
            QStyle.StandardPixmap.SP_TitleBarCloseButton,
            "Закрыть",
            self.close,
        )
        self._close_button.setStyleSheet(
            "QToolButton:hover { background: #e81123; border-radius: 4px; }"
        )
        for button in (self._min_button, self._max_button, self._close_button):
            toolbar.addWidget(button)

    def _window_button(self, pixmap, tip: str, slot) -> QToolButton:
        button = QToolButton(self)
        button.setAutoRaise(True)
        button.setIcon(self.style().standardIcon(pixmap))
        button.setIconSize(QSize(14, 14))
        button.setToolTip(tip)
        button.setFixedSize(36, 26)
        button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        button.clicked.connect(slot)
        return button

    def _style_titlebar(self) -> None:
        if self._titlebar is None:
            return
        # шапка того же цвета, что и содержимое: приложение выглядит цельным
        self._titlebar.setStyleSheet(
            "QToolBar#titleBar {"
            f" background: {theme.window_css()};"
            " border: none;"
            " padding: 4px 6px;"
            " spacing: 4px;"
            "}"
        )

    def _sync_max_button(self) -> None:
        button = self._max_button
        if button is None:
            return
        maximized = self.isMaximized()
        icon = (
            QStyle.StandardPixmap.SP_TitleBarNormalButton
            if maximized
            else QStyle.StandardPixmap.SP_TitleBarMaxButton
        )
        button.setIcon(self.style().standardIcon(icon))
        button.setToolTip("Восстановить" if maximized else "Развернуть")

    def changeEvent(self, event: QEvent) -> None:  # noqa: N802
        if event.type() == QEvent.Type.WindowStateChange:
            self._sync_max_button()
        super().changeEvent(event)

    def nativeEvent(self, eventType, message):  # noqa: N802
        """Края безрамочного окна снова тянутся мышью.

        Qt-обёртка `super().nativeEvent()` в этой сборке падает, поэтому
        необработанные сообщения отдаём как «не моё» — Qt обработает их сам.
        """
        if sys.platform == "win32" and eventType == b"windows_generic_MSG":
            try:
                msg = wintypes.MSG.from_address(int(message))
                if (
                    msg.message == 0x0084  # WM_NCHITTEST
                    and not self.isMaximized()
                    and not self.isFullScreen()
                ):
                    code = self._hit_test(msg.lParam)
                    if code is not None:
                        return True, code
            except Exception:  # noqa: BLE001 — окно не должно падать из-за рамки
                pass
        return False, 0

    def _hit_test(self, lparam: int) -> int | None:
        x = ctypes.c_short(lparam & 0xFFFF).value
        y = ctypes.c_short((lparam >> 16) & 0xFFFF).value
        ratio = self.devicePixelRatioF()
        geometry = self.geometry()
        left = geometry.left() * ratio
        top = geometry.top() * ratio
        right = (geometry.left() + geometry.width()) * ratio
        bottom = (geometry.top() + geometry.height()) * ratio
        border = max(4.0, 6.0 * ratio)
        on_left = x < left + border
        on_right = x >= right - border
        on_top = y < top + border
        on_bottom = y >= bottom - border
        if on_top and on_left:
            return 13  # HTTOPLEFT
        if on_top and on_right:
            return 14  # HTTOPRIGHT
        if on_bottom and on_left:
            return 16  # HTBOTTOMLEFT
        if on_bottom and on_right:
            return 17  # HTBOTTOMRIGHT
        if on_left:
            return 10  # HTLEFT
        if on_right:
            return 11  # HTRIGHT
        if on_top:
            return 12  # HTTOP
        if on_bottom:
            return 15  # HTBOTTOM
        return None

    def _apply_theme(self) -> None:
        """Перекрасить всё, что рисуется вручную, под текущую палитру."""
        theme.invalidate()
        self._style_titlebar()
        for card in self._cards:
            card.apply_theme()
        for label in (
            self.status_label,
            self.models_caption,
            self.provider_label,
            self.sync_line,
        ):
            label.setStyleSheet(muted_style())
        self.cost_panel.apply_theme()
        self.minimal.apply_theme()
        self.peers_view.apply_theme()
        self.table.viewport().update()
        self.chart.update()

    def _on_palette_changed(self, *_args) -> None:
        self._apply_theme()
        self._refresh_models()
        self._load_model()

    # --------------------------------------------------------------- helpers

    def _update_status(self) -> None:
        server = "вкл" if self.sync.server.running else "выкл"
        synced = self.sync.last_sync_at()
        sync_text = fmt_age(synced) if synced else "ещё не было"
        self.status_label.setText(
            f"{self.config.peer_name} · сервер {server} · синхр. {sync_text} · "
            f"снимков: {self.store.count_snapshots()}"
        )
        self._update_sync_line()

    def _online_peers(self) -> int:
        service = self._sync_service()
        if service is None:
            return 0
        try:
            peers = service.network_info().get("peers", [])
        except Exception:
            return 0
        return sum(1 for peer in peers if peer.get("online"))

    def _price_state(self) -> dict:
        service = self._sync_service()
        if service is None:
            return {}
        try:
            return service.price_state()
        except Exception:  # noqa: BLE001
            return {}

    def _price_line(self, short: bool = False) -> str:
        """«цены: 12 мин назад · обновил HOME-PC · след. через 8 мин»."""
        state = self._price_state()
        at = parse_iso(state.get("at"))
        by = (state.get("by") or "").strip()
        if at is None:
            return "цены: ещё не проверяли"
        who = "этот ПК" if by == self.config.peer_name else by
        text = f"цены: {fmt_age(at)}"
        if who:
            text += f" · обновил {who}"
        plan_at = parse_iso(state.get("plan_at"))
        plan_by = (state.get("plan_by") or "").strip()
        if plan_at is not None:
            plan_who = "этот ПК" if plan_by == self.config.peer_name else plan_by
            if not short:
                text += f" · след. {fmt_until(plan_at)}"
            if plan_who:
                text += f" ({plan_who})"
        elif not short:
            text += " · план: ждём устройство"
        return text

    def _update_sync_line(self) -> None:
        if not hasattr(self, "sync_line"):
            return
        synced = self.sync.last_sync_at()
        sync_text = fmt_age(synced) if synced else "ещё не было"
        cloud = self.sync.cloud_status().replace(" · ", " ")
        cloud_text = "выкл" if not self.config.cloud_enabled else cloud
        online = self._online_peers()
        parts = [
            f"Синхронизация: {sync_text}",
            f"на связи: {online}",
            f"облако: {cloud_text}",
            self._price_line(),
        ]
        self.sync_line.setText(" · ".join(parts))
        self.sync_line.setToolTip(
            "«Синхронизация» — последний реальный обмен данными с устройствами "
            "(прямое соединение или облако).\n"
            "«Цены» — когда сайт последний раз проверял любой компьютер сети "
            "(рядом — кто именно проверял). Это время одинаково на всех устройствах.\n"
            "«След.» — когда цены проверит следующий узел по плану; время видно всем "
            "заранее. Обычно сайт проверяется каждые 10–20 минут автоматически."
        )
        if hasattr(self, "minimal"):
            short = f"Синхр.: {sync_text} · на связи: {online} · облако: {cloud_text}"
            short += " · " + self._price_line(short=True)
            self.minimal.set_network(short)

    def _set_busy(self, delta: int) -> None:
        self._busy = max(0, self._busy + delta)
        busy = self._busy > 0
        for action in (self.act_refresh, self.act_sync, self.act_add):
            action.setEnabled(not busy)
        if busy:
            self.statusBar().showMessage("Работаю…")

    def _append_log(self, text: str) -> None:
        stamp = datetime.now().strftime("%H:%M:%S")
        self.log_view.appendPlainText(f"[{stamp}] {text}")

    def _run(self, fn, on_done=None) -> None:
        worker = Worker(fn)
        worker.signals.log.connect(self._append_log)
        worker.signals.error.connect(self._on_job_error)
        if on_done is not None:
            worker.signals.result.connect(on_done)
        worker.signals.finished.connect(lambda w=worker: self._forget_worker(w))
        self._workers.append(worker)
        self._set_busy(+1)
        self.pool.start(worker)

    def _forget_worker(self, worker: Worker) -> None:
        try:
            self._workers.remove(worker)
        except ValueError:
            pass
        self._set_busy(-1)
        if self._busy == 0:
            self.statusBar().showMessage(f"База: {database_file()}")
        self._update_status()

    def _on_job_error(self, text: str) -> None:
        self._append_log("ОШИБКА:\n" + text)
        self.statusBar().showMessage("Ошибка — подробности во вкладке «Журнал»")

    def _fetcher(self, log) -> Fetcher:
        return Fetcher(self.store, self.config, log)

    # ---------------------------------------------------------------- models

    def _opencode_path(self):
        """Реальный конфиг OpenCode — единственный источник списка моделей."""
        return opencode.real_config_path(
            self.config.opencode_config_path, home=self.home
        )

    def _config_model_entries(self) -> list[tuple[str, str, str]]:
        """(url, model_key, title) только для моделей routerai из OpenCode."""
        path = self._opencode_path()
        try:
            stamp = (str(path), path.stat().st_mtime_ns)
        except OSError:
            stamp = (str(path), None)
        if self._config_entries_stamp != stamp:
            document = opencode.Document.load(path) if path.exists() else None
            self._config_entries_stamp = stamp
            self._config_entries_cache = (
                opencode.routerai_model_entries(document.providers)
                if document is not None
                else []
            )

        known = {row["url"]: row for row in self.store.models()}
        entries: list[tuple[str, str, str]] = []
        for url, key, model_id, name in self._config_entries_cache:
            row = known.get(url)
            title = name or (row["title"] if row else "") or model_id
            model_key = row["model_key"] if row and row["model_key"] else key
            entries.append((url, model_key, title))
        return entries

    def _model_entries(self) -> list[tuple[str, str, str]]:
        """(url, model_key, title) — только модели из реального конфига OpenCode."""
        return self._config_model_entries()

    def _sync_model_source(self, entries: list[tuple[str, str, str]]) -> None:
        """Привести watchlist и выбранную модель к списку из конфига."""
        path = self._opencode_path()
        if not path.exists():
            return
        urls = [url for url, _key, _title in entries]
        changed = False
        if self.config.watchlist != urls:
            self.config.watchlist = list(urls)
            changed = True
        if self.config.hidden_models:
            # скрытие больше не нужно: список задаёт конфиг
            self.config.hidden_models = []
            changed = True
        if self.config.selected_model not in urls:
            self.config.selected_model = urls[0] if urls else ""
            changed = True
        if changed:
            self._save_timer.start()

    def _refresh_models(self) -> None:
        entries = self._model_entries()
        self._sync_model_source(entries)
        current = self._current_url
        self.model_list.blockSignals(True)
        self.model_list.clear()
        for url, key, title in entries:
            summary, tooltip = self._model_summary(key)
            item = QListWidgetItem(self._model_label(url, title, summary))
            item.setData(Qt.ItemDataRole.UserRole, {"url": url, "key": key, "title": title})
            item.setToolTip(f"{url}\n\n{tooltip}")
            if url == self.config.selected_model:
                font = item.font()
                font.setBold(True)
                item.setFont(font)
            self.model_list.addItem(item)
        self.model_list.blockSignals(False)

        target = current or self.config.selected_model
        if target and self._select_url(target):
            return
        if self.model_list.count():
            self.model_list.setCurrentRow(0)
            return
        # в конфиге больше нет моделей — убираем и старую карточку
        self._current_url = None
        self._current_key = None
        self._current_snapshot = None
        self._clear_view()
        self._refresh_minimal()

    def _model_label(self, url: str, title: str, summary: str) -> str:
        mark = "✓ " if url == self.config.selected_model else ""
        return f"{mark}{title} · {summary}"

    def _select_url(self, url: str) -> bool:
        for index in range(self.model_list.count()):
            item = self.model_list.item(index)
            data = item.data(Qt.ItemDataRole.UserRole) or {}
            if data.get("url") == url:
                self.model_list.setCurrentItem(item)
                return True
        return False

    def _on_model_changed(self, current: QListWidgetItem | None, _previous=None) -> None:
        if current is None:
            return
        data = current.data(Qt.ItemDataRole.UserRole) or {}
        self._current_url = data.get("url")
        self._current_key = data.get("key")
        self._current_title_text = data.get("title") or ""
        self._load_model()

    def _model_context_menu(self, pos) -> None:
        item = self.model_list.itemAt(pos)
        if item is None:
            return
        data = item.data(Qt.ItemDataRole.UserRole) or {}
        url = data.get("url")
        key = data.get("key")
        title = data.get("title") or key or ""
        if not key:
            return
        menu = QMenu(self)
        graph_action = menu.addAction("Посмотреть график")
        sim_action = menu.addAction("Симуляция работы")
        menu.addSeparator()
        select_action = menu.addAction("Выбрать эту модель")
        chosen = menu.exec(self.model_list.mapToGlobal(pos))
        if chosen == graph_action:
            self._show_graph(key, title, 0)
        elif chosen == sim_action:
            self._show_graph(key, title, 1)
        elif chosen == select_action and url:
            self._select_url(url)

    def _show_graph(self, model_key: str, title: str, tab: int = 0) -> None:
        snapshot = self.store.latest(model_key)
        if snapshot is None:
            QMessageBox.information(
                self,
                "График",
                f"По модели «{title}» ещё нет данных. Сначала обновите цены.",
            )
            return
        workload = self.config.get_workload(model_key)
        if workload is None:
            workload, _source = self._workload_from_sources(model_key)
        selected = self._read_pin(snapshot) or self.config.selected_provider(model_key)
        window = GraphWindow(snapshot, workload, selected, tab, self)
        window.finished.connect(lambda _result, w=window: self._forget_graph(w))
        self._graph_windows.append(window)
        window.show()

    def _forget_graph(self, window: GraphWindow) -> None:
        try:
            self._graph_windows.remove(window)
        except ValueError:
            pass

    def _open_summary(self) -> None:
        if self._summary_window is not None:
            self._summary_window.raise_()
            self._summary_window.activateWindow()
            return
        window = SummaryWindow(self)
        window.finished.connect(self._forget_summary)
        self._summary_window = window
        window.show()

    def _forget_summary(self, _result: int) -> None:
        self._summary_window = None

    # ------------------------------------------------------------- rendering

    def _load_model(self) -> None:
        key = self._current_key
        latest = self.store.latest(key) if key else None
        if latest is None:
            self._current_snapshot = None
            self._clear_view()
            self._refresh_minimal()
            return

        self._current_snapshot = latest
        self._load_limits(latest.model_key)
        self._load_workload(latest.model_key)
        self._render_header(latest)
        self._render_cards(latest)
        self._render_table(latest)
        self._render_history(latest)
        self._refresh_costs()
        self._refresh_minimal()

    def _current_limits(self) -> ModelLimits:
        return ModelLimits(
            self.card_limit_in.value(),
            self.card_limit_out.value(),
            self.card_limit_cache.value(),
        )

    def _clear_view(self) -> None:
        muted = theme.muted_css()
        self.header.setText(
            "<h2>Нет данных</h2>"
            f"<span style='color:{muted}'>Выберите модель слева или нажмите "
            "«Обновить цены» (F5), чтобы проверить страницу.</span>"
        )
        self.table_model.set_rows([], ModelLimits())
        self.cost_panel.set_results({})
        self.cost_panel.set_hint("")
        for card in (self.card_limit_in, self.card_limit_out, self.card_limit_cache):
            card.set_value(None)
            card.set_sub("")
            card.setEnabled(False)
        self.card_fit.set("—")
        self.card_updated.set("—")
        self.provider_combo.blockSignals(True)
        self.provider_combo.clear()
        self.provider_combo.blockSignals(False)
        self.chart.clear()

    # ------------------------------------------------------------------ лимиты

    def _load_limits(self, model_key: str) -> None:
        limits = self.config.get_limits(model_key)
        self.card_limit_in.set_value(limits.input)
        self.card_limit_out.set_value(limits.output)
        self.card_limit_cache.set_value(limits.cache)
        for card in (self.card_limit_in, self.card_limit_out, self.card_limit_cache):
            card.setEnabled(True)

    def _on_limit_changed(self, _value: float) -> None:
        self._apply_limits()
        self._save_timer.start()

    def _apply_limits(self) -> None:
        key = self._current_key
        if not key:
            return
        limits = self._current_limits()
        self.config.set_limits(key, limits)
        self._update_model_label()
        self.table_model.set_limits(limits)
        self.proxy.invalidate()
        latest = self.store.latest(key)
        if latest is not None:
            self._render_cards(latest)
            self._refresh_costs()

    def _update_model_label(self, model_key: str | None = None) -> None:
        key = model_key or self._current_key
        item = self.model_list.currentItem()
        if item is None or not key:
            return
        title = self._current_title_text or key
        summary, tooltip = self._model_summary(key)
        item.setText(self._model_label(self._current_url or "", title, summary))
        item.setToolTip(tooltip)

    def _save_config(self) -> None:
        self.config.save()
        self._append_log("Настройки сохранены")

    def _render_header(self, snapshot: Snapshot) -> None:
        meta = snapshot.meta
        muted = theme.muted_css()
        bits = []
        if meta.developer:
            bits.append(html.escape(meta.developer))
        if meta.model_id:
            bits.append(f"<code>{html.escape(meta.model_id)}</code>")
        specs = []
        if meta.context_window:
            specs.append(f"контекст {html.escape(meta.context_window)}")
        if meta.output_limit:
            specs.append(f"выход {html.escape(meta.output_limit)}")
        if meta.speed_tps:
            specs.append(f"{meta.speed_tps:g} ток/с")
        if meta.ttft_s:
            specs.append(f"TTFT {meta.ttft_s:g} с")
        if meta.released:
            specs.append(f"релиз {html.escape(meta.released)}")
        features = ""
        if meta.features:
            features = f"<br><span style='color:{muted}'>" + " · ".join(
                html.escape(feature) for feature in meta.features
            ) + "</span>"
        self.header.setText(
            f"<h2 style='margin:0'>{html.escape(meta.title)}</h2>"
            f"<span style='color:{muted}'>{' · '.join(bits)}</span><br>"
            f"<span style='color:{muted}'>{' · '.join(specs)}</span>{features}"
        )

    def _render_cards(self, snapshot: Snapshot) -> None:
        quotes = snapshot.quotes
        total = len(quotes)
        limits = self._current_limits()

        def count(predicate) -> int:
            return sum(1 for quote in quotes if predicate(quote))

        def subtitle(predicate, limit: float | None) -> str:
            if limit is None:
                return f"не задан · провайдеров {total}"
            return f"проходят {count(predicate)} из {total}"

        self.card_limit_in.set_sub(subtitle(lambda q: q.input_rub <= (limits.input or 0), limits.input))
        self.card_limit_out.set_sub(
            subtitle(lambda q: q.output_rub <= (limits.output or 0), limits.output)
        )

        if limits.cache is None:
            self.card_limit_cache.set_sub(f"не задан · провайдеров {total}")
        else:
            limit = limits.cache
            with_cache = count(lambda q: q.cache_read_rub is not None)
            passed = count(lambda q: q.cache_read_rub is not None and q.cache_read_rub <= limit)
            self.card_limit_cache.set_sub(
                f"проходят {passed} из {total} · без кэша {total - with_cache}"
            )

        allowed = count(lambda q: limits.fits(q.input_rub, q.output_rub, q.cache_read_rub))
        self.card_fit.set(
            f"{allowed} из {total}",
            "по всем лимитам" if limits.is_set() else "лимиты не заданы",
        )
        self._render_updated(snapshot)
        self._update_sync_line()

    def _render_updated(self, snapshot: Snapshot) -> None:
        """Карточка «Цены проверены»: одно время для всей сети и автор проверки."""
        snapshots = self.store.count_snapshots(snapshot.model_key)
        state = self._price_state()
        at = parse_iso(state.get("at"))
        by = (state.get("by") or "").strip()
        who = "этот компьютер" if by == self.config.peer_name else by
        if at is None:
            major = "не проверяли"
            sub = "кто обновит — решит сеть"
        else:
            major = fmt_age(at)
            sub = f"обновил {who}" if who else "автор проверки неизвестен"
        plan_at = parse_iso(state.get("plan_at"))
        plan_by = (state.get("plan_by") or "").strip()
        if plan_at is not None:
            plan_who = "этот компьютер" if plan_by == self.config.peer_name else plan_by
            sub += f" · след. {fmt_until(plan_at)}"
            if plan_who:
                sub += f" ({plan_who})"
        elif at is not None:
            sub += " · план: ждём компьютер"
        self.card_updated.set(major, sub)
        age = fmt_age(snapshot.fetched_at)
        duration = age[: -len(" назад")] if age.endswith(" назад") else age
        self.card_updated.setToolTip(
            "Крупная цифра — когда сайт последний раз проверял любой компьютер "
            "сети; рядом указано, кто именно это сделал. Время одинаково на всех "
            "устройствах, поэтому после синхронизации с телефоном оно совпадает.\n"
            "«След.» — когда цены обновит следующий узел по общему плану.\n"
            f"Текущие значения цен держатся {duration}; замеров: {snapshots}."
        )

    def _tick_ages(self) -> None:
        """Раз в 15 секунд пересчитывать возраст данных и синхронизации."""
        snapshot = self._current_snapshot
        if snapshot is not None:
            self._render_updated(snapshot)
        if self._sync_service() is not None:
            self._update_status()

    def _sync_service(self):
        try:
            return self.sync
        except (AttributeError, RuntimeError):
            return None

    def _render_table(self, snapshot: Snapshot) -> None:
        endpoints = [q.endpoint_id for q in snapshot.quotes if q.endpoint_id]
        speeds = self.store.provider_speeds(snapshot.model_key, endpoints)
        rows = [
            Row(
                quote=quote,
                speed_tps=speeds.get(quote.endpoint_id or ""),
            )
            for quote in sorted(snapshot.quotes, key=lambda q: q.input_rub)
        ]
        self.table_model.set_rows(rows, self._current_limits())

    # ------------------------------------------------------ минимальный экран

    def _restore_view(self) -> None:
        if self.config.minimal_ui:
            self._show_minimal()
        else:
            self.views.setCurrentWidget(self.advanced)
            self._update_view_actions()

    def _update_view_actions(self) -> None:
        minimal = self.views.currentWidget() is self.minimal
        for action in (self.act_sync, self.act_add, self.act_opencode, self.act_minimal):
            action.setVisible(not minimal)
        # в компактном окне строка состояния и статус peer только отнимают место
        self.statusBar().setVisible(not minimal)
        self._status_action.setVisible(not minimal)
        self._sync_max_button()

    def _show_minimal(self) -> None:
        if not hasattr(self, "views"):
            return
        was_advanced = self.views.currentWidget() is self.advanced
        if was_advanced:
            self._advanced_size = self.size()
            self._advanced_maximized = self.isMaximized()
        chosen = self.config.selected_model
        if chosen and chosen != self._current_url:
            self._minimal_key = None
            if not self._select_url(chosen) and self._current_url:
                # выбранную модель убрали из списка — работаем с текущей
                self.config.select_model(self._current_url)
                self.config.save()
        elif not chosen and self._current_url:
            # в минимальном экране модель всегда «выбрана» — иначе неясно, с чем работаем
            self.config.select_model(self._current_url)
            self.config.save()
        self.views.setCurrentWidget(self.minimal)
        self._update_view_actions()
        if self.isMaximized() or self.isFullScreen():
            self.showNormal()
        if self.minimal.current_tab() == 1:
            self.resize(1040, 680)
        else:
            # высота ровно по содержимому + запас до 20 %, чтобы нижняя
            # строка с контекстом не прилипала к таблице
            self.adjustSize()
            compact_width = max(520, self.minimumSizeHint().width())
            base = max(self.height(), self.minimumSizeHint().height())
            extra = max(24, min(96, round(base * 0.20)))
            self.resize(compact_width, base + extra)
            # после показа окно «полируется» и получает окончательный минимум —
            # досчитываем запас ещё раз, уже по настоящей высоте
            QTimer.singleShot(50, self._fit_compact_height)
        self.config.minimal_ui = True
        self._save_timer.start()
        self._refresh_minimal()
        if self.minimal.current_tab() == 1:
            self.opencode_view.activate()

    def _fit_compact_height(self) -> None:
        """Добавить к компактному окну запас по высоте (до 20 %)."""
        if not hasattr(self, "views") or self.views.currentWidget() is not self.minimal:
            return
        if self.minimal.current_tab() != 0 or self.isMaximized() or self.isFullScreen():
            return
        width = max(520, self.minimumSizeHint().width())
        base = self.minimumSizeHint().height()
        extra = max(24, min(96, round(base * 0.20)))
        if self.height() < base + extra:
            self.resize(width, base + extra)

    def _show_advanced(self) -> None:
        if not hasattr(self, "views"):
            return
        self.views.setCurrentWidget(self.advanced)
        self._update_view_actions()
        if self.isMaximized() or self._advanced_maximized:
            self.showMaximized()
        else:
            self.resize(self._advanced_size or QSize(1320, 860))
        self.config.minimal_ui = False
        self._save_timer.start()

    def _on_minimal_tab(self, index: int) -> None:
        """Во вкладке OpenCode нужно место: форма слева и JSON справа."""
        if not hasattr(self, "views") or self.views.currentWidget() is not self.minimal:
            return
        if index == 1:
            if self._minimal_prices_size is None:
                self._minimal_prices_size = self.size()
            screen = self.screen().availableGeometry() if self.screen() else None
            width = 1040 if screen is None else min(1100, screen.width() - 40)
            height = 680 if screen is None else min(760, screen.height() - 80)
            self.resize(max(900, width), max(560, height))
            self.opencode_view.activate()
            return
        if self._minimal_prices_size is not None:
            self.resize(self._minimal_prices_size)
        else:
            self.adjustSize()
            self.resize(max(520, self.minimumSizeHint().width()), self.height())
        QTimer.singleShot(0, self._fit_compact_height)

    def _on_opencode_saved(self, model_key: str) -> None:
        self._oc_limits = None
        self._oc_limits_stamp = None
        self._minimal_key = None
        self._config_entries_stamp = None
        self._refresh_models()
        if model_key == self._current_key:
            self._load_model()
        else:
            self._refresh_minimal()
        self._update_status()

    def _on_opencode_external_change(self) -> None:
        """Конфиг изменили вручную — перестроить цены по новому списку."""
        self._oc_limits = None
        self._oc_limits_stamp = None
        self._minimal_key = None
        self._config_entries_stamp = None
        self._refresh_models()
        self._refresh_minimal()
        self._update_status()

    def _add_model_from_config(self, url: str) -> None:
        """«+» во вкладке OpenCode: ссылка -> страница -> автозаполнение модели."""
        url = url.strip()
        if not url:
            return
        if not url.startswith("http"):
            url = "https://" + url
        try:
            parser_for_url(url)
        except ParserError as exc:
            self.opencode_view.set_notice(str(exc), error=True)
            return
        self.opencode_view.set_notice("Загружаю страницу и заполняю параметры…")
        self._fetch_for_config(url, create=True)

    def _fetch_for_config(self, url: str, create: bool = False, model_key: str = "") -> None:
        def job(log):
            result = self._fetcher(log).fetch(url, force=True)
            if result.snapshot is not None:
                self.sync.share([result.snapshot], log)
            if result.checked:
                self.sync.mark_price_check()
            return result

        def done(result: object) -> None:
            if not isinstance(result, FetchResult):
                return
            if result.status == "error":
                if model_key:
                    self.opencode_view.clear_site_request(model_key)
                self.opencode_view.set_notice(
                    f"Не удалось загрузить модель: {result.message}", error=True
                )
                self._append_log(f"OpenCode: {result.message}")
                return
            self._refresh_models()
            self._load_model()
            if result.snapshot is not None:
                if create:
                    self.opencode_view.create_from_snapshot(result.snapshot)
                else:
                    self.opencode_view.set_site_snapshot(result.snapshot)
            self._refresh_peers()
            self._update_status()

        self._run(job, done)

    def _fetch_site_for_config(self, url: str, model_key: str) -> None:
        self._fetch_for_config(url, create=False, model_key=model_key)


    def _refresh_minimal(self) -> None:
        snapshot = self._current_snapshot
        entries = self._model_entries()
        self.minimal.set_models(entries, self._current_url, self.config.selected_model)
        if snapshot is None:
            self.minimal.clear_model()
            self.opencode_view.update_snapshot(None)
            return

        page_context = parse_size(snapshot.meta.context_window)
        page_output = parse_size(snapshot.meta.output_limit)
        if self._minimal_key != snapshot.model_key:
            limits = opencode.limits_for(self._opencode_limits(), snapshot.model_key)
            config_context, _config_output = limits or (None, None)
            self.minimal.set_limits(
                config_context or page_context or DEFAULT_CONTEXT
            )
            self._minimal_pin = self._read_pin(snapshot)
            self._minimal_key = snapshot.model_key

        # выход в минимальном экране не меняется: берём его из конфига или страницы
        limits = opencode.limits_for(self._opencode_limits(), snapshot.model_key)
        _config_context, config_output = limits or (None, None)
        output = config_output or page_output or TYPICAL_OUTPUT
        context = self.minimal.context()
        workload, _source = workload_from_limits(context, output, page_context, page_output)
        selected_provider = (
            self._minimal_pin or self.config.selected_provider(snapshot.model_key)
        )
        rows, selected_cost = self._minimal_rows(snapshot, workload, selected_provider)
        self.minimal.set_model(
            snapshot.model_key,
            rows,
            selected_provider,
            selected_cost,
        )
        self.opencode_view.update_snapshot(snapshot)

    def _read_pin(self, snapshot: Snapshot) -> str | None:
        """Провайдер из `body.provider.only` конфига OpenCode (если он есть)."""
        path = opencode.find_config(self.config.opencode_config_path)
        document = opencode.Document.load(path)
        if not document.exists or document.error:
            return None
        found = opencode.find_model_entry(document.providers, snapshot.model_key)
        if found is None:
            return None
        raw_pins = opencode.model_pin(found[1])
        pins = {opencode.slug(pin) for pin in raw_pins}
        if not pins:
            return None
        for quote in snapshot.quotes:
            if quote.provider_tag in raw_pins:
                return quote.provider
            if opencode.slug(quote.provider) in pins:
                return quote.provider
        return None

    def _minimal_rows(
        self, snapshot: Snapshot, workload: Workload, selected: str | None
    ) -> tuple[list[MinimalRow], float | None]:
        # минимальный экран не прячет провайдеров за лимитами: это «топ-5 по цене»
        pool = list(snapshot.quotes)
        ranked = rank(pool, workload, SCENARIO_BY_KEY["normal"])
        ranked.sort(key=lambda item: item.fill_per_million)
        quotes = {quote.provider: quote for quote in snapshot.quotes}
        speeds = self.store.provider_speeds(
            snapshot.model_key,
            [quote.endpoint_id for quote in pool if quote.endpoint_id],
        )
        rows: list[MinimalRow] = []
        for item in ranked[:5]:
            quote = quotes.get(item.provider)
            if quote is None:
                continue
            rows.append(
                MinimalRow(
                    provider=item.provider,
                    speed_tps=speeds.get(quote.endpoint_id or ""),
                    quant=quote.quant,
                    warmup=warmup_cost(quote, workload.context),
                    cost_normal=item.cost_per_million,
                    fill_cost=item.fill_per_million,
                )
            )
        selected_cost = next(
            (item.fill_per_million for item in ranked if item.provider == selected),
            None,
        )
        return rows, selected_cost

    def _on_minimal_graph(self, tab: int) -> None:
        if not self._current_key:
            return
        self._show_graph(self._current_key, self._current_title_text, tab)

    def _on_minimal_model(self, url: str) -> None:
        self.config.select_model(url)
        self.config.save()
        self._minimal_key = None
        self._select_url(url)
        self._refresh_minimal()
        self.opencode_view.set_context(
            self._current_key or "", self._current_snapshot, force=True
        )

    def _choose_provider_current(self) -> None:
        """Кнопка в расширенном виде: тот же выбор, что и в минимальном."""
        key = self._current_key
        provider = self.provider_combo.currentText()
        if key and provider:
            self._on_minimal_provider(key, provider)

    def _on_minimal_provider(self, model_key: str, provider: str) -> None:
        quote = None
        if self._current_snapshot is not None and self._current_snapshot.model_key == model_key:
            quote = next(
                (item for item in self._current_snapshot.quotes if item.provider == provider),
                None,
            )
        tag = quote.provider_tag if quote is not None and quote.provider_tag else None
        # Старые снимки не знают tag: храним display-name, как раньше.
        self.config.select_provider(model_key, tag or provider)
        self.config.save()
        self._minimal_pin = provider
        path = opencode.find_config(self.config.opencode_config_path)
        notice = "в OpenCode не записан"
        detail = ""
        try:
            saved = opencode.apply_pin(path, model_key, provider, tag=tag)
        except (OSError, ValueError) as exc:
            self._append_log(f"OpenCode: не удалось записать провайдера: {exc}")
            self.statusBar().showMessage(
                f"Выбран {provider}; в OpenCode не записан: {exc}", 9000
            )
            detail = str(exc)
        else:
            main_config = opencode.find_config()
            notice = f"записан в {saved.name}"
            detail = f"Записано в: {saved}"
            if saved.resolve() != main_config.resolve():
                # частая причина «в конфиге осталось старое» — чужой путь
                notice += " — не основной конфиг"
                detail += f"\nОсновной конфиг OpenCode: {main_config}"
            self._append_log(
                f"OpenCode: {model_key} привязан к {provider} ({saved})"
            )
            self.statusBar().showMessage(
                f"Провайдер {provider} записан в {saved}", 9000
            )
            self._oc_limits = None
            self._oc_limits_stamp = None
        self._refresh_minimal()
        # в компактном окне строки состояния нет — результат пишем над таблицей
        self.minimal.set_notice(notice, detail)
        if model_key == self._current_key:
            index = self.provider_combo.findText(provider)
            if index >= 0:
                self.provider_combo.setCurrentIndex(index)

    def _on_minimal_limits(self, model_key: str, _context: int) -> None:
        if model_key == self._current_key:
            self.minimal.set_notice("")
            self._refresh_minimal()

    def _on_minimal_apply(self, model_key: str, context: int) -> None:
        self.minimal.set_notice("")
        path = opencode.find_config(self.config.opencode_config_path)
        # выход не трогаем: сохраняем то, что уже стоит в конфиге
        limits = opencode.limits_for(self._opencode_limits(), model_key) or (None, None)
        current_output = limits[1]
        try:
            saved = opencode.apply_limits(path, model_key, context, current_output)
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, "Не удалось применить конфиг", str(exc))
            return
        self.config.opencode_config_path = str(saved)
        self.config.save()
        self._oc_limits = None
        self._oc_limits_stamp = None
        self._minimal_key = None
        self._append_log(f"OpenCode: limit {model_key} → контекст {context}")
        self.statusBar().showMessage(f"Контекст сохранён: {saved}", 6000)
        self._load_model()
        self.minimal.set_notice(f"контекст сохранён в {saved.name}")

    def _choose_model(self) -> None:
        url = self._current_url
        if not url:
            return
        self.config.select_model(url)
        self.config.save()
        self._refresh_models()
        self._refresh_minimal()
        self.statusBar().showMessage("Модель выбрана — откроется при запуске", 5000)

    # ----------------------------------------------------------------- стоимость

    def _opencode_limits(self) -> dict[str, tuple[int | None, int | None]]:
        """Лимиты моделей из конфига OpenCode, с кэшем по времени изменения файла."""
        path = opencode.find_config(self.config.opencode_config_path)
        try:
            stamp = path.stat().st_mtime
        except OSError:
            stamp = None
        if self._oc_limits is None or stamp != self._oc_limits_stamp:
            self._oc_limits = opencode.model_limit_map(path) if path.exists() else {}
            self._oc_limits_stamp = stamp
        return self._oc_limits

    def _workload_from_sources(self, model_key: str) -> tuple[Workload, str]:
        """Контекст — из конфига OpenCode (за вычетом резерва на ответ), выход — типичный.

        Лимит контекста из конфига — это максимум, а не точка компактизации:
        реальные сессии сжимаются примерно на `контекст − лимит ответа`
        (380 000 − 64 000 = 316 000, наблюдения — до 322 тыс.).
        Лимит ответа тоже максимум: настоящие ответы в разы короче.
        """
        latest = self.store.latest(model_key)
        page_context = parse_size(latest.meta.context_window) if latest else None
        page_output = parse_size(latest.meta.output_limit) if latest else None

        config_limits = opencode.limits_for(self._opencode_limits(), model_key) or (None, None)
        config_context, config_output = config_limits
        return workload_from_limits(
            config_context,
            config_output,
            page_context,
            page_output,
        )

    def _load_workload(self, model_key: str) -> None:
        saved = self.config.get_workload(model_key)
        if saved is not None:
            workload, source = saved, "ваши значения"
        else:
            workload, source = self._workload_from_sources(model_key)
        self.cost_panel.set_workload(workload)
        self.cost_panel.set_hint(source)
        self.cost_panel.select_scenario(self.config.cost_scenario or "normal")

    def _on_cost_changed(self) -> None:
        key = self._current_key
        if not key:
            return
        workload = self.cost_panel.workload()
        if not workload.is_valid():
            return
        self.config.set_workload(key, workload)
        self._save_timer.start()
        self._refresh_costs()
        self._update_model_label(key)

    def _on_scenario_changed(self, key: str) -> None:
        if key == self.config.cost_scenario:
            return
        self.config.cost_scenario = key
        self._save_timer.start()
        if self._current_key:
            self._refresh_costs()

    def _pull_workload(self) -> None:
        key = self._current_key
        if not key:
            return
        workload, source = self._workload_from_sources(key)
        self.cost_panel.set_workload(workload)
        self.cost_panel.set_hint(source)
        self.config.set_workload(key, workload)
        self._save_timer.start()
        self._refresh_costs()
        self._update_model_label(key)

    def _allowed_providers(self, snapshot: Snapshot) -> set[str]:
        limits = self._current_limits()
        allowed = {
            quote.provider
            for quote in snapshot.quotes
            if limits.fits(quote.input_rub, quote.output_rub, quote.cache_read_rub)
        }
        return allowed if allowed else {quote.provider for quote in snapshot.quotes}

    def _refresh_costs(self) -> None:
        key = self._current_key
        latest = self.store.latest(key) if key else None
        if latest is None:
            self.cost_panel.set_results({})
            self.table_model.set_costs({})
            return

        workload = self.cost_panel.workload()
        if not workload.is_valid():
            self.cost_panel.set_results({})
            self.table_model.set_costs({})
            return

        quotes = list(latest.quotes)
        pool = [q for q in quotes if q.provider in self._allowed_providers(latest)]
        results: dict[str, tuple | None] = {}
        for scenario in SCENARIOS:
            item = best(pool, workload, scenario)
            if item is None:
                results[scenario.key] = None
                continue
            quote = next((q for q in pool if q.provider == item.provider), None)
            results[scenario.key] = (item, quote) if quote is not None else None
        self.cost_panel.set_results(results)

        selected = SCENARIO_BY_KEY.get(self.cost_panel.scenario_key(), SCENARIOS[1])
        costs: dict[str, dict[str, float]] = {}
        fill_costs: dict[str, dict[str, float]] = {}
        for scenario in SCENARIOS:
            ranked = rank(quotes, workload, scenario)
            costs[scenario.key] = {
                item.provider: item.cost_per_million for item in ranked
            }
            fill_costs[scenario.key] = {
                item.provider: item.fill_per_million for item in ranked
            }
        warmup = {
            quote.provider: warmup_cost(quote, workload.context) for quote in quotes
        }
        self.table_model.set_costs(
            costs, selected.key, warmup, workload.context, fill_costs
        )

    def _model_summary(self, model_key: str) -> tuple[str, str]:
        """(подпись, подсказка) для списка: цена лучшего провайдера в трёх сценариях."""
        latest = self.store.latest(model_key)
        if latest is None:
            return "нет данных", "Цен по модели ещё нет"

        workload = self.config.get_workload(model_key)
        source = "ваши значения"
        if workload is None:
            workload, source = self._workload_from_sources(model_key)

        limits = self.config.get_limits(model_key)
        allowed = {
            quote.provider
            for quote in latest.quotes
            if limits.fits(quote.input_rub, quote.output_rub, quote.cache_read_rub)
        }
        pool = (
            [quote for quote in latest.quotes if quote.provider in allowed]
            if allowed
            else list(latest.quotes)
        )

        parts: list[str] = []
        details: list[str] = [
            f"Контекст {workload.context:,}".replace(",", " ")
            + f", ответ {workload.output:,}".replace(",", " "),
            f"Данные: {source}",
            "",
        ]
        for scenario in SCENARIOS:
            item = best(pool, workload, scenario)
            if item is None:
                details.append(f"{scenario.title}: нет данных")
                continue
            details.append(
                f"{scenario.title}: "
                f"{item.cost_per_million:.2f}".replace(".", ",")
                + f" ₽/M — {item.provider}"
            )
        normal = best(pool, workload, SCENARIO_BY_KEY["normal"])
        if normal is not None:
            parts.append(f"1M {normal.fill_per_million:.0f} ₽")
            details.append(
                f"1M контекста: {normal.fill_per_million:.2f}".replace(".", ",")
                + f" ₽ — {normal.provider}"
            )
        else:
            parts.append("—")
        if limits.is_set():
            details.insert(2, f"В лимитах: {len(allowed)} из {len(latest.quotes)}")
        return " ".join(parts), "\n".join(details)

    def _render_history(self, snapshot: Snapshot) -> None:
        providers = [q.provider for q in sorted(snapshot.quotes, key=lambda q: q.input_rub)]
        current = self.provider_combo.currentText()
        chosen = self._read_pin(snapshot) or self.config.selected_provider(snapshot.model_key)
        self.provider_combo.blockSignals(True)
        self.provider_combo.clear()
        self.provider_combo.addItems(providers)
        if current in providers:
            self.provider_combo.setCurrentText(current)
        elif chosen in providers:
            self.provider_combo.setCurrentText(chosen)
        self.provider_combo.blockSignals(False)
        self._update_chart()

    def _update_chart(self) -> None:
        key = self._current_key
        provider = self.provider_combo.currentText()
        if not key or not provider:
            self.chart.clear()
            return
        history = self.store.history(key, provider)
        points = []
        for row in history:
            try:
                moment = datetime.fromisoformat(row["at"])
            except (TypeError, ValueError):
                continue
            cache = row["cache_read_rub"]
            points.append(
                (
                    moment,
                    float(row["input_rub"]),
                    float(row["output_rub"]),
                    float(cache) if cache is not None else None,
                )
            )
        self.chart.set_series(points, f"{provider} · замеров: {len(points)}")

    # ----------------------------------------------------------------- actions

    def _update_prices(self) -> None:
        """Кнопка «Обновить цены»: сразу проверить сайт и разослать результат."""

        def job(log):
            return self.sync.parse_all(force=True, log=log)

        def done(stats: object) -> None:
            self._refresh_models()
            self._load_model()
            self._refresh_peers()
            self._update_status()
            if isinstance(stats, dict) and stats.get("errors"):
                self._append_log("Часть моделей не обновилась — смотрите журнал")

        self._run(job, done)

    def _fetch_current(self, force: bool) -> None:
        url = self._current_url
        if not url:
            self.statusBar().showMessage("Сначала выберите модель")
            return

        def job(log):
            result = self._fetcher(log).fetch(url, force=force)
            if result.status == "fetched" and result.snapshot is not None:
                # свежие цены сразу всем: папка, прямые пиры, облако
                self.sync.share([result.snapshot], log)
            if result.checked:
                # новая модель тоже считается проверкой цен для всей сети
                self.sync.mark_price_check()
            return result

        def done(result: object) -> None:
            if isinstance(result, FetchResult):
                if result.status == "error":
                    self._append_log(f"Не удалось обновить: {result.message}")
                else:
                    # список слева тоже должен показать новые цены, а не ждать перезапуска
                    self._refresh_models()
                self._load_model()
                self._refresh_peers()
                self._update_status()

        self._run(job, done)

    def _refresh_peers(self) -> None:
        if not hasattr(self, "peers_view"):
            return
        self.peers_view.set_peers(
            self.store.peers(),
            self.config.peer_name,
            self.sync.server.running,
            self.config.peers,
            cloud_state=self.sync.cloud_status(),
            last_sync=self.sync.last_sync_at(),
            prices=self.sync.price_state(),
        )

    def _check_peers(self) -> None:
        """Фоновый пинг настроенных пиров, чтобы зелёные точки были свежими."""
        if self._peer_worker is not None:
            return
        worker = Worker(lambda log: self.sync.check_peers(log))
        self._peer_worker = worker
        worker.signals.result.connect(lambda _result: self._refresh_peers())
        worker.signals.error.connect(self._on_job_error)
        worker.signals.finished.connect(self._peer_done)
        self.pool.start(worker)

    def _peer_done(self) -> None:
        self._peer_worker = None
        self._refresh_peers()

    def _on_activity(self, note: str) -> None:
        """Пришли данные от устройства: обновить UI, не дожидаясь таймера."""
        self._activity_note = note
        self._save_timer.start()
        self._activity_timer.start()

    def _apply_activity(self) -> None:
        latest = self.store.latest(self._current_key) if self._current_key else None
        changed = latest is not None and (
            self._current_snapshot is None or latest.id != self._current_snapshot.id
        )
        self._refresh_models()
        if changed:
            self._load_model()
        elif self._current_snapshot is not None:
            self._render_updated(self._current_snapshot)
        if hasattr(self, "views") and self.views.currentWidget() is self.minimal:
            self._refresh_minimal()
        self._refresh_peers()
        self._update_status()

    def _sync(self) -> None:
        def job(log):
            return self.sync.run(force=False)

        def done(_result: object) -> None:
            self._refresh_models()
            self._load_model()
            self._refresh_peers()
            self._update_status()

        self._run(job, done)

    def _startup_sync(self) -> None:
        self._append_log("Старт: синхронизация и проверка устаревших данных")
        self._sync()

    def _auto_sync(self) -> None:
        """Фоновая синхронизация данных; парсит сайт отдельный планировщик."""
        if self._busy != 0:
            return

        def job(_log):
            return self.sync.sync()

        def done(_result: object) -> None:
            self._refresh_peers()

        self._run(job, done)

    def _add_model(self) -> None:
        """Модели добавляются только в конфиг OpenCode — через его «+»."""
        if self.minimal.current_tab() != 1:
            self._show_minimal()
        self.minimal.set_current_tab(1)
        self.opencode_view.add_model()

    def _remove_model(self) -> None:
        """Удаление тоже идёт через временный конфиг OpenCode."""
        url = self._current_url
        if not url:
            return
        if self.minimal.current_tab() != 1:
            self._show_minimal()
        self.minimal.set_current_tab(1)
        if not self.opencode_view.select_model_by_url(url):
            self.opencode_view.set_notice(
                "Модель не найдена в конфиге OpenCode — обновите список.", error=True
            )
            return
        self.opencode_view.delete_current_model()

    def _open_opencode(self) -> None:
        dialog = OpencodeDialog(self.config, self.store, self)
        dialog.exec()
        if dialog.saved:
            self._append_log(f"OpenCode: провайдеры сохранены в {dialog.doc.path}")
            self._oc_limits = None
            self._oc_limits_stamp = None
            self._minimal_key = None
            self._config_entries_stamp = None
            self._refresh_models()
            self._load_model()
        self._update_status()

    def _open_settings(self) -> None:
        dialog = SettingsDialog(self.config, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        dialog.result_config()
        self.config.save()
        self.sync.stop_server()
        self.sync.stop_background()
        self.sync = SyncService(
            self.store,
            self.config,
            log=self.log_message.emit,
            on_activity=self.activity.emit,
        )
        if self.config.server_enabled:
            self.sync.start_server()
        self.sync.start_background()
        self._peer_timer.start(max(10, self.config.peer_check_seconds) * 1000)
        self._update_status()
        self._refresh_peers()
        self._check_peers()
        self._append_log("Настройки сохранены")

    # ---------------------------------------------------------------- closing

    def closeEvent(self, event) -> None:  # noqa: N802
        self._timer.stop()
        self._age_timer.stop()
        self._peer_timer.stop()
        self._peer_refresh_timer.stop()
        if self._save_timer.isActive():
            self._save_timer.stop()
            self.config.save()
        self.sync.stop_server()
        self.sync.stop_background()
        # даём фоновым задачам завершиться, иначе процесс может падать на выходе
        self.pool.waitForDone(5000)
        super().closeEvent(event)
