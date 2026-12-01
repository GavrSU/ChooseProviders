"""Вкладка OpenCode: параметры модели слева, реальный и временный конфиг справа.

Источник правды — настоящий `opencode.json(c)`: из него строится список моделей
и начальные значения формы. Правки складываются во временный конфиг и пишутся
в реальный только по кнопке «Сохранить». Значения, которые есть на странице
модели, можно сбросить маленькой кнопкой ↺.
"""

from __future__ import annotations

import copy
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from PyQt6.QtCore import QEvent, QObject, QPointF, Qt, QTimer, QUrl, pyqtSignal
from PyQt6.QtGui import (
    QColor,
    QDesktopServices,
    QFont,
    QGuiApplication,
    QWheelEvent,
    QSyntaxHighlighter,
    QTextCharFormat,
    QTextCursor,
    QTextFormat,
)
from PyQt6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSplitter,
    QTabWidget,
    QTextEdit,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from pygments import lex
from pygments.lexers import JavascriptLexer
from pygments.token import Token

from .. import opencode
from .. import opencode_fill
from ..config import AppConfig
from ..models import Snapshot
from ..store import Store
from . import theme

CATALOG_URL = "https://routerai.ru/models/"
RESET_TIP = "Сбросить на дефолтные значения для модели"


# ---------------------------------------------------------------- подсветка


class JsonHighlighter(QSyntaxHighlighter):
    """Подсветка JSONC через Pygments: токенизатор готовый, цвета — из темы."""

    def __init__(self, document):
        super().__init__(document)
        self._lexer = JavascriptLexer(stripnl=False)
        self.apply_theme()

    def apply_theme(self) -> None:
        base = theme.base()
        text = theme.text()
        muted = theme.muted()
        self._formats = {
            "key": self._format(theme.accent() if theme.is_dark() else QColor("#1f4fa3"), bold=True),
            "string": self._format(theme.success()),
            "number": self._format(QColor("#ffb86b") if theme.is_dark() else QColor("#a34f00")),
            "constant": self._format(QColor("#ff8a80") if theme.is_dark() else QColor("#9b1c14")),
            "comment": self._format(muted, italic=True),
            "punct": self._format(_blend(text, base, 0.35)),
        }
        self.rehighlight()

    @staticmethod
    def _format(color: QColor, bold: bool = False, italic: bool = False) -> QTextCharFormat:
        fmt = QTextCharFormat()
        fmt.setForeground(color)
        if bold:
            fmt.setFontWeight(QFont.Weight.DemiBold)
        if italic:
            fmt.setFontItalic(True)
        return fmt

    def highlightBlock(self, text: str) -> None:  # noqa: N802
        if not text:
            return
        position = 0
        limit = len(text)
        for token, value in lex(text, self._lexer):
            length = len(value)
            if not length:
                continue
            if token in Token.Literal.String:
                rest = text[position + length:].lstrip()
                fmt = self._formats["key"] if rest.startswith(":") else self._formats["string"]
            else:
                fmt = self._format_for(token)
            if fmt is not None and position < limit:
                self.setFormat(position, min(length, limit - position), fmt)
            position += length
            if position >= limit:
                break

    def _format_for(self, token) -> QTextCharFormat | None:
        if token in Token.Name.Tag:
            return self._formats["key"]
        if token in Token.Literal.Number:
            return self._formats["number"]
        if token in Token.Keyword.Constant:
            return self._formats["constant"]
        if token in Token.Comment:
            return self._formats["comment"]
        if token in Token.Punctuation or token in Token.Operator:
            return self._formats["punct"]
        return None


def _blend(first: QColor, second: QColor, t: float) -> QColor:
    return QColor(
        round(first.red() * (1 - t) + second.red() * t),
        round(first.green() * (1 - t) + second.green() * t),
        round(first.blue() * (1 - t) + second.blue() * t),
    )


class NoWheelComboBox(QComboBox):
    """Список, который не переключается колесом мыши.

    Колесо прокручивает только контейнер с параметрами, поэтому случайно
    поменять значение при прокрутке формы нельзя.
    """

    def wheelEvent(self, event: QWheelEvent) -> None:  # noqa: N802
        area = self.parentWidget()
        while area is not None and not isinstance(area, QScrollArea):
            area = area.parentWidget()
        if area is not None:
            viewport = area.viewport()
            local = viewport.mapFromGlobal(event.globalPosition().toPoint())
            forwarded = QWheelEvent(
                QPointF(local),
                event.globalPosition(),
                event.pixelDelta(),
                event.angleDelta(),
                event.buttons(),
                event.modifiers(),
                event.phase(),
                event.inverted(),
            )
            QApplication.sendEvent(viewport, forwarded)
            event.accept()
            return
        event.ignore()


# ------------------------------------------------------------------- поля


@dataclass(frozen=True)
class FieldSpec:
    key: str
    label: str
    target: str  # model | provider
    path: tuple[str, ...]
    kind: str  # readonly | text | secret | int | float | bool | enum | modalities | pin | json
    optional: bool = False
    placeholder: str = ""
    choices: tuple[str, ...] = ()
    site: bool = False
    cost: bool = False


PROVIDER_FIELDS = (
    FieldSpec("base_url", "baseURL", "provider", ("settings", "baseURL"), "text",
              placeholder="https://routerai.ru/api/v1"),
    FieldSpec("api_key", "API-ключ", "provider", ("settings", "apiKey"), "text",
              placeholder="{env:ROUTERAI_API_KEY}"),
)

MAIN_FIELDS = (
    FieldSpec("model_id", "ID модели", "model", (), "readonly"),
    FieldSpec("name", "Название", "model", ("name",), "text", site=True),
    FieldSpec("pin", "Провайдер", "model", ("body", "provider", "only"), "pin", site=True),
    FieldSpec("context", "Контекст, ток.", "model", ("limit", "context"), "int",
              site=True, placeholder="например, 128000"),
    FieldSpec("output", "Выход, ток.", "model", ("limit", "output"), "int",
              site=True, placeholder="например, 8192"),
)

OPTIONAL_FIELDS = (
    FieldSpec("tools", "Инструменты", "model", ("capabilities", "tools"), "bool", site=True),
    FieldSpec("modalities_in", "Вход", "model", ("capabilities", "input"), "modalities",
              site=True, placeholder="text, image"),
    FieldSpec("modalities_out", "Выход", "model", ("capabilities", "output"), "modalities",
              site=True, placeholder="text"),
    FieldSpec("release_date", "release_date", "model", ("release_date",), "text",
              optional=True, site=True, placeholder="2026-11-01"),
    FieldSpec("modelID", "modelID", "model", ("modelID",), "text", optional=True,
              placeholder="другое имя модели у провайдера"),
    FieldSpec("family", "family", "model", ("family",), "text", optional=True),
    FieldSpec("attachment", "attachment", "model", ("attachment",), "bool", optional=True),
    FieldSpec("reasoning", "reasoning", "model", ("reasoning",), "bool", optional=True),
    FieldSpec("temperature", "temperature", "model", ("temperature",), "bool", optional=True),
    FieldSpec("tool_call", "tool_call", "model", ("tool_call",), "bool", optional=True),
    FieldSpec("interleaved", "interleaved", "model", ("interleaved",), "text", optional=True,
              placeholder="reasoning"),
    FieldSpec("status", "status", "model", ("status",), "enum", optional=True,
              choices=("active", "alpha", "beta", "deprecated")),
    FieldSpec("options", "options", "model", ("options",), "json", optional=True,
              placeholder='{"reasoningEffort": "high"}'),
    FieldSpec("headers", "headers", "model", ("headers",), "json", optional=True,
              placeholder='{"X-Title": "ChooseProviders"}'),
    FieldSpec("variants", "variants", "model", ("variants",), "json", optional=True,
              placeholder='{"fast": {"disabled": true}}'),
    FieldSpec("experimental", "experimental", "model", ("experimental",), "bool", optional=True),
)

