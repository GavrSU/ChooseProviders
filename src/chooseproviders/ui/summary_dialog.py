"""Локальная сводка по всем моделям: цена 1M контекста и Intelligence Index."""

from __future__ import annotations

import time
from collections.abc import Callable
from pathlib import Path

from PyQt6.QtCore import QThreadPool, Qt, QUrl
from PyQt6.QtGui import QBrush, QDesktopServices, QFont
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from .. import summary as summary_module
from ..summary import (
    CACHE_TTL_SECONDS,
    LIMIT_LABELS,
    LIMITS,
    SORT_INTELLIGENCE,
    SORT_PRICE,
    SummaryRow,
    cache_age,
    fmt_updated,
    load_cache,
    modality_text,
    save_cache,
    sort_rows,
)
from . import theme
from .workers import Worker

COLUMNS = [
    "Модель",
    "Ум",
    "Вход",
    "200K, ₽",
    "500K, ₽",
    "1M, ₽",
    "₽ за ум",
    "Провайдер",
]
COL_MODEL = 0
COL_INTEL = 1
COL_INPUT = 2
COL_PRICE = {limit: 3 + index for index, limit in enumerate(LIMITS)}
COL_RATIO = 6
COL_PROVIDER = 7

Builder = Callable[[list[SummaryRow], Callable[[str], None]], list[SummaryRow]]

# Держим ссылку на работающий Worker, даже если окно закрыли до конца загрузки.
_ACTIVE_WORKERS: set[Worker] = set()


def _money(value: float | None) -> str:
    if value is None:
        return "—"
    if value >= 1000:
        return f"{round(value):,}".replace(",", " ")
    return f"{value:,.2f}".replace(",", " ").replace(".", ",")


def _number(value: float | None) -> str:
    if value is None:
        return "—"
    return f"{value:,.1f}".replace(",", " ").replace(".", ",")


def _ratio(value: float | None) -> str:
    if value is None:
        return "—"
    if value >= 100:
        return f"{round(value):,}".replace(",", " ")
    return f"{value:,.2f}".replace(",", " ").replace(".", ",")


def _context_label(tokens: int) -> str:
    if not tokens:
        return "—"
    if tokens >= 1_000_000:
        text = f"{tokens / 1_000_000:.1f}".rstrip("0").rstrip(".")
        return text + "M"
    return f"{round(tokens / 1000)}K"


