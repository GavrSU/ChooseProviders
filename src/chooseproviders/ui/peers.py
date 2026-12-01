"""Вкладка «Устройства»: кто подключён и когда его видели последний раз.

Список строится из истории контактов в SQLite (30 дней). Зелёная точка —
пир отвечал недавно; серая — настроен, но сейчас недоступен. Настроенные
адреса показываются сразу, даже если контакта ещё не было.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from urllib.parse import urlparse

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import QColor, QFont
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..models import fmt_age, fmt_until, utcnow
from ..sync.schedule import parse_iso
from . import theme

ONLINE_AFTER = timedelta(minutes=10)
COLUMNS = ["", "Устройство", "Адрес", "Последний раз", "Впервые", "Дней из 30", "Цены"]


def _norm(address: str) -> str:
    value = (address or "").strip().rstrip("/")
    if "://" in value:
        value = value.split("://", 1)[1]
    return value.casefold()


def _pretty(address: str) -> str:
    parsed = urlparse(address if "://" in address else "http://" + address)
    host = parsed.hostname or address
    return f"{host}:{parsed.port}" if parsed.port else host


def _is_loopback(address: str) -> bool:
    parsed = urlparse(address if "://" in address else "http://" + address)
    return (parsed.hostname or "") in {"127.0.0.1", "localhost", "::1"}


def _first_seen(value: datetime | None) -> str:
    if value is None:
        return "—"
    return value.astimezone().strftime("%d.%m.%Y")


class PeersView(QWidget):
    refresh_requested = pyqtSignal()

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._display: list[dict] = []
        self._self_name = ""
        self._server_running = False
        self._configured: list[str] = []
        self._cloud_state = ""
        self._last_sync: datetime | None = None
        self._prices: dict = {}
        self._build()
        self.apply_theme()

    # ------------------------------------------------------------------ ui

    def _build(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(8)

        top = QHBoxLayout()
        self.self_label = QLabel()
        self.self_label.setTextFormat(Qt.TextFormat.RichText)
        top.addWidget(self.self_label, 1)
        self.check_button = QPushButton("Найти устройства")
        self.check_button.setToolTip(
            "Найти устройства: UDP в локальной сети и облако, затем пинг. "
            "Данные не меняет — для обмена есть «Синхронизировать»."
        )
        self.check_button.clicked.connect(self.refresh_requested.emit)
        top.addWidget(self.check_button)
        layout.addLayout(top)

        self.hint = QLabel()
        self.hint.setWordWrap(True)
        layout.addWidget(self.hint)

        self.table = QTableWidget(0, len(COLUMNS))
        self.table.setHorizontalHeaderLabels(COLUMNS)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(34)
        self.table.setShowGrid(False)
        self.table.setAlternatingRowColors(True)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        header.resizeSection(0, 30)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        # фиксированные ширины: иначе колонка имени съедает адрес и даты
        for column, width, align in (
            (2, 160, Qt.AlignmentFlag.AlignLeft),
            (3, 120, Qt.AlignmentFlag.AlignRight),
            (4, 105, Qt.AlignmentFlag.AlignRight),
            (5, 100, Qt.AlignmentFlag.AlignRight),
            (6, 130, Qt.AlignmentFlag.AlignRight),
        ):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.Fixed)
            header.resizeSection(column, width)
            self.table.horizontalHeaderItem(column).setTextAlignment(
                align | Qt.AlignmentFlag.AlignVCenter
            )
        header.setHighlightSections(False)
        self.table.horizontalHeaderItem(0).setToolTip("Зелёный — устройство в сети")
        self.table.horizontalHeaderItem(5).setToolTip(
            "Сколько дней из последних 30 устройство выходило на связь"
        )
        self.table.horizontalHeaderItem(6).setToolTip(
            "Кто и когда проверит цены по общему плану. Время известно всем заранее."
        )
        layout.addWidget(self.table, 1)

        self.empty = QLabel(
            "Пока никого. Добавьте адреса других устройств в «Настройках» "
            "или включите сервер синхронизации."
        )
        self.empty.setWordWrap(True)
        layout.addWidget(self.empty)

    def apply_theme(self) -> None:
        self.hint.setStyleSheet(f"color: {theme.muted_css()};")
        self.empty.setStyleSheet(f"color: {theme.muted_css()};")
        if self._display:
            self._render()

    # ------------------------------------------------------------------ api

    def set_peers(
        self,
        rows: list[dict],
        self_name: str,
        server_running: bool,
        configured: list[str] | tuple[str, ...] = (),
        now: datetime | None = None,
        cloud_state: str = "",
        last_sync: datetime | None = None,
        prices: dict | None = None,
    ) -> None:
        now = now or utcnow()
        self._self_name = self_name
        self._server_running = server_running
        self._configured = list(configured)
        self._cloud_state = cloud_state
        self._last_sync = last_sync
        self._prices = prices or {}

        display: list[dict] = []
        for row in rows:
            last = row.get("last_seen")
            display.append(
                {
                    **row,
                    "online": last is not None and now - last <= ONLINE_AFTER,
                }
            )

        known = {_norm(row.get("address", "")) for row in display if row.get("address")}
        for address in self._configured:
            if not address or _norm(address) in known:
                continue
            display.append(
                {
                    "key": "addr:" + _norm(address),
                    "name": _pretty(address),
                    "address": address,
                    "source": "настроен",
                    "first_seen": None,
                    "last_seen": None,
                    "seen_count": 0,
                    "active_days": 0,
                    "seen_hours": 0,
                    "online": False,
                }
            )

        display.sort(
            key=lambda row: (
                not row["online"],
                -(row["last_seen"].timestamp() if row["last_seen"] else 0),
                row["name"].casefold(),
            )
        )
        self._display = display
        self._render()

    def _render(self) -> None:
        online = sum(1 for row in self._display if row["online"])
        state = "включён" if self._server_running else "выключен"
        dot = theme.success().name() if self._server_running else theme.muted().name()
        self.self_label.setText(
            f"<span style='color:{dot}'>●</span> Этот компьютер: "
            f"<b>{self._self_name}</b> · сервер {state}"
        )
        synced = fmt_age(self._last_sync) if self._last_sync else "ещё не было"
        price_bits: list[str] = []
        checked_at = parse_iso(str(self._prices.get("at") or ""))
        checked_by = str(self._prices.get("by") or "").strip()
        if checked_at is not None:
            bit = f"цены: {fmt_age(checked_at)}"
            if checked_by:
                bit += f" ({checked_by})"
            price_bits.append(bit)
        plan_at = parse_iso(str(self._prices.get("plan_at") or ""))
        plan_by = str(self._prices.get("plan_by") or "").strip()
        if plan_at is not None:
            bit = f"след. {fmt_until(plan_at)}"
            if plan_by:
                bit += f" ({plan_by})"
            price_bits.append(bit)
        self.hint.setText(
            f"В сети: {online} из {len(self._display)} · синхронизация: {synced} · "
            + (" · ".join(price_bits) + " · " if price_bits else "")
            + "история за 30 дней"
            + (f" · облако: {self._cloud_state}" if self._cloud_state else "")
        )
        self.empty.setVisible(not self._display)

        self.table.setRowCount(0)
        self.table.setRowCount(len(self._display))
        dot_font = QFont(self.font())
        dot_font.setPointSizeF(dot_font.pointSizeF() + 5)
        for index, row in enumerate(self._display):
            color = theme.success() if row["online"] else theme.muted()
            dot_item = QTableWidgetItem("●")
            dot_item.setFont(dot_font)
            dot_item.setForeground(QColor(color))
            dot_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self.table.setItem(index, 0, dot_item)

            name_item = QTableWidgetItem(row["name"])
            name_item.setToolTip(
                "Источник: {source} · часов с данными: {hours} · контактов: {count}".format(
                    source=row.get("source") or "—",
                    hours=row.get("seen_hours", 0),
                    count=row.get("seen_count", 0),
                )
            )
            self.table.setItem(index, 1, name_item)

            address = row.get("address") or ""
            label = address or "—"
            if address:
                label = _pretty(address)
            if address and _is_loopback(address) and row.get("source") == "входящее":
                # телефон по USB подключается через adb reverse и виден как 127.0.0.1
                label = "USB / adb"
            address_item = QTableWidgetItem(label)
            if address:
                address_item.setToolTip(address)
            self.table.setItem(index, 2, address_item)

            last = row.get("last_seen")
            last_item = QTableWidgetItem(fmt_age(last) if last else "—")
            last_item.setTextAlignment(
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
            )
            self.table.setItem(index, 3, last_item)

            first_item = QTableWidgetItem(_first_seen(row.get("first_seen")))
            first_item.setTextAlignment(
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
            )
            self.table.setItem(index, 4, first_item)

            days_item = QTableWidgetItem(str(row.get("active_days", 0)))
            days_item.setTextAlignment(
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
            )
            self.table.setItem(index, 5, days_item)

            price_text = "—"
            price_tip = ""
            name_key = (row["name"] or "").casefold()
            if plan_at is not None and plan_by and name_key == plan_by.casefold():
                price_text = fmt_until(plan_at)
                price_tip = f"По общему плану проверит цены: {plan_by}"
                if checked_at is not None and checked_by.casefold() == name_key:
                    price_tip += f"\nПоследний раз проверял: {fmt_age(checked_at)} назад"
            elif checked_at is not None and checked_by and name_key == checked_by.casefold():
                price_text = "проверил"
                price_tip = f"Последний раз проверял цены: {fmt_age(checked_at)} назад"
            price_item = QTableWidgetItem(price_text)
            price_item.setTextAlignment(
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
            )
            if price_tip:
                price_item.setToolTip(price_tip)
            self.table.setItem(index, 6, price_item)