COST_FIELDS = (
    FieldSpec("cost_input", "Вход, ₽/M", "model", ("cost", "input"), "float",
              optional=True, site=True, cost=True),
    FieldSpec("cost_output", "Выход, ₽/M", "model", ("cost", "output"), "float",
              optional=True, site=True, cost=True),
    FieldSpec("cost_cache", "Кэш: чтение, ₽/M", "model", ("cost", "cache_read"), "float",
              optional=True, site=True, cost=True),
    FieldSpec("cost_cache_write", "Кэш: запись, ₽/M", "model", ("cost", "cache_write"), "float",
              optional=True, site=True, cost=True),
)

ALL_FIELDS = PROVIDER_FIELDS + MAIN_FIELDS + OPTIONAL_FIELDS + COST_FIELDS
COST_KEYS = {spec.key for spec in COST_FIELDS}


def _fmt_number(value: object) -> str:
    if isinstance(value, bool):
        return "да" if value else "нет"
    if isinstance(value, float):
        if value.is_integer():
            return str(int(value))
        return f"{value:g}".replace(".", ",")
    if isinstance(value, int):
        return f"{value:,}".replace(",", " ")
    return "" if value is None else str(value)


def _parse_int(text: str) -> int | None:
    cleaned = text.replace("\u00a0", "").replace(" ", "").replace("_", "").strip()
    if not cleaned:
        return None
    return int(cleaned)


def _parse_float(text: str) -> float | None:
    cleaned = text.replace("\u00a0", "").replace(" ", "").replace(",", ".").strip()
    if not cleaned:
        return None
    return float(cleaned)


def _get(container: dict, path: tuple[str, ...]):
    current = container
    for key in path:
        if not isinstance(current, dict) or key not in current:
            return None
        current = current[key]
    return current


def _set(container: dict, path: tuple[str, ...], value) -> None:
    current = container
    for key in path[:-1]:
        child = current.get(key)
        if not isinstance(child, dict):
            child = {}
            current[key] = child
        current = child
    current[path[-1]] = value


def _delete(container: dict, path: tuple[str, ...]) -> None:
    parents: list[tuple[dict, str]] = []
    current = container
    for key in path[:-1]:
        child = current.get(key)
        if not isinstance(child, dict):
            return
        parents.append((current, key))
        current = child
    current.pop(path[-1], None)
    for parent, key in reversed(parents):
        child = parent.get(key)
        if isinstance(child, dict) and not child:
            parent.pop(key, None)
        else:
            break


def preview_line(spec: FieldSpec, value) -> str:
    key = spec.path[-1] if spec.path else spec.label
    return f"{json.dumps(key, ensure_ascii=False)}: {json.dumps(value, ensure_ascii=False)}"


def preview_value(spec: FieldSpec):
    if spec.kind == "bool":
        return True
    if spec.kind == "enum":
        return spec.choices[0] if spec.choices else "значение"
    if spec.kind == "json":
        return {}
    if spec.kind == "modalities":
        return ["text"]
    if spec.kind == "int":
        return 128000
    if spec.kind == "float":
        return 1.0
    if spec.kind == "pin":
        return ["provider"]
    return "значение"


# --------------------------------------------------------------- диалог «+»