class SummaryWindow(QDialog):
    """Сводная таблица: лучший провайдер по лимитам, ум и модальности."""

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        path: Path | None = None,
        rows: list[SummaryRow] | None = None,
        updated: float | None = None,
        builder: Builder | None = None,
        auto_refresh: bool | None = None,
    ):
        super().__init__(parent)
        self._path = path
        self._builder = builder or self._default_builder
        self._rows: list[SummaryRow] = list(rows or [])
        self._updated = updated
        self._workers: list[Worker] = []
        self._loading = False
        self._failed = False
        self.pool = QThreadPool.globalInstance()

        self.setWindowTitle("Сводка по моделям · только этот компьютер")
        self.resize(1180, 780)
        self._build()

        if rows is None:
            cached, cached_at = load_cache(path)
            self._rows = cached
            self._updated = cached_at
        if auto_refresh is None:
            age = cache_age(self._updated)
            auto_refresh = not self._rows or age is None or age > CACHE_TTL_SECONDS
        self._rebuild()
        self._update_status()
        if auto_refresh:
            self.refresh()

    # ------------------------------------------------------------------ ui

    def _build(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(10, 8, 10, 8)
        outer.setSpacing(6)

        title = QLabel("<b>Сводка по моделям</b>")
        outer.addWidget(title)

        note = QLabel(
            "Только на этом компьютере: читаем открытый API RouterAI и страницы "
            "сайта, в mesh и на телефон ничего не отправляется. Для каждого лимита "
            "берётся самый дешёвый провайдер, который этот лимит поддерживает."
        )
        note.setWordWrap(True)
        note.setStyleSheet(f"color: {theme.muted_css()};")
        outer.addWidget(note)

        controls = QHBoxLayout()
        controls.setSpacing(8)

        controls.addWidget(QLabel("Лимит:"))
        self.limit_combo = QComboBox()
        for limit in LIMITS:
            self.limit_combo.addItem(LIMIT_LABELS[limit], limit)
        self.limit_combo.setCurrentIndex(len(LIMITS) - 1)
        self.limit_combo.currentIndexChanged.connect(self._rebuild)
        controls.addWidget(self.limit_combo)

        controls.addSpacing(10)
        controls.addWidget(QLabel("Сортировка:"))
        self.mode_combo = QComboBox()
        self.mode_combo.addItem("По нашей цене", SORT_PRICE)
        self.mode_combo.addItem("По цене за единицу ума", SORT_INTELLIGENCE)
        self.mode_combo.currentIndexChanged.connect(self._on_mode_changed)
        controls.addWidget(self.mode_combo)

        self.intel_from_label = QLabel("Ум от:")
        controls.addWidget(self.intel_from_label)
        self.intel_from = QDoubleSpinBox()
        self.intel_from.setRange(0.0, 100.0)
        self.intel_from.setDecimals(1)
        self.intel_from.setSingleStep(1.0)
        self.intel_from.setValue(0.0)
        self.intel_from.valueChanged.connect(self._rebuild)
        controls.addWidget(self.intel_from)

        self.intel_to_label = QLabel("до:")
        controls.addWidget(self.intel_to_label)
        self.intel_to = QDoubleSpinBox()
        self.intel_to.setRange(0.0, 100.0)
        self.intel_to.setDecimals(1)
        self.intel_to.setSingleStep(1.0)
        self.intel_to.setValue(100.0)
        self.intel_to.valueChanged.connect(self._rebuild)
        controls.addWidget(self.intel_to)

        controls.addStretch(1)
        self.refresh_button = QPushButton("Обновить")
        self.refresh_button.setToolTip(
            "Запросить список моделей и провайдеров заново.\n"
            "Intelligence Index берётся с сайта и кэшируется на 30 дней."
        )
        self.refresh_button.clicked.connect(self.refresh)
        controls.addWidget(self.refresh_button)
        outer.addLayout(controls)

        self.status_label = QLabel()
        self.status_label.setStyleSheet(f"color: {theme.muted_css()};")
        outer.addWidget(self.status_label)

        self.table = QTableWidget(0, len(COLUMNS))
        self.table.setHorizontalHeaderLabels(COLUMNS)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(28)
        self.table.setShowGrid(False)
        self.table.setAlternatingRowColors(True)
        self.table.setSelectionBehavior(
            QAbstractItemView.SelectionBehavior.SelectRows
        )
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setWordWrap(False)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(COL_MODEL, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(COL_INPUT, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(COL_PROVIDER, QHeaderView.ResizeMode.Stretch)
        for column in (
            COL_INTEL,
            COL_PRICE[LIMITS[0]],
            COL_PRICE[LIMITS[1]],
            COL_PRICE[LIMITS[2]],
            COL_RATIO,
        ):
            header.setSectionResizeMode(
                column, QHeaderView.ResizeMode.ResizeToContents
            )
        header.setHighlightSections(False)
        header.setMinimumSectionSize(72)
        self.table.horizontalHeaderItem(COL_INTEL).setToolTip(
            "Artificial Analysis Intelligence Index с сайта RouterAI"
        )
        self.table.horizontalHeaderItem(COL_RATIO).setToolTip(
            "Цена при выбранном лимите, делённая на Intelligence Index"
        )
        self.table.horizontalHeaderItem(COL_MODEL).setToolTip(
            "Двойной клик по строке — открыть модель на сайте"
        )
        self.table.doubleClicked.connect(self._open_site)
        outer.addWidget(self.table, 1)

        self._on_mode_changed()

    # --------------------------------------------------------------- данные

    def _default_builder(
        self, previous: list[SummaryRow], log: Callable[[str], None]
    ) -> list[SummaryRow]:
        return summary_module.build_summary(previous=previous, log=log)

    def _limit(self) -> int:
        value = self.limit_combo.currentData()
        return int(value) if value else LIMITS[-1]

    def _mode(self) -> str:
        value = self.mode_combo.currentData()
        return str(value or SORT_PRICE)

    def _on_mode_changed(self, *_args) -> None:
        smart = self._mode() == SORT_INTELLIGENCE
        for widget in (
            self.intel_from_label,
            self.intel_from,
            self.intel_to_label,
            self.intel_to,
        ):
            widget.setEnabled(smart)
        self._rebuild()

    def refresh(self) -> None:
        if self._loading:
            return
        self._loading = True
        self._failed = False
        self.refresh_button.setEnabled(False)
        self.status_label.setText("Обновляю: запрашиваю список моделей…")
        worker = Worker(lambda log: self._builder(self._rows, log))
        worker.signals.log.connect(self._on_log)
        worker.signals.result.connect(self._on_result)
        worker.signals.error.connect(self._on_error)
        worker.signals.finished.connect(lambda w=worker: self._on_finished(w))
        self._workers.append(worker)
        _ACTIVE_WORKERS.add(worker)
        self.pool.start(worker)

    def _on_log(self, text: str) -> None:
        self.status_label.setText(text)

    def _on_result(self, rows: object) -> None:
        if not isinstance(rows, list):
            return
        self._rows = rows
        self._updated = time.time()
        try:
            save_cache(self._rows, self._updated, self._path)
        except OSError:
            pass
        self._rebuild()
        self._update_status()

    def _on_error(self, text: str) -> None:
        self._failed = True
        last = text.strip().splitlines()[-1] if text.strip() else "неизвестная ошибка"
        self.status_label.setText(f"Не удалось обновить: {last}")

    def _on_finished(self, worker: Worker | None = None) -> None:
        if worker is not None:
            _ACTIVE_WORKERS.discard(worker)
            if worker in self._workers:
                self._workers.remove(worker)
        self._loading = False
        self.refresh_button.setEnabled(True)
        if self._updated and not self._failed:
            self._update_status()

    def _update_status(self) -> None:
        if self._loading:
            return
        with_intel = sum(1 for row in self._rows if row.intelligence)
        text = (
            f"Обновлено: {fmt_updated(self._updated)} · моделей {len(self._rows)}"
            f" · с умом {with_intel}"
        )
        shown = self.table.rowCount()
        if shown != len(self._rows):
            text += f" · показано {shown}"
        self.status_label.setText(text)

    # ------------------------------------------------------------- таблица

    def _rebuild(self, *_args) -> None:
        limit = self._limit()
        mode = self._mode()
        rows = sort_rows(
            self._rows,
            limit,
            mode,
            self.intel_from.value(),
            self.intel_to.value(),
        )
        self.table.setRowCount(0)
        self.table.setRowCount(len(rows))
        bold = QFont(self.font())
        bold.setBold(True)
        muted = theme.muted_css()

        header_item = self.table.horizontalHeaderItem(COL_PROVIDER)
        if header_item is not None:
            header_item.setText(f"Провайдер ({LIMIT_LABELS[limit]})")

        for index, row in enumerate(rows):
            price = row.price_at(limit)
            cells: list[tuple[int, str, str]] = [
                (
                    COL_MODEL,
                    row.title,
                    f"{row.key}\nДвойной клик — открыть на сайте",
                ),
                (
                    COL_INTEL,
                    _number(row.intelligence),
                    "Artificial Analysis Intelligence Index (с сайта RouterAI)",
                ),
                (COL_INPUT, modality_text(row.inputs), modality_text(row.inputs)),
            ]
            for column_limit in LIMITS:
                item = row.prices.get(column_limit)
                cells.append(
                    (
                        COL_PRICE[column_limit],
                        _money(item.price if item else None),
                        (
                            f"{item.provider} · контекст {_context_label(item.context)}"
                            if item
                            else "Нет провайдера с таким контекстом"
                        ),
                    )
                )
            cells.append(
                (
                    COL_RATIO,
                    _ratio(row.per_intelligence(limit)),
                    f"цена при {LIMIT_LABELS[limit]} / Intelligence Index",
                )
            )
            cells.append(
                (
                    COL_PROVIDER,
                    row.provider_at(limit) or "—",
                    row.developer or "",
                )
            )

            for column, text, tooltip in cells:
                item = QTableWidgetItem(text)
                item.setToolTip(tooltip)
                if column in (
                    COL_INTEL,
                    COL_RATIO,
                    *COL_PRICE.values(),
                ):
                    item.setTextAlignment(
                        Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
                    )
                else:
                    item.setTextAlignment(
                        Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
                    )
                if column == COL_MODEL:
                    item.setData(Qt.ItemDataRole.UserRole, row.key)
                if column == COL_PROVIDER and not price:
                    item.setForeground(QBrush(theme.muted()))
                if mode == SORT_PRICE and price and column == COL_PRICE[limit]:
                    item.setFont(bold)
                if mode == SORT_INTELLIGENCE and column == COL_RATIO:
                    item.setFont(bold)
                if row.intelligence is None and column == COL_INTEL:
                    item.setForeground(QBrush(theme.muted()))
                self.table.setItem(index, column, item)

        if not rows:
            self.status_label.setText(
                "Пока пусто — нажмите «Обновить», чтобы загрузить модели."
                if not self._rows
                else "Нет моделей под выбранные условия."
            )
        else:
            self._update_status()

    def _open_site(self, index) -> None:
        item = self.table.item(index.row(), COL_MODEL)
        if item is None:
            return
        key = str(item.data(Qt.ItemDataRole.UserRole) or "")
        if not key.startswith("routerai:"):
            return
        model_id = key.split(":", 1)[1]
        QDesktopServices.openUrl(QUrl(f"https://routerai.ru/models/{model_id}"))