class AddModelDialog(QDialog):
    """Вставьте ссылку на модель — остальное приложение подтянет само."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowTitle("Новая модель")
        self.setMinimumWidth(520)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(8)

        hint = QLabel(
            "Где искать модели: "
            f"<a href='{CATALOG_URL}'>{CATALOG_URL}</a><br>"
            "Откройте каталог, выберите модель и вставьте ссылку на её страницу. "
            "Название, контекст, выход, цены и возможности подтянутся с сайта."
        )
        hint.setWordWrap(True)
        hint.setOpenExternalLinks(True)
        layout.addWidget(hint)

        self.url_edit = QLineEdit(CATALOG_URL)
        self.url_edit.setPlaceholderText("https://routerai.ru/models/author/model")
        self.url_edit.returnPressed.connect(self.accept)
        layout.addWidget(self.url_edit)

        self.error_label = QLabel("")
        self.error_label.setWordWrap(True)
        self.error_label.setStyleSheet(f"color: {theme.danger().name()};")
        layout.addWidget(self.error_label)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self._ok_button = buttons.button(QDialogButtonBox.StandardButton.Ok)
        self._ok_button.setText("Добавить")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("Отмена")
        self.url_edit.selectAll()

    def _accept(self) -> None:
        if not self.url().strip():
            self.error_label.setText("Вставьте ссылку на модель.")
            return
        self.accept()

    def url(self) -> str:
        return self.url_edit.text().strip()


def _model_key_parts(model_key: str) -> tuple[str, str] | None:
    if ":" not in model_key:
        return None
    provider_id, model_id = model_key.split(":", 1)
    return (provider_id, model_id) if provider_id and model_id else None


# ------------------------------------------------------------- сама вкладка


class OpenCodeView(QWidget):
    model_requested = pyqtSignal(str)
    add_requested = pyqtSignal(str)
    site_requested = pyqtSignal(str, str)  # url, model_key
    advanced_requested = pyqtSignal()
    saved = pyqtSignal(str)
    config_changed = pyqtSignal()

    def __init__(
        self,
        config: AppConfig,
        store: Store,
        log: Callable[[str], None] | None = None,
        home: Path | None = None,
    ):
        super().__init__()
        self.config = config
        self.store = store
        self.log = log or (lambda _text: None)
        self.home = home
        self.doc = opencode.Document(path=Path("opencode.jsonc"), exists=False)
        self.providers: dict = {}
        self._model_key = ""
        self._snapshot: Snapshot | None = None
        self._provider_id: str | None = None
        self._model_id: str | None = None
        self._entries: list[tuple[str, str, str]] = []
        self._current_url: str | None = None
        self._chosen_url: str | None = None
        self._widgets: dict[str, QWidget] = {}
        self._specs: dict[str, FieldSpec] = {}
        self._widget_specs: dict[QWidget, FieldSpec] = {}
        self._reset_buttons: dict[str, QToolButton] = {}
        self._loading = False
        self._pending: FieldSpec | None = None
        self._dirty = False
        self._cost_mode = "manual"
        self._requested_sites: set[str] = set()
        self._conflict = False
        self._highlight = None
        self._editing_temp = False
        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.setInterval(350)
        self._save_timer.timeout.connect(self._flush)
        self._watch_timer = QTimer(self)
        self._watch_timer.setInterval(1500)
        self._watch_timer.timeout.connect(self._check_disk_changes)
        self._build()
        self.apply_theme()
        app = QGuiApplication.instance()
        if app is not None:
            app.paletteChanged.connect(self.apply_theme)
        self.reload()
        self._watch_timer.start()

    # ------------------------------------------------------------------ ui

    def _build(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 4, 8, 6)
        layout.setSpacing(5)

        self.model_button = QToolButton()
        self.model_button.setObjectName("minimalModel")
        self.model_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.model_button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
        self.model_button.setToolTip("Выбрать модель из конфига OpenCode")
        model_font = QFont(self.font())
        model_font.setPointSizeF(model_font.pointSizeF() + 2)
        model_font.setBold(True)
        self.model_button.setFont(model_font)

        self.add_button = QToolButton()
        self.add_button.setText("+")
        self.add_button.setToolTip("Добавить модель по ссылке на страницу routerai")
        self.add_button.clicked.connect(self._open_add_dialog)

        self.delete_button = QToolButton()
        self.delete_button.setText("−")
        self.delete_button.setToolTip("Удалить модель из конфига")
        self.delete_button.clicked.connect(self.delete_current_model)

        self.state_label = QLabel()
        self.state_label.setStyleSheet(f"color: {theme.muted_css()};")
        self.state_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)

        self.advanced_button = QPushButton("Расширенный")
        self.advanced_button.setToolTip("Вернуться к расширенному интерфейсу")
        self.advanced_button.clicked.connect(self.advanced_requested.emit)

        top = QHBoxLayout()
        top.setSpacing(6)
        top.addWidget(self.model_button)
        top.addWidget(self.add_button)
        top.addWidget(self.delete_button)
        top.addWidget(self.state_label, 1)
        top.addWidget(self.advanced_button)
        layout.addLayout(top)

        splitter = QSplitter(Qt.Orientation.Horizontal)

        # ---------------- слева: параметры
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        form_host = QWidget()
        self.form = QFormLayout(form_host)
        self.form.setContentsMargins(2, 2, 8, 2)
        self.form.setSpacing(5)
        self.form.setLabelAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        scroll.setWidget(form_host)

        self._add_section("Провайдер · общее")
        self._add_page_url_row()
        for spec in PROVIDER_FIELDS:
            self._add_field(spec)
        self._add_section("Основные параметры модели")
        for spec in MAIN_FIELDS:
            self._add_field(spec)
        self._add_section("Дополнительные параметры")
        for spec in OPTIONAL_FIELDS:
            self._add_field(spec)

        # цены: программа или ручной ввод
        self.cost_program_button = QPushButton("Из программы")
        self.cost_program_button.setCheckable(True)
        self.cost_program_button.setToolTip(
            "Подставить цены из последнего замера программы для этой модели.\n"
            "Если стоимость в конфиге совпадает с расчётом — режим включается сам."
        )
        self.cost_manual_button = QPushButton("Вручную")
        self.cost_manual_button.setCheckable(True)
        self.cost_manual_button.setToolTip("Разрешить ручной ввод цен")
        self.cost_group = QButtonGroup(self)
        self.cost_group.setExclusive(True)
        self.cost_group.addButton(self.cost_program_button)
        self.cost_group.addButton(self.cost_manual_button)
        self.cost_program_button.clicked.connect(lambda: self._set_cost_mode("program", apply=True))
        self.cost_manual_button.clicked.connect(lambda: self._set_cost_mode("manual"))
        cost_row = QWidget()
        cost_layout = QHBoxLayout(cost_row)
        cost_layout.setContentsMargins(0, 0, 0, 0)
        cost_layout.setSpacing(4)
        cost_layout.addWidget(self.cost_program_button)
        cost_layout.addWidget(self.cost_manual_button)
        cost_layout.addStretch(1)
        self.form.addRow("Цены:", cost_row)
        for spec in COST_FIELDS:
            self._add_field(spec)

        self.form.addRow(QLabel(""))
        splitter.addWidget(scroll)

        # ---------------- справа: реальный и временный конфиг
        right = QWidget()
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(6, 2, 2, 2)
        right_layout.setSpacing(4)

        json_top = QHBoxLayout()
        json_top.setSpacing(4)
        self.path_label = QLabel()
        self.path_label.setStyleSheet(f"color: {theme.muted_css()};")
        self.path_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        json_top.addWidget(self.path_label, 1)
        self.edit_button = QToolButton()
        self.edit_button.setText("Править временный")
        self.edit_button.setCheckable(True)
        self.edit_button.setToolTip(
            "Разрешить ручную правку временного конфига.\n"
            "Реальный файл при этом не меняется.\n"
            "Применяется секция providers; остальные правки игнорируются."
        )
        self.edit_button.toggled.connect(self._toggle_edit)
        json_top.addWidget(self.edit_button)
        self.apply_json_button = QPushButton("Применить правку")
        self.apply_json_button.setVisible(False)
        self.apply_json_button.clicked.connect(self._apply_temp_json)
        json_top.addWidget(self.apply_json_button)
        self.open_button = QToolButton()
        self.open_button.setText("Открыть")
        self.open_button.setToolTip("Открыть реальный файл конфига в редакторе по умолчанию")
        self.open_button.clicked.connect(self._open_in_editor)
        json_top.addWidget(self.open_button)
        self.reload_button = QToolButton()
        self.reload_button.setText("Перечитать")
        self.reload_button.setToolTip("Перечитать реальный конфиг с диска")
        self.reload_button.clicked.connect(self.reload)
        json_top.addWidget(self.reload_button)
        right_layout.addLayout(json_top)

        self.json_tabs = QTabWidget()
        self.real_page = QWidget()
        real_layout = QVBoxLayout(self.real_page)
        real_layout.setContentsMargins(0, 0, 0, 0)
        self.real_edit = self._make_json_edit()
        self.real_edit.setReadOnly(True)
        self.real_edit.setPlaceholderText("Файла ещё нет — он появится после сохранения")
        self.real_highlighter = JsonHighlighter(self.real_edit.document())
        real_layout.addWidget(self.real_edit)
        self.json_tabs.addTab(self.real_page, "Реальный конфиг")

        self.temp_page = QWidget()
        temp_layout = QVBoxLayout(self.temp_page)
        temp_layout.setContentsMargins(0, 0, 0, 0)
        self.temp_edit = self._make_json_edit()
        self.temp_edit.setReadOnly(True)
        self.temp_highlighter = JsonHighlighter(self.temp_edit.document())
        temp_layout.addWidget(self.temp_edit)
        self.json_tabs.addTab(self.temp_page, "Временный конфиг")
        self.json_tabs.setCurrentWidget(self.temp_page)
        right_layout.addWidget(self.json_tabs, 1)

        self.preview_label = QLabel()
        self.preview_label.setFont(self.temp_edit.font())
        self.preview_label.setWordWrap(True)
        self.preview_label.setVisible(False)
        right_layout.addWidget(self.preview_label)

        self.notice_label = QLabel()
        self.notice_label.setStyleSheet(f"color: {theme.muted_css()};")
        self.notice_label.setWordWrap(True)
        self.notice_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        right_layout.addWidget(self.notice_label)

        splitter.addWidget(right)
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([360, 620])
        layout.addWidget(splitter, 1)

        bottom = QHBoxLayout()
        bottom.setSpacing(6)
        self.dirty_label = QLabel("")
        self.dirty_label.setStyleSheet(f"color: {theme.muted_css()};")
        self.dirty_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        bottom.addWidget(self.dirty_label, 1)
        self.discard_button = QPushButton("Отменить изменения")
        self.discard_button.clicked.connect(self.discard)
        bottom.addWidget(self.discard_button)
        self.save_button = QPushButton("Сохранить в конфиг")
        self.save_button.setToolTip("Записать временный конфиг в реальный opencode.json(c)")
        self.save_button.clicked.connect(self.save)
        bottom.addWidget(self.save_button)
        layout.addLayout(bottom)
        self._update_dirty_state()

    def _make_json_edit(self) -> QPlainTextEdit:
        edit = QPlainTextEdit()
        edit.setReadOnly(True)
        edit.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        edit.setTabStopDistance(28)
        json_font = QFont("Consolas")
        json_font.setStyleHint(QFont.StyleHint.Monospace)
        json_font.setPointSize(9)
        edit.setFont(json_font)
        return edit

    def _add_section(self, title: str) -> None:
        label = QLabel(title)
        font = QFont(self.font())
        font.setBold(True)
        label.setFont(font)
        label.setContentsMargins(0, 6, 0, 1)
        self.form.addRow(label)

    def _add_field(self, spec: FieldSpec) -> None:
        if spec.kind == "readonly":
            editor: QWidget = QLabel("—")
            editor.setStyleSheet(f"color: {theme.muted_css()};")
            editor.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            self.form.addRow(spec.label + ":", editor)
            self._widgets[spec.key] = editor
            self._specs[spec.key] = spec
            return

        if spec.kind in ("text", "int", "float", "modalities", "json"):
            editor = QLineEdit()
            editor.setPlaceholderText(spec.placeholder)
            editor.textEdited.connect(lambda _text, item=spec: self._schedule(item))
            editor.editingFinished.connect(self._flush)
        elif spec.kind == "secret":
            editor = QLineEdit()
            editor.setEchoMode(QLineEdit.EchoMode.Password)
            editor.setPlaceholderText(spec.placeholder)
            editor.textEdited.connect(lambda _text, item=spec: self._schedule(item))
            editor.editingFinished.connect(self._flush)
        elif spec.kind in ("bool", "enum", "pin"):
            editor = NoWheelComboBox()
            if spec.kind == "bool":
                editor.addItem("—", None)
                editor.addItem("да", True)
                editor.addItem("нет", False)
            elif spec.kind == "enum":
                editor.addItem("—", None)
                for choice in spec.choices:
                    editor.addItem(choice, choice)
            else:
                editor.addItem("—", None)
            editor.currentIndexChanged.connect(lambda _index, item=spec: self._schedule(item))
        else:
            editor = QLineEdit()

        editor.setToolTip(
            f"{spec.label} · {'.'.join(spec.path)}"
            + ("\nНеобязательное: пустое поле не пишется в JSON." if spec.optional else "")
        )
        editor.installEventFilter(self)
        self._widgets[spec.key] = editor
        self._specs[spec.key] = spec
        self._widget_specs[editor] = spec

        if spec.site:
            row = QWidget()
            row_layout = QHBoxLayout(row)
            row_layout.setContentsMargins(0, 0, 0, 0)
            row_layout.setSpacing(3)
            row_layout.addWidget(editor, 1)
            reset = QToolButton()
            reset.setText("↺")
            reset.setToolTip(RESET_TIP)
            reset.setAutoRaise(True)
            reset.clicked.connect(lambda _checked=False, item=spec: self._reset_field(item))
            row_layout.addWidget(reset)
            self._reset_buttons[spec.key] = reset
            self.form.addRow(spec.label + ":", row)
        else:
            self.form.addRow(spec.label + ":", editor)

    def _add_page_url_row(self) -> None:
        self.page_url_edit = QLineEdit()
        self.page_url_edit.setReadOnly(True)
        self.page_url_edit.setPlaceholderText("определяется по baseURL и ID модели")
        self.page_url_edit.setToolTip(
            "Страница модели на routerai.ru — собирается из baseURL и ID модели"
        )
        self.page_url_button = QToolButton()
        self.page_url_button.setText("↗")
        self.page_url_button.setToolTip("Открыть страницу модели в браузере")
        self.page_url_button.clicked.connect(self._open_page_url)
        row = QWidget()
        row_layout = QHBoxLayout(row)
        row_layout.setContentsMargins(0, 0, 0, 0)
        row_layout.setSpacing(3)
        row_layout.addWidget(self.page_url_edit, 1)
        row_layout.addWidget(self.page_url_button)
        self.form.addRow("Ссылка:", row)

    def _open_page_url(self) -> None:
        url = self.page_url_edit.text().strip()
        if url:
            QDesktopServices.openUrl(QUrl(url))

    # --------------------------------------------------------------- данные

    def _config_path(self) -> Path:
        path = opencode.real_config_path(self.config.opencode_config_path, home=self.home)
        if self.home is not None and not path.exists():
            # в тестах/портативном режиме опираемся на явный путь
            explicit = Path(self.config.opencode_config_path).expanduser()
            if self.config.opencode_config_path and explicit.exists():
                return explicit
        return path

    def reload(self) -> None:
        self._save_timer.stop()
        self._pending = None
        self.doc = opencode.Document.load(self._config_path())
        self.providers = copy.deepcopy(self.doc.providers)
        self.config.opencode_config_path = str(self.doc.path)
        self._dirty = False
        self._conflict = False
        self._refresh_texts()
        selectable = self._config_model_keys()
        if self._model_key not in selectable:
            self._model_key = selectable[0] if selectable else ""
        self._snapshot = self.store.latest(self._model_key) if self._model_key else None
        self._rebuild_model_menu()
        self._fill_form()
        self._update_dirty_state()

    def activate(self) -> None:
        """Вкладку открыли: принять изменения файла и дозагрузить данные сайта."""
        self._check_disk_changes()
        self._maybe_request_site()

    def _check_disk_changes(self) -> None:
        """Следить за mtime реального конфига и перестраиваться по нему."""
        path = self._config_path()
        exists_now = path.exists()
        changed = self.doc.exists != exists_now
        if not changed and exists_now:
            changed = self.doc.changed_on_disk()
        if not changed:
            return
        if self._dirty or self._pending is not None or self._editing_temp:
            if not self._conflict:
                self._conflict = True
                self._set_notice(
                    "реальный конфиг изменился. Нажмите «Перечитать», чтобы принять "
                    "его, или сохраните свои правки.",
                    error=True,
                )
            return
        self.reload()
        self._set_notice("реальный конфиг изменился — данные перечитаны")
        self.config_changed.emit()

    def set_context(self, model_key: str, snapshot: Snapshot | None = None, force: bool = False) -> None:
        if snapshot is not None and snapshot.model_key == self._model_key:
            self._sync_snapshot(snapshot)
            return
        if not model_key:
            return
        if force or model_key != self._model_key:
            self.select_model_key(model_key, snapshot)

    def _sync_snapshot(self, snapshot: Snapshot, update_costs: bool = False) -> None:
        self._snapshot = snapshot
        self._update_pin_choices()
        entry = self._find_entry()
        model = entry[1] if entry else None
        mode = self._infer_cost_mode(model)
        if mode == "program" and update_costs:
            self._apply_program_costs(highlight=False)
        else:
            self._set_cost_mode(mode, apply=False)

    def update_snapshot(self, snapshot: Snapshot | None) -> None:
        if snapshot is None or snapshot.model_key != self._model_key:
            return
        self._sync_snapshot(snapshot)

    def set_site_snapshot(self, snapshot: Snapshot) -> None:
        if snapshot.model_key != self._model_key:
            return
        self._sync_snapshot(snapshot, update_costs=True)
        self._set_notice("данные с сайта загружены")

    def set_models(
        self,
        entries: list[tuple[str, str, str]],
        current_url: str | None,
        chosen_url: str | None,
    ) -> None:
        self._entries = list(entries)
        self._current_url = current_url
        self._chosen_url = chosen_url
        self._rebuild_model_menu()

    @staticmethod
    def _is_routerai_provider(provider: dict) -> bool:
        return opencode.is_routerai_provider(provider)

    def _config_model_keys(self, providers: dict | None = None) -> list[str]:
        """Только модели routerai: остальные видны лишь в реальном конфиге."""
        source = self.providers if providers is None else providers
        keys: list[str] = []
        for provider_id, provider in source.items():
            if not isinstance(provider, dict):
                continue
            if provider_id != "routerai" and not self._is_routerai_provider(provider):
                continue
            for model_id in opencode.provider_models(provider):
                keys.append(f"{provider_id}:{model_id}")
        return keys

    def _model_name(self, model_key: str) -> str:
        entry = opencode.find_model_entry(self.providers, model_key)
        if entry is None:
            return model_key
        model_id = model_key.split(":", 1)[-1]
        model = entry[1]
        return str(model.get("name") or model_id)

    def _display_title(self) -> str:
        if self._model_key:
            return self._model_name(self._model_key)
        return "Нет модели"

    def _rebuild_model_menu(self) -> None:
        menu = QMenu(self)
        config_keys = self._config_model_keys()
        if config_keys:
            menu.addSection("Из конфига OpenCode")
            for key in config_keys:
                mark = "✓  " if key == self._model_key else "     "
                action = menu.addAction(mark + self._model_name(key))
                action.setData(("config", key))
                action.setToolTip(key)
                action.triggered.connect(
                    lambda _checked=False, value=key: self._open_config_model(value)
                )
        self.model_button.setMenu(menu)
        title = self._display_title()
        shown = title if len(title) <= 30 else title[:29] + "…"
        self.model_button.setText(f"{shown}  ▾")
        tooltip = f"Выбрать модель\nСейчас: {title}"
        if self._model_key:
            tooltip += f"\n{self._model_key}"
        self.model_button.setToolTip(tooltip)

    def _open_config_model(self, model_key: str) -> None:
        self.select_model_key(model_key)

    def select_model_key(self, model_key: str, snapshot: Snapshot | None = None) -> None:
        self._flush()
        found = opencode.find_model_entry(self.providers, model_key)
        if found is not None:
            provider_id, _model = found
            provider = self.providers.get(provider_id)
            if not isinstance(provider, dict):
                return
            if provider_id != "routerai" and not self._is_routerai_provider(provider):
                # модели не-routerai видны только в реальном конфиге
                return
        if model_key == self._model_key and snapshot is None:
            return
        self._model_key = model_key
        if snapshot is not None and snapshot.model_key != model_key:
            snapshot = None
        self._snapshot = snapshot if snapshot is not None else self.store.latest(model_key)
        self._fill_form()
        self._rebuild_model_menu()
        if self._provider_id and self._model_id:
            self._highlight_path(("providers", self._provider_id, "models", self._model_id))
        self._maybe_request_site()

    def _find_entry(self) -> tuple[str, dict] | None:
        if not self._model_key:
            return None
        return opencode.find_model_entry(self.providers, self._model_key)

    def _current_provider(self) -> dict | None:
        entry = self._find_entry()
        if entry is None:
            return None
        provider = self.providers.get(entry[0])
        return provider if isinstance(provider, dict) else None

    def _fill_form(self) -> None:
        self._loading = True
        try:
            entry = self._find_entry()
            model = entry[1] if entry else None
            provider = self.providers.get(entry[0]) if entry else None
            if not isinstance(provider, dict):
                provider = None
            self._provider_id = entry[0] if entry else None
            self._model_id = None
            if provider is not None and model is not None:
                for key, value in opencode.provider_models(provider).items():
                    if value is model:
                        self._model_id = key
                        break
            for spec in ALL_FIELDS:
                widget = self._widgets[spec.key]
                value = None
                if spec.target == "provider" and provider is not None:
                    value = _get(provider, spec.path)
                elif spec.target == "model" and model is not None:
                    value = _get(model, spec.path)
                self._set_widget(spec, widget, value)
            self._update_pin_choices()
            url = self._url_for_model(self._model_key) if self._model_key else None
            self.page_url_edit.setText(url or "")
            self.page_url_edit.setCursorPosition(0)
            self.page_url_edit.setToolTip(
                url or "Ссылка строится только для моделей routerai.ru"
            )
            self.page_url_button.setEnabled(bool(url))
            self._set_cost_mode(self._infer_cost_mode(model), apply=False)
            self._update_state(model)
            if model is None:
                self._set_notice("Модели нет в конфиге — выберите другую или нажмите «+».")
            else:
                self._set_notice("")
        finally:
            self._loading = False

    def _set_widget(self, spec: FieldSpec, widget: QWidget, value) -> None:
        if spec.kind == "readonly":
            widget.setText(self._model_id or "—")
            widget.setToolTip(self._model_key)
            return
        if isinstance(widget, QLineEdit):
            if spec.kind == "modalities":
                text = ", ".join(str(item) for item in value) if isinstance(value, list) else ""
            elif spec.kind == "json":
                text = json.dumps(value, ensure_ascii=False) if value is not None else ""
            else:
                text = _fmt_number(value) if spec.kind in ("int", "float") else ("" if value is None else str(value))
            widget.setText(text)
            return
        if isinstance(widget, QComboBox):
            widget.blockSignals(True)
            try:
                if spec.kind in ("bool", "enum"):
                    index = widget.findData(value) if value is not None else 0
                else:
                    index = 0
                    if isinstance(value, list) and value:
                        wanted = str(value[0])
                        index = widget.findData(wanted)
                        if index < 0:
                            widget.addItem(wanted, wanted)
                            index = widget.count() - 1
                widget.setCurrentIndex(index if index >= 0 else 0)
            finally:
                widget.blockSignals(False)

    def _update_pin_choices(self) -> None:
        widget = self._widgets.get("pin")
        if not isinstance(widget, QComboBox):
            return
        entry = self._find_entry()
        model = entry[1] if entry else {}
        pins = opencode.model_pin(model)
        snapshot_quotes = self._snapshot.quotes if self._snapshot else []
        labels = [quote.provider for quote in snapshot_quotes]
        duplicate = {name for name in labels if labels.count(name) > 1}
        options: list[tuple[str, str]] = []
        for quote in snapshot_quotes:
            tag = quote.provider_tag or opencode.slug(quote.provider)
            label = (
                f"{quote.provider} · {tag.split('/', 1)[1]}"
                if quote.provider in duplicate and "/" in tag
                else quote.provider
            )
            options.append((tag, label))
        known = {tag for tag, _label in options}
        for pin in pins:
            if pin not in known:
                options.append((pin, pin))
        widget.blockSignals(True)
        try:
            current = widget.currentData()
            widget.clear()
            widget.addItem("-", None)
            for tag, label in options:
                widget.addItem(label, tag)
            index = widget.findData(current) if current else -1
            if index < 0 and pins:
                index = widget.findData(pins[0])
            widget.setCurrentIndex(index if index >= 0 else 0)
        finally:
            widget.blockSignals(False)

    def _update_state(self, model: dict | None) -> None:
        if self.doc.error:
            self.state_label.setStyleSheet(f"color: {theme.danger().name()};")
            self.state_label.setText(f"⚠ {self.doc.path.name}: {self.doc.error}")
            self.state_label.setToolTip(self.doc.error)
            return
        self.state_label.setStyleSheet(f"color: {theme.muted_css()};")
        if model is None:
            text = f"{self.doc.path.name} · модели нет в конфиге"
        else:
            text = f"{self.doc.path.name} · {self._provider_id}/{self._model_id}"
        self.state_label.setText(text)
        self.state_label.setToolTip(str(self.doc.path))
        self.path_label.setText(str(self.doc.path))
        self.path_label.setToolTip(str(self.doc.path))

    # --------------------------------------------------------------- цены

    def _current_pin(self) -> str | None:
        widget = self._widgets.get("pin")
        if isinstance(widget, QComboBox):
            value = widget.currentData()
            if value:
                return str(value)
        return self.config.selected_provider(self._model_key) or None

    def _program_cost(self) -> dict:
        if self._snapshot is None:
            return {}
        defaults = opencode_fill.site_defaults(self._snapshot, self._current_pin())
        return defaults.get("cost") or {}

    @staticmethod
    def _same_costs(first: dict, second: dict) -> bool:
        if not first or not second:
            return False
        keys = set(first) | set(second)
        for key in keys:
            try:
                if abs(float(first.get(key, 0)) - float(second.get(key, 0))) > 1e-9:
                    return False
            except (TypeError, ValueError):
                return False
        return True

    def _infer_cost_mode(self, model: dict | None) -> str:
        if model is None or self._snapshot is None:
            return "manual"
        current = opencode.model_cost(model)
        program = self._program_cost()
        return "program" if self._same_costs(current, program) else "manual"

    def _set_cost_mode(self, mode: str, apply: bool = False) -> None:
        self._cost_mode = mode
        self.cost_program_button.blockSignals(True)
        self.cost_manual_button.blockSignals(True)
        self.cost_program_button.setChecked(mode == "program")
        self.cost_manual_button.setChecked(mode == "manual")
        self.cost_program_button.blockSignals(False)
        self.cost_manual_button.blockSignals(False)
        for spec in COST_FIELDS:
            widget = self._widgets.get(spec.key)
            if isinstance(widget, QLineEdit):
                widget.setReadOnly(mode == "program")
        if apply and mode == "program":
            self._apply_program_costs()

    def _apply_program_costs(self, highlight: bool = True) -> None:
        if self._snapshot is None:
            self._set_notice("Нет данных с сайта — цены из программы недоступны.", error=True)
            self._set_cost_mode("manual", apply=False)
            return
        costs = self._program_cost()
        if not costs:
            self._set_notice("Для этой модели программа не рассчитала цены.", error=True)
            self._set_cost_mode("manual", apply=False)
            return
        entry = self._find_entry()
        if entry is None:
            return
        providers = copy.deepcopy(self.providers)
        found = opencode.find_model_entry(providers, self._model_key)
        if found is None:
            return
        model = found[1]
        same = self._same_costs(opencode.model_cost(model), costs)
        model["cost"] = dict(costs)
        self.providers = providers
        self._loading = True
        try:
            for spec in COST_FIELDS:
                self._set_widget(spec, self._widgets[spec.key], _get(model, spec.path))
        finally:
            self._loading = False
        self._set_cost_mode("program", apply=False)
        if not same:
            self._after_change(
                ("providers", self._provider_id or "", "models", self._model_id or "", "cost")
                if self._provider_id and self._model_id
                else (),
                highlight,
            )
        self._set_notice("цены подставлены из программы")

    # --------------------------------------------------------------- правки

    def _schedule(self, spec: FieldSpec) -> None:
        if self._loading or spec.kind == "readonly":
            return
        self._pending = spec
        self._save_timer.start()

    def _flush(self) -> None:
        if self._save_timer.isActive():
            self._save_timer.stop()
        spec = self._pending
        self._pending = None
        if spec is not None:
            self._apply(spec, highlight=True)

    def _read_widget(self, spec: FieldSpec) -> tuple[object, bool]:
        widget = self._widgets[spec.key]
        if isinstance(widget, QLineEdit):
            text = widget.text().strip()
            if spec.kind == "int":
                if not text:
                    return None, False
                value = _parse_int(text)
                return (value, True) if value and value > 0 else (None, False)
            if spec.kind == "float":
                if not text:
                    return None, False
                value = _parse_float(text)
                return (value, True) if value and value > 0 else (None, False)
            if spec.kind == "modalities":
                items = [part.strip() for part in text.replace(";", ",").split(",")]
                items = [part for part in items if part]
                return (items, True) if items else (None, False)
            if spec.kind == "json":
                if not text:
                    return None, False
                return json.loads(text), True
            return (text, True) if text else (None, False)
        if isinstance(widget, QComboBox):
            value = widget.currentData()
            if spec.kind == "pin":
                return ([str(value)], True) if value else (None, False)
            return (value, True) if value is not None else (None, False)
        return None, False

    def _apply(self, spec: FieldSpec, highlight: bool) -> None:
        if self._loading:
            return
        entry = self._find_entry()
        if entry is None:
            self._set_notice("Сначала добавьте модель в конфиг.", error=True)
            return
        try:
            value, present = self._read_widget(spec)
        except (ValueError, json.JSONDecodeError) as exc:
            self._set_notice(f"{spec.label}: {exc}", error=True)
            return

        providers = copy.deepcopy(self.providers)
        found = opencode.find_model_entry(providers, self._model_key)
        if found is None:
            self._set_notice("Модель исчезла из конфига — перечитайте файл.", error=True)
            return
        provider_id, model = found
        provider = providers.get(provider_id) if isinstance(providers.get(provider_id), dict) else None
        target = model if spec.target == "model" else provider
        if target is None:
            self._set_notice("Провайдер не найден в конфиге.", error=True)
            return
        if present:
            _set(target, spec.path, value)
        else:
            _delete(target, spec.path)

        # при смене провайдера цены «из программы» пересчитываются сразу
        if spec.key == "pin" and self._cost_mode == "program" and self._snapshot is not None:
            defaults = opencode_fill.site_defaults(self._snapshot, self._current_pin())
            costs = defaults.get("cost") or {}
            if costs:
                model["cost"] = dict(costs)
            else:
                model.pop("cost", None)

        self.providers = providers
        self._after_change(self._full_path(spec), highlight)
        if spec.key == "name":
            self._rebuild_model_menu()
        if spec.key in COST_KEYS or spec.key == "pin":
            self._set_cost_mode(self._infer_cost_mode(model), apply=False)
        if spec.kind == "int" or spec.kind == "float" or spec.kind == "modalities" or spec.key == "pin":
            self._set_notice(f"{spec.label}: изменение в временном конфиге")
        else:
            self._set_notice(f"{spec.label}: изменение в временном конфиге")

    def _full_path(self, spec: FieldSpec) -> tuple[str, ...]:
        if self._provider_id is None or self._model_id is None:
            return ()
        if spec.target == "provider":
            return ("providers", self._provider_id) + spec.path
        return ("providers", self._provider_id, "models", self._model_id) + spec.path

    def _after_change(self, path: tuple[str, ...], highlight: bool) -> None:
        self._dirty = True
        self._refresh_temp_text()
        self._update_dirty_state()
        if highlight and path:
            self._highlight_path(path)

    def _refresh_real_text(self) -> None:
        self.real_edit.setPlainText(self.doc.text)
        self.real_highlighter.rehighlight()

    def _refresh_temp_text(self) -> None:
        try:
            text = opencode.render_providers_text(self.doc, self.providers)
        except (OSError, ValueError) as exc:
            self._set_notice(f"Не удалось собрать временный конфиг: {exc}", error=True)
            return
        self.temp_edit.setPlainText(text)
        self.temp_highlighter.rehighlight()
        self._highlight = None
        self.temp_edit.setExtraSelections([])
        self.preview_label.setVisible(False)

    def _refresh_texts(self) -> None:
        self._refresh_real_text()
        self._refresh_temp_text()

    def _highlight_path(self, path: tuple[str, ...]) -> None:
        if not path:
            return
        self.json_tabs.setCurrentWidget(self.temp_page)
        text = self.temp_edit.toPlainText()
        found = opencode.path_line_range(text, list(path))
        while found is None and len(path) > 1:
            path = path[:-1]
            found = opencode.path_line_range(text, list(path))
        if found is None:
            return
        start, end = found
        cursor = QTextCursor(self.temp_edit.document())
        cursor.setPosition(start)
        cursor.setPosition(end, QTextCursor.MoveMode.KeepAnchor)
        selection = QTextEdit.ExtraSelection()
        selection.cursor = cursor
        selection.format.setBackground(self._highlight_color())
        selection.format.setProperty(QTextFormat.Property.FullWidthSelection, True)
        self._highlight = selection
        self.temp_edit.setExtraSelections([selection])
        caret = QTextCursor(self.temp_edit.document())
        caret.setPosition(start)
        self.temp_edit.setTextCursor(caret)
        self.temp_edit.centerCursor()

    @staticmethod
    def _highlight_color() -> QColor:
        color = theme.success()
        color.setAlpha(70)
        return color

    # ------------------------------------------------------------ предпросмотр

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:  # noqa: N802
        spec = self._widget_specs.get(obj) if isinstance(obj, QWidget) else None
        if spec is not None:
            if event.type() == QEvent.Type.FocusIn:
                self._preview(spec)
            elif event.type() == QEvent.Type.FocusOut:
                QTimer.singleShot(0, self._hide_preview_if_empty)
        return super().eventFilter(obj, event)

    def _preview(self, spec: FieldSpec) -> None:
        if spec.kind == "readonly":
            return
        try:
            value, present = self._read_widget(spec)
        except (ValueError, json.JSONDecodeError):
            present, value = False, None
        if present:
            self._highlight_path(self._full_path(spec))
            self.preview_label.setVisible(False)
            return
        if not spec.optional:
            self._highlight_path(self._full_path(spec))
            self.preview_label.setVisible(False)
            return
        line = preview_line(spec, preview_value(spec))
        self.preview_label.setText(f"будет добавлено:   {line}")
        self.preview_label.setStyleSheet(
            f"background: {self._highlight_color().name()};"
            f" color: {theme.text().name()};"
            " padding: 3px 6px; border-radius: 3px;"
        )
        self.preview_label.setVisible(True)

    def _hide_preview_if_empty(self) -> None:
        widget = QApplication.focusWidget()
        spec = self._widget_specs.get(widget) if isinstance(widget, QWidget) else None
        if spec is not None and spec.optional:
            try:
                _value, present = self._read_widget(spec)
            except (ValueError, json.JSONDecodeError):
                present = False
            if not present:
                return
        self.preview_label.setVisible(False)

    # ----------------------------------------------------------- сброс с сайта

    def _site_defaults(self) -> dict | None:
        if self._snapshot is None:
            self._set_notice("Нет данных с сайта для этой модели.", error=True)
            return None
        return opencode_fill.site_defaults(self._snapshot, self._current_pin())

    def _default_for(self, spec: FieldSpec, defaults: dict):
        if spec.cost:
            return (defaults.get("cost") or {}).get(spec.path[-1])
        if spec.key in defaults:
            return defaults[spec.key]
        return None

    def _reset_field(self, spec: FieldSpec) -> None:
        defaults = self._site_defaults()
        if defaults is None:
            return
        value = self._default_for(spec, defaults)
        if value in (None, "", []):
            self._set_notice(f"{spec.label}: сайт не дал значение для сброса.", error=True)
            return
        self._loading = True
        try:
            self._set_widget(spec, self._widgets[spec.key], value)
        finally:
            self._loading = False
        self._apply(spec, highlight=True)
        self._set_notice(f"{spec.label}: сброшено на значение с сайта")

    # ------------------------------------------------------------- JSON-правка

    def _toggle_edit(self, checked: bool) -> None:
        self._editing_temp = checked
        self.temp_edit.setReadOnly(not checked)
        self.apply_json_button.setVisible(checked)
        self.json_tabs.setCurrentWidget(self.temp_page)
        if not checked:
            self._refresh_temp_text()
            self._set_notice("")
        else:
            self._set_notice("Правка временного конфига: изменения реального файла не затрагиваются.")
        self._update_dirty_state()

    def _apply_temp_json(self) -> bool:
        text = self.temp_edit.toPlainText()
        try:
            data = opencode.parse_jsonc(text)
            providers = data.get(opencode.PROVIDERS_KEY)
            if not isinstance(providers, dict):
                raise ValueError("в JSON нет объекта providers")
        except (ValueError, json.JSONDecodeError) as exc:
            self._set_notice(f"Правка не принята: {exc}", error=True)
            QMessageBox.warning(self, "Правка не принята", str(exc))
            return False
        self.providers = copy.deepcopy(providers)
        self._dirty = True
        self._editing_temp = False
        self.edit_button.setChecked(False)
        self._refresh_temp_text()
        self._fill_form()
        self._rebuild_model_menu()
        self._update_dirty_state()
        self._highlight_path(("providers", self._provider_id or "", "models", self._model_id or ""))
        self._set_notice("правка принята во временный конфиг")
        return True

    def _open_in_editor(self) -> None:
        path = self.doc.path
        if not path.exists():
            self._set_notice("Файла ещё нет — он появится после сохранения.", error=True)
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))

    # --------------------------------------------------------------- сохранение

    def _update_dirty_state(self) -> None:
        if self._editing_temp:
            self.dirty_label.setText("● правка временного конфига")
            self.dirty_label.setStyleSheet(f"color: {theme.danger().name()};")
        elif self._dirty:
            self.dirty_label.setText("● временный конфиг отличается от реального")
            self.dirty_label.setStyleSheet(f"color: {theme.danger().name()};")
        else:
            self.dirty_label.setText("временный и реальный конфиг совпадают")
            self.dirty_label.setStyleSheet(f"color: {theme.muted_css()};")
        self.save_button.setEnabled(self._dirty or self._editing_temp)
        self.discard_button.setEnabled(self._dirty or self._editing_temp)

    def save(self) -> None:
        self._flush()
        if self._editing_temp and not self._apply_temp_json():
            return
        if not self._dirty:
            return
        if self.doc.error:
            self._set_notice(self.doc.error, error=True)
            return
        providers = copy.deepcopy(self.providers)
        try:
            saved = self.doc.save(
                {key: opencode.clean_provider(item) for key, item in providers.items()}
            )
        except (OSError, ValueError) as exc:
            self._set_notice(f"Не удалось сохранить: {exc}", error=True)
            self.log(f"OpenCode: не удалось сохранить конфиг: {exc}")
            return
        self.doc = saved
        self.providers = copy.deepcopy(saved.providers)
        self._dirty = False
        self._conflict = False
        self._refresh_texts()
        self._fill_form()
        self._rebuild_model_menu()
        self._update_dirty_state()
        self._set_notice(f"сохранено в {saved.path.name}")
        self.log(f"OpenCode: конфиг сохранён в {saved.path}")
        self.saved.emit(self._model_key)

    def discard(self) -> None:
        self._save_timer.stop()
        self._pending = None
        self._editing_temp = False
        if self.edit_button.isChecked():
            self.edit_button.setChecked(False)
        self.doc = opencode.Document.load(self._config_path())
        self.providers = copy.deepcopy(self.doc.providers)
        self._dirty = False
        self._conflict = False
        self._refresh_texts()
        selectable = self._config_model_keys()
        if self._model_key not in selectable:
            self._model_key = selectable[0] if selectable else ""
        self._snapshot = self.store.latest(self._model_key) if self._model_key else None
        self._fill_form()
        self._rebuild_model_menu()
        self._update_dirty_state()
        self._set_notice("изменения отменены")

    # --------------------------------------------------------------- новая модель

    def _open_add_dialog(self) -> None:
        dialog = AddModelDialog(self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        self.add_requested.emit(dialog.url())

    def add_model(self) -> None:
        """Открыть добавление модели (кнопка «+» в любом интерфейсе)."""
        self._open_add_dialog()

    def select_model_by_url(self, url: str) -> bool:
        """Выбрать модель конфига по её странице routerai."""
        for key in self._config_model_keys():
            if self._url_for_model(key) == url:
                self.select_model_key(key)
                return True
        return False

    def create_from_snapshot(self, snapshot: Snapshot) -> bool:
        """Добавить модель во временный конфиг по разобранной странице."""
        if self._editing_temp and not self._apply_temp_json():
            return False
        if self.doc.error:
            self._set_notice(self.doc.error, error=True)
            return False
        providers = copy.deepcopy(self.providers)
        pin = self.config.selected_provider(snapshot.model_key)
        if not pin and snapshot.model_key == self._model_key:
            pin = self._current_pin()
        provider_id, model_id, _model = opencode_fill.ensure_model(providers, snapshot, pin)
        key = f"{provider_id}:{model_id}"
        self._stage(
            providers,
            key,
            f"модель добавлена во временный конфиг: {key} — нажмите «Сохранить в конфиг»",
        )
        self.log(f"OpenCode: модель {key} добавлена во временный конфиг")
        return True

    def delete_current_model(self) -> None:
        entry = self._find_entry()
        if entry is None or not self._model_key:
            return
        if self._editing_temp and not self._apply_temp_json():
            return
        deleted_key = self._model_key
        model_id = self._model_id or deleted_key.split(":", 1)[-1]
        answer = QMessageBox.question(
            self,
            "Удалить модель",
            f"Удалить «{model_id}» из временного конфига?\n"
            "Реальный файл изменится только после «Сохранить в конфиг».",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        self._flush()
        providers = copy.deepcopy(self.providers)
        found = opencode.find_model_entry(providers, deleted_key)
        if found is None:
            return
        pid, _model = found
        provider = providers.get(pid)
        if not isinstance(provider, dict):
            return
        models = opencode.provider_models(provider)
        models.pop(model_id, None)
        if not models:
            provider.pop("models", None)
        remaining = []
        for next_key in self._config_model_keys(providers):
            if next_key != deleted_key:
                remaining.append(next_key)
        select_key = remaining[0] if remaining else ""
        self._stage(
            providers,
            select_key,
            "модель удалена из временного конфига — нажмите «Сохранить в конфиг»",
        )
        self.log(f"OpenCode: модель {deleted_key} удалена из временного конфига")

    def _stage(self, providers: dict, select_key: str, message: str = "") -> None:
        """Положить изменения только во временный конфиг, не трогая файл."""
        self.providers = providers
        self._model_key = select_key
        self._snapshot = self.store.latest(select_key) if select_key else None
        self._dirty = True
        self._refresh_temp_text()
        self._fill_form()
        self._rebuild_model_menu()
        self._update_dirty_state()
        if select_key:
            self._highlight_path(
                ("providers", self._provider_id or "", "models", self._model_id or "")
            )
        if select_key and self._snapshot is None:
            self._maybe_request_site()
        if message:
            self._set_notice(message)


    def _maybe_request_site(self) -> None:
        if self._snapshot is not None or not self._model_key:
            return
        if self._model_key in self._requested_sites:
            return
        url = self._url_for_model(self._model_key)
        if not url:
            return
        self._requested_sites.add(self._model_key)
        self._set_notice("загружаю данные с сайта для сброса и автозаполнения…")
        self.site_requested.emit(url, self._model_key)

    def clear_site_request(self, model_key: str) -> None:
        self._requested_sites.discard(model_key)

    def _url_for_model(self, model_key: str) -> str | None:
        parts = _model_key_parts(model_key)
        if parts is None:
            return None
        provider_id, model_id = parts
        provider = self.providers.get(provider_id)
        if not isinstance(provider, dict):
            return None
        if provider_id != "routerai" and not self._is_routerai_provider(provider):
            return None
        return f"https://routerai.ru/models/{model_id}"

    def set_notice(self, text: str, error: bool = False) -> None:
        self._set_notice(text, error=error)

    def _set_notice(self, text: str, error: bool = False) -> None:
        if hasattr(self, "notice_label"):
            self.notice_label.setText(text)
            self.notice_label.setStyleSheet(
                f"color: {theme.danger().name() if error else theme.muted_css()};"
            )

    def apply_theme(self) -> None:
        theme.invalidate()
        muted = f"color: {theme.muted_css()};"
        for label in (self.state_label, self.path_label, self.notice_label):
            label.setStyleSheet(muted)
        self.real_highlighter.apply_theme()
        self.temp_highlighter.apply_theme()
        self._update_dirty_state()
        if self.preview_label.isVisible():
            self.preview_label.setStyleSheet(
                f"background: {self._highlight_color().name()};"
                f" color: {theme.text().name()};"
                " padding: 3px 6px; border-radius: 3px;"
            )
