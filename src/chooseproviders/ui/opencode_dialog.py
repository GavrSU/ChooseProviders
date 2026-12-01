"""Редактор секции `providers` в конфиге OpenCode."""

from __future__ import annotations

import copy
import json
import re
from contextlib import contextmanager
from pathlib import Path

from PyQt6.QtCore import Qt, QUrl
from PyQt6.QtGui import QDesktopServices, QFont, QGuiApplication
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from .. import opencode
from ..config import AppConfig
from ..estimate import SCENARIO_BY_KEY, Workload, best, parse_size
from ..models import fmt_age
from ..store import Store
from . import theme

PACKAGES = [
    "@opencode/ai/providers/openai-compatible",
    "@opencode/ai/providers/openai-compatible/responses",
    "@opencode/ai/providers/openai",
    "@opencode/ai/providers/openai/chat",
    "@opencode/ai/providers/openai/responses",
    "@opencode/ai/providers/anthropic",
    "@opencode/ai/providers/anthropic-compatible",
    "@opencode/ai/providers/google",
    "@opencode/ai/providers/google-vertex",
    "@opencode/ai/providers/azure",
    "@opencode/ai/providers/amazon-bedrock",
    "@opencode/ai/providers/openrouter",
    "@opencode/ai/providers/xai",
    "aisdk:@ai-sdk/openai-compatible",
]

PROVIDER_ID_RE = re.compile(r"^[A-Za-z0-9._-]+$")

MODEL_COLUMNS = [
    "ID модели",
    "Название",
    "Контекст",
    "Выход",
    "Вход ₽",
    "Выход ₽",
    "Кэш ₽",
    "Привязка",
]
COL_ID, COL_NAME, COL_CONTEXT, COL_OUTPUT = 0, 1, 2, 3
COL_COST_IN, COL_COST_OUT, COL_COST_CACHE, COL_PIN = 4, 5, 6, 7


def _slug(text: str) -> str:
    return opencode.slug(text)


def _parse_number(text: str) -> float | None:
    cleaned = text.replace("\u00a0", "").replace(" ", "").replace(",", ".").strip()
    if not cleaned:
        return None
    try:
        return float(cleaned)
    except ValueError:
        return None


def _fmt_number(value: float | int | None) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return f"{value:g}" if isinstance(value, float) else str(value)


class OpencodeDialog(QDialog):
    """Провайдеры OpenCode: список слева, форма справа."""

    def __init__(self, config: AppConfig, store: Store, parent=None):
        super().__init__(parent)
        self.setWindowTitle("OpenCode · провайдеры")
        self.resize(1120, 760)
        self.setMinimumSize(920, 600)

        self.config = config
        self.store = store
        self.doc = opencode.Document(path=Path("opencode.jsonc"), exists=False)
        self.providers: dict[str, dict] = {}
        self.saved = False

        self._current: str | None = None
        self._filling = 0
        self._dirty = False
        self._advanced_dirty = False
        self._suspended = False
        self._force_close = False
        self._model_rows: list[list] = []

        self._build_ui()
        self._apply_theme()
        app = QGuiApplication.instance()
        if app is not None:
            app.paletteChanged.connect(self._apply_theme)

        path = opencode.find_config(self.config.opencode_config_path)
        self._load_document(path)

    # ------------------------------------------------------------------ ui

    @contextmanager
    def _loading(self):
        """Временная тишина: сигналы изменения полей не должны менять модель."""
        self._filling += 1
        try:
            yield
        finally:
            self._filling -= 1

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(8)

        header = QHBoxLayout()
        self.path_label = QLabel("Конфиг:")
        header.addWidget(self.path_label)
        self.path_edit = QLineEdit()
        self.path_edit.setToolTip("Путь к opencode.jsonc / opencode.json — можно вписать вручную и нажать Enter")
        self.path_edit.returnPressed.connect(self._on_path_entered)
        header.addWidget(self.path_edit, 1)
        self.file_button = QPushButton("Файл…")
        self.file_button.setToolTip("Выбрать другой файл конфига")
        self.file_button.clicked.connect(self._pick_file)
        header.addWidget(self.file_button)
        self.reload_button = QPushButton("Перечитать")
        self.reload_button.clicked.connect(self._reload)
        header.addWidget(self.reload_button)
        self.open_button = QPushButton("Открыть")
        self.open_button.setToolTip("Открыть файл в редакторе по умолчанию")
        self.open_button.clicked.connect(self._open_in_editor)
        header.addWidget(self.open_button)
        layout.addLayout(header)

        self.state_label = QLabel()
        self.state_label.setWordWrap(True)
        layout.addWidget(self.state_label)

        splitter = QSplitter(Qt.Orientation.Horizontal)

        left = QWidget()
        left_layout = QVBoxLayout(left)
        left_layout.setContentsMargins(0, 0, 8, 0)
        left_layout.setSpacing(6)
        self.list_caption = QLabel("Провайдеры")
        left_layout.addWidget(self.list_caption)
        self.provider_list = QListWidget()
        self.provider_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.provider_list.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.provider_list.currentItemChanged.connect(self._on_provider_selected)
        left_layout.addWidget(self.provider_list, 1)

        list_buttons = QHBoxLayout()
        self.add_provider_button = QToolButton()
        self.add_provider_button.setText("+")
        self.add_provider_button.setToolTip("Добавить провайдера")
        self.add_provider_button.clicked.connect(self._add_provider)
        self.remove_provider_button = QToolButton()
        self.remove_provider_button.setText("−")
        self.remove_provider_button.setToolTip("Удалить провайдера")
        self.remove_provider_button.clicked.connect(self._remove_provider)
        self.duplicate_button = QToolButton()
        self.duplicate_button.setText("⧉")
        self.duplicate_button.setToolTip("Дублировать")
        self.duplicate_button.clicked.connect(self._duplicate_provider)
        for button in (self.add_provider_button, self.remove_provider_button, self.duplicate_button):
            list_buttons.addWidget(button)
        list_buttons.addStretch(1)
        left_layout.addLayout(list_buttons)

        right = QWidget()
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.setSpacing(8)

        self.tabs = QTabWidget()

        main_tab = QWidget()
        main_layout = QVBoxLayout(main_tab)
        main_layout.setContentsMargins(10, 10, 10, 10)
        main_layout.setSpacing(8)

        form = QFormLayout()
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)

        self.id_edit = QLineEdit()
        self.id_edit.setPlaceholderText("routerai")
        self.id_edit.setToolTip("ID провайдера — используется в ссылках вида provider/model")
        self.id_edit.editingFinished.connect(self._on_id_edited)
        form.addRow("ID:", self.id_edit)

        self.name_edit = QLineEdit()
        self.name_edit.setPlaceholderText("RouterAI")
        self.name_edit.textEdited.connect(lambda text: self._set_field("name", text))
        form.addRow("Название:", self.name_edit)

        self.package_combo = QComboBox()
        self.package_combo.setEditable(True)
        self.package_combo.addItems(PACKAGES)
        self.package_combo.currentTextChanged.connect(
            lambda text: self._set_field("package", text)
        )
        form.addRow("Пакет:", self.package_combo)

        self.base_url_edit = QLineEdit()
        self.base_url_edit.setPlaceholderText("https://routerai.ru/api/v1")
        self.base_url_edit.textEdited.connect(
            lambda text: self._set_setting("baseURL", text)
        )
        form.addRow("baseURL:", self.base_url_edit)

        key_row = QHBoxLayout()
        key_row.setSpacing(6)
        self.api_key_edit = QLineEdit()
        self.api_key_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.api_key_edit.setPlaceholderText("{env:ROUTERAI_API_KEY} или ключ")
        self.api_key_edit.textEdited.connect(lambda text: self._set_setting("apiKey", text))
        key_row.addWidget(self.api_key_edit, 1)
        self.reveal_button = QToolButton()
        self.reveal_button.setText("показать")
        self.reveal_button.setCheckable(True)
        self.reveal_button.setToolTip("Показать/скрыть ключ")
        self.reveal_button.toggled.connect(self._toggle_key_visibility)
        key_row.addWidget(self.reveal_button)
        form.addRow("apiKey:", key_row)

        main_layout.addLayout(form)

        line = QFrame()
        line.setFrameShape(QFrame.Shape.HLine)
        line.setFrameShadow(QFrame.Shadow.Sunken)
        main_layout.addWidget(line)

        models_header = QHBoxLayout()
        self.models_caption = QLabel("Модели")
        models_header.addWidget(self.models_caption)
        models_header.addStretch(1)
        self.prices_button = QPushButton("Цены из базы")
        self.prices_button.setToolTip(
            "Подставить вход/выход/кэш из последнего замера.\n"
            "Если модель привязана через body.provider.only — берётся этот провайдер, "
            "иначе лучший по стоимости сессии (≈97 % кэша), а не по самой дешёвой входной цене."
        )
        self.prices_button.clicked.connect(self._fill_costs_from_db)
        models_header.addWidget(self.prices_button)
        self.add_model_button = QPushButton("+ модель")
        self.add_model_button.clicked.connect(self._add_model)
        models_header.addWidget(self.add_model_button)
        self.remove_model_button = QPushButton("−")
        self.remove_model_button.setToolTip("Удалить выбранные модели")
        self.remove_model_button.clicked.connect(self._remove_models)
        models_header.addWidget(self.remove_model_button)
        main_layout.addLayout(models_header)

        self.model_table = QTableWidget(0, len(MODEL_COLUMNS))
        self.model_table.setHorizontalHeaderLabels(MODEL_COLUMNS)
        self.model_table.verticalHeader().setVisible(False)
        self.model_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.model_table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.model_table.setAlternatingRowColors(True)
        self.model_table.setWordWrap(False)
        self.model_table.itemChanged.connect(self._on_model_item_changed)
        header_view = self.model_table.horizontalHeader()
        header_view.setSectionResizeMode(COL_ID, QHeaderView.ResizeMode.Stretch)
        header_view.setSectionResizeMode(COL_NAME, QHeaderView.ResizeMode.ResizeToContents)
        for column in (COL_CONTEXT, COL_OUTPUT, COL_COST_IN, COL_COST_OUT, COL_COST_CACHE):
            header_view.setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
        header_view.setSectionResizeMode(COL_PIN, QHeaderView.ResizeMode.ResizeToContents)
        main_layout.addWidget(self.model_table, 1)

        self.models_hint = QLabel(
            "Цены в таблице — в ₽ за 1M токенов, как на routerai. Поле cost в OpenCode "
            "по документации задаётся в USD за 1M: если у вас нет плагина с валютой, "
            "проверьте единицы перед сохранением. «Привязка» — это body.provider.only "
            "из конфига; меняется в «Дополнительно»."
        )
        self.models_hint.setWordWrap(True)
        main_layout.addWidget(self.models_hint)

        self.tabs.addTab(main_tab, "Основное")

        advanced_tab = QWidget()
        advanced_layout = QVBoxLayout(advanced_tab)
        advanced_layout.setContentsMargins(10, 10, 10, 10)
        advanced_layout.setSpacing(8)

        advanced_hint = QLabel(
            "Полный JSON провайдера — для того, что меняется редко: env, headers, body, "
            "capabilities, варианты моделей и прочее. Всё, что не выведено в «Основное», "
            "задаётся здесь."
        )
        advanced_hint.setWordWrap(True)
        advanced_layout.addWidget(advanced_hint)

        self.advanced_edit = QPlainTextEdit()
        self.advanced_edit.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.advanced_edit.setTabStopDistance(28)
        advanced_font = QFont("Consolas")
        advanced_font.setStyleHint(QFont.StyleHint.Monospace)
        advanced_font.setPointSize(10)
        self.advanced_edit.setFont(advanced_font)
        self.advanced_edit.textChanged.connect(self._on_advanced_edited)
        advanced_layout.addWidget(self.advanced_edit, 1)

        advanced_buttons = QHBoxLayout()
        self.advanced_state = QLabel("")
        advanced_buttons.addWidget(self.advanced_state, 1)
        self.apply_advanced_button = QPushButton("Применить")
        self.apply_advanced_button.clicked.connect(lambda: self._apply_advanced(verbose=True))
        advanced_buttons.addWidget(self.apply_advanced_button)
        advanced_layout.addLayout(advanced_buttons)

        self.tabs.addTab(advanced_tab, "Дополнительно")

        right_layout.addWidget(self.tabs, 1)
        splitter.addWidget(left)
        splitter.addWidget(right)
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([250, 850])
        layout.addWidget(splitter, 1)

        self.status = QLabel("")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)

        self.buttons = QDialogButtonBox()
        self.save_button = self.buttons.addButton(
            "Сохранить", QDialogButtonBox.ButtonRole.AcceptRole
        )
        self.save_button.setDefault(False)
        self.save_button.setAutoDefault(False)
        self.close_button = self.buttons.addButton(
            "Закрыть", QDialogButtonBox.ButtonRole.RejectRole
        )
        self.buttons.accepted.connect(self._save)
        self.buttons.rejected.connect(self.reject)
        layout.addWidget(self.buttons)

    def _apply_theme(self, *_args) -> None:
        theme.invalidate()
        muted = f"color: {theme.muted_css()};"
        for label in (
            self.path_label,
            self.list_caption,
            self.models_caption,
            self.models_hint,
        ):
            label.setStyleSheet(muted)
        self._update_state()
        self._set_status(self._status_text, self._status_error)

    # --------------------------------------------------------------- документ

    def _load_document(self, path: Path) -> None:
        previous = self._current
        self.doc = opencode.Document.load(Path(path))
        self.providers = copy.deepcopy(self.doc.providers)
        self._dirty = False
        self._advanced_dirty = False
        self.path_edit.setText(str(self.doc.path))
        self.path_edit.setCursorPosition(0)
        self.config.opencode_config_path = str(self.doc.path)
        self._update_state()
        self._refresh_list(select=previous)

    def _update_state(self) -> None:
        if self.doc.error:
            self.state_label.setStyleSheet(f"color: {theme.danger().name()};")
            self.state_label.setText(f"⚠ {self.doc.path.name}: {self.doc.error}")
            self._set_status(self.doc.error, error=True)
            self.save_button.setEnabled(False)
            return

        self.state_label.setStyleSheet(f"color: {theme.muted_css()};")
        self.save_button.setEnabled(True)
        if not self.doc.exists:
            text = (
                f"{self.doc.path.name} · файла ещё нет, создам при сохранении · "
                f"провайдеров: {len(self.providers)}"
            )
        else:
            fmt = "jsonc" if self.doc.is_jsonc else "json"
            text = f"{self.doc.path.name} · {fmt} · провайдеров: {len(self.providers)}"
        if self._dirty:
            text += " · есть несохранённые изменения"
        self.state_label.setText(text)

    def _pick_file(self) -> None:
        start = str(self.doc.path)
        dialog = QFileDialog(
            self,
            "Конфиг OpenCode",
            start,
            "Конфиг OpenCode (*.jsonc *.json);;Все файлы (*)",
        )
        dialog.setFileMode(QFileDialog.FileMode.AnyFile)
        dialog.setAcceptMode(QFileDialog.AcceptMode.AcceptOpen)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        selected = dialog.selectedFiles()
        if not selected:
            return
        if not self._confirm_discard():
            return
        self._load_document(Path(selected[0]))

    def _on_path_entered(self) -> None:
        text = self.path_edit.text().strip()
        if not text or Path(text) == self.doc.path:
            return
        if not self._confirm_discard():
            self.path_edit.setText(str(self.doc.path))
            return
        self._load_document(Path(text))

    def _reload(self) -> None:
        if not self._confirm_discard():
            return
        self._load_document(self.doc.path)

    def _open_in_editor(self) -> None:
        if not self.doc.path.exists():
            self._set_status("Файла ещё нет — сначала сохраните конфиг", error=True)
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.doc.path)))

    # -------------------------------------------------------------- провайдеры

    def _refresh_list(self, select: str | None = None) -> None:
        self.provider_list.blockSignals(True)
        self.provider_list.clear()
        for key, provider in self.providers.items():
            name = provider.get("name") if isinstance(provider, dict) else None
            count = len(opencode.provider_models(provider))
            label = f"{name} · {key}" if name and name != key else (name or key)
            item = QListWidgetItem(label)
            item.setToolTip(f"{key} · {count} {self._plural(count)}")
            item.setData(Qt.ItemDataRole.UserRole, key)
            if isinstance(provider, dict) and provider.get("disabled") is True:
                item.setForeground(theme.muted())
            self.provider_list.addItem(item)
        self.provider_list.blockSignals(False)

        if select is None or not self._select(select):
            if self.provider_list.count():
                self.provider_list.setCurrentRow(0)
            else:
                self._current = None
                self._clear_form()
        self._update_state()

    @staticmethod
    def _plural(count: int) -> str:
        if count % 10 == 1 and count % 100 != 11:
            return "модель"
        if 2 <= count % 10 <= 4 and not 12 <= count % 100 <= 14:
            return "модели"
        return "моделей"

    def _select(self, key: str) -> bool:
        for index in range(self.provider_list.count()):
            item = self.provider_list.item(index)
            if item.data(Qt.ItemDataRole.UserRole) == key:
                self.provider_list.setCurrentItem(item)
                return True
        return False

    def _current_provider(self) -> dict | None:
        if not self._current:
            return None
        provider = self.providers.get(self._current)
        if not isinstance(provider, dict):
            provider = {}
            self.providers[self._current] = provider
        return provider

    def _on_provider_selected(self, current: QListWidgetItem | None, _previous=None) -> None:
        if current is None or self._suspended:
            return
        if self._advanced_dirty and not self._apply_advanced(verbose=False):
            QMessageBox.warning(
                self,
                "Дополнительно",
                "В JSON провайдера ошибка — исправьте его, прежде чем переключаться.",
            )
            self._suspended = True
            try:
                self._select(self._current or "")
            finally:
                self._suspended = False
            return
        key = current.data(Qt.ItemDataRole.UserRole)
        self._current = key
        self._load_form()

    def _load_form(self) -> None:
        provider = self._current_provider()
        if provider is None:
            self._clear_form()
            return
        with self._loading():
            settings = opencode.provider_settings(provider)
            self.id_edit.setText(self._current or "")
            self.name_edit.setText(str(provider.get("name") or ""))
            package = str(provider.get("package") or "")
            self.package_combo.setCurrentText(package)
            self.base_url_edit.setText(str(settings.get("baseURL") or ""))
            self.api_key_edit.setText(str(settings.get("apiKey") or ""))
            self._fill_models(opencode.provider_models(provider))
        self._enable_form()
        self._advanced_dirty = False
        self._refresh_advanced_text()

    def _clear_form(self) -> None:
        with self._loading():
            self.id_edit.clear()
            self.name_edit.clear()
            self.package_combo.setCurrentText("")
            self.base_url_edit.clear()
            self.api_key_edit.clear()
            self._fill_models({})
            self.advanced_edit.clear()
        for widget in (
            self.id_edit,
            self.name_edit,
            self.package_combo,
            self.base_url_edit,
            self.api_key_edit,
            self.model_table,
            self.prices_button,
            self.add_model_button,
            self.remove_model_button,
            self.apply_advanced_button,
        ):
            widget.setEnabled(False)

    def _enable_form(self) -> None:
        for widget in (
            self.id_edit,
            self.name_edit,
            self.package_combo,
            self.base_url_edit,
            self.api_key_edit,
            self.model_table,
            self.prices_button,
            self.add_model_button,
            self.remove_model_button,
            self.apply_advanced_button,
        ):
            widget.setEnabled(True)

    def _mark_dirty(self) -> None:
        self._dirty = True
        self._update_state()

    # ------------------------------------------------------------- поля формы

    def _set_field(self, name: str, text: str) -> None:
        if self._filling or not self._current:
            return
        provider = self._current_provider()
        if provider is None:
            return
        value = text.strip()
        if value:
            provider[name] = value
        else:
            provider.pop(name, None)
        self._after_form_change()

    def _set_setting(self, name: str, text: str) -> None:
        if self._filling or not self._current:
            return
        provider = self._current_provider()
        if provider is None:
            return
        settings = provider.get("settings")
        if not isinstance(settings, dict):
            settings = {}
        value = text.strip()
        if value:
            settings[name] = value
        else:
            settings.pop(name, None)
        if settings:
            provider["settings"] = settings
        else:
            provider.pop("settings", None)
        self._after_form_change()

    def _after_form_change(self) -> None:
        self._mark_dirty()
        self._refresh_advanced_text()
        self._refresh_current_list_item()

    def _refresh_current_list_item(self) -> None:
        item = self.provider_list.currentItem()
        provider = self._current_provider()
        if item is None or provider is None:
            return
        name = provider.get("name")
        key = self._current or ""
        label = f"{name} · {key}" if name and name != key else (name or key)
        item.setText(label)

    def _on_id_edited(self) -> None:
        if self._filling or not self._current:
            return
        new_key = self.id_edit.text().strip()
        old_key = self._current
        if new_key == old_key:
            return
        if self._advanced_dirty and not self._apply_advanced(verbose=False):
            QMessageBox.warning(
                self,
                "ID провайдера",
                "Сначала исправьте JSON в «Дополнительно».",
            )
            self.id_edit.setText(old_key)
            return
        if not new_key or not PROVIDER_ID_RE.match(new_key):
            QMessageBox.warning(
                self,
                "ID провайдера",
                "ID может содержать только латиницу, цифры, точку, дефис и подчёркивание.",
            )
            self.id_edit.setText(old_key)
            return
        if new_key in self.providers:
            QMessageBox.warning(self, "ID провайдера", f"Провайдер «{new_key}» уже есть.")
            self.id_edit.setText(old_key)
            return
        renamed: dict[str, dict] = {}
        for key, value in self.providers.items():
            renamed[new_key if key == old_key else key] = value
        self.providers = renamed
        self._current = new_key
        self._mark_dirty()
        self._refresh_list(select=new_key)

    def _toggle_key_visibility(self, visible: bool) -> None:
        self.api_key_edit.setEchoMode(
            QLineEdit.EchoMode.Normal if visible else QLineEdit.EchoMode.Password
        )
        self.reveal_button.setText("скрыть" if visible else "показать")

    # ---------------------------------------------------------------- модели

    def _fill_models(self, models: dict) -> None:
        with self._loading():
            self.model_table.setRowCount(0)
            self._model_rows = []
            for key, model in models.items():
                if not isinstance(model, dict):
                    model = {}
                self._append_model_row(key, model)

    def _append_model_row(self, key: str, model: dict) -> None:
        row = self.model_table.rowCount()
        self.model_table.insertRow(row)
        self._model_rows.append([key, model])
        self._set_row_values(row, key, model)

    def _set_row_values(self, row: int, key: str, model: dict) -> None:
        values = [
            key,
            str(model.get("name") or ""),
            _fmt_number(opencode.limit_value(model, "context")),
            _fmt_number(opencode.limit_value(model, "output")),
            _fmt_number(opencode.cost_value(model, "input")),
            _fmt_number(opencode.cost_value(model, "output")),
            _fmt_number(opencode.cost_value(model, "cache_read")),
            ", ".join(opencode.model_pin(model)),
        ]
        for column, text in enumerate(values):
            item = QTableWidgetItem(text)
            if column in (COL_CONTEXT, COL_OUTPUT, COL_COST_IN, COL_COST_OUT, COL_COST_CACHE):
                item.setTextAlignment(
                    int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                )
            if column == COL_PIN:
                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
            self.model_table.setItem(row, column, item)

    def _sync_models(self) -> None:
        provider = self._current_provider()
        if provider is None:
            return
        models: dict[str, dict] = {}
        for key, model in self._model_rows:
            if key:
                models[key] = model
        if models:
            provider["models"] = models
        else:
            provider.pop("models", None)

    def _on_model_item_changed(self, item: QTableWidgetItem) -> None:
        if self._filling:
            return
        row, column = item.row(), item.column()
        if row >= len(self._model_rows):
            return
        entry = self._model_rows[row]
        key, model = entry[0], entry[1]
        text = item.text().strip()

        if column == COL_ID:
            if not text:
                self._revert_cell(item, key)
                return
            if any(
                other_key == text
                for index, (other_key, _) in enumerate(self._model_rows)
                if index != row
            ):
                QMessageBox.warning(self, "Модель", f"Модель «{text}» уже есть у провайдера.")
                self._revert_cell(item, key)
                return
            entry[0] = text
        elif column == COL_NAME:
            if text:
                model["name"] = text
            else:
                model.pop("name", None)
        elif column in (COL_CONTEXT, COL_OUTPUT):
            value = _parse_number(text)
            if text and value is None:
                self._revert_cell(item, _fmt_number(opencode.limit_value(model, "context" if column == COL_CONTEXT else "output")))
                return
            context = opencode.limit_value(model, "context")
            output = opencode.limit_value(model, "output")
            if column == COL_CONTEXT:
                context = int(value) if value else None
            else:
                output = int(value) if value else None
            opencode.set_limit(model, context, output)
        else:
            field = {COL_COST_IN: "input", COL_COST_OUT: "output", COL_COST_CACHE: "cache_read"}[column]
            value = _parse_number(text)
            if text and value is None:
                self._revert_cell(item, _fmt_number(opencode.cost_value(model, field)))
                return
            opencode.set_cost_field(model, field, value)

        self._sync_models()
        self._mark_dirty()
        self._refresh_advanced_text()
        self._refresh_current_list_item()

    def _revert_cell(self, item: QTableWidgetItem, text: str) -> None:
        with self._loading():
            item.setText(text)

    def _add_model(self) -> None:
        if not self._current:
            return
        existing = {key for key, _ in self._model_rows}
        key = "new-model"
        counter = 2
        while key in existing:
            key = f"new-model-{counter}"
            counter += 1
        with self._loading():
            self._append_model_row(key, {})
        self._sync_models()
        self._mark_dirty()
        self._refresh_advanced_text()
        self._refresh_current_list_item()
        row = self.model_table.rowCount() - 1
        self.model_table.setCurrentCell(row, COL_ID)
        self.model_table.editItem(self.model_table.item(row, COL_ID))

    def _remove_models(self) -> None:
        rows = sorted({index.row() for index in self.model_table.selectedIndexes()}, reverse=True)
        if not rows:
            return
        with self._loading():
            for row in rows:
                self.model_table.removeRow(row)
                del self._model_rows[row]
        self._sync_models()
        self._mark_dirty()
        self._refresh_advanced_text()
        self._refresh_current_list_item()

    # ------------------------------------------------------- цены из базы

    @staticmethod
    def _workload_for_model(model: dict, snapshot) -> Workload | None:
        context = opencode.limit_value(model, "context") or parse_size(snapshot.meta.context_window)
        output = opencode.limit_value(model, "output") or parse_size(snapshot.meta.output_limit)
        if not context:
            return None
        reserve = output or 0
        return Workload(
            context=max(1_000, context - reserve),
            output=min(1_024, output) if output else 1_024,
            cycles=3,
            keep=0.15,
        )

    def _match_quote(self, model_id: str, model: dict):
        candidates = [model_id]
        alias = model.get("modelID")
        if isinstance(alias, str) and alias and alias != model_id:
            candidates.append(alias)
        snapshot = None
        for candidate in candidates:
            snapshot = self.store.latest(f"{self._current}:{candidate}")
            if snapshot is not None:
                break
        if snapshot is None:
            return None

        pins = {_slug(pin) for pin in opencode.model_pin(model)}
        if pins:
            for quote in snapshot.quotes:
                if _slug(quote.provider) in pins:
                    return quote, snapshot

        workload = self._workload_for_model(model, snapshot)
        if workload is not None:
            item = best(snapshot.quotes, workload, SCENARIO_BY_KEY["normal"])
            if item is not None:
                quote = next(
                    (q for q in snapshot.quotes if q.provider == item.provider),
                    None,
                )
                if quote is not None:
                    return quote, snapshot

        cheapest = snapshot.cheapest_input()
        if cheapest is None:
            return None
        return cheapest, snapshot

    def _fill_costs_from_db(self) -> None:
        if not self._current:
            return
        matched = 0
        for row, (key, model) in enumerate(self._model_rows):
            match = self._match_quote(key, model)
            if match is None:
                continue
            quote, snapshot = match
            opencode.set_cost(
                model,
                quote.input_rub,
                quote.output_rub,
                quote.cache_read_rub,
                quote.cache_write_rub,
            )
            pin = ", ".join(opencode.model_pin(model))
            age = f"цена {fmt_age(snapshot.fetched_at)}"
            author = (snapshot.author or "").strip()
            if author:
                who = "этот ПК" if author == self.config.peer_name else author
                age += f" · обновил {who}"
            tooltip = (
                f"{quote.provider} · {age}"
                + (f"\nпривязка: {pin}" if pin else "\nлучший по стоимости сессии (97 % кэша)")
            )
            with self._loading():
                for column, value in (
                    (COL_COST_IN, quote.input_rub),
                    (COL_COST_OUT, quote.output_rub),
                    (COL_COST_CACHE, quote.cache_read_rub),
                ):
                    item = self.model_table.item(row, column)
                    if item is not None:
                        item.setText(_fmt_number(value))
                        item.setToolTip(tooltip)
            matched += 1

        self._sync_models()
        if matched:
            self._mark_dirty()
            self._refresh_advanced_text()
        total = len(self._model_rows)
        if total == 0:
            self._set_status("У провайдера нет моделей")
        elif matched == total:
            self._set_status(f"Цены подставлены для всех моделей ({matched})")
        else:
            self._set_status(
                f"Цены подставлены для {matched} из {total}: остальные модели нет в базе цен"
            )

    # ------------------------------------------------------------ дополнительно

    def _refresh_advanced_text(self) -> None:
        if self._advanced_dirty:
            return
        provider = self._current_provider()
        text = json.dumps(provider, indent=2, ensure_ascii=False) if provider is not None else ""
        with self._loading():
            self.advanced_edit.setPlainText(text)

    def _on_advanced_edited(self) -> None:
        if self._filling:
            return
        self._advanced_dirty = True
        self._update_advanced_state()
        self.tabs.setTabText(1, "Дополнительно *")

    def _update_advanced_state(self) -> None:
        text = self.advanced_edit.toPlainText().strip()
        if not text:
            self._set_advanced_state("пусто — провайдер без полей", ok=False)
            return
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            self._set_advanced_state(f"ошибка JSON: {exc.msg} (строка {exc.lineno})", ok=False)
            return
        if not isinstance(data, dict):
            self._set_advanced_state("нужен объект {...}", ok=False)
            return
        self._set_advanced_state("верный JSON", ok=True)

    def _set_advanced_state(self, text: str, ok: bool) -> None:
        color = theme.success().name() if ok else theme.danger().name()
        self.advanced_state.setStyleSheet(f"color: {color};")
        self.advanced_state.setText(("✓ " if ok else "✕ ") + text)

    def _apply_advanced(self, verbose: bool) -> bool:
        if not self._advanced_dirty:
            if verbose:
                self._set_status("Нет изменений в JSON")
            return True
        if not self._current:
            return False
        text = self.advanced_edit.toPlainText().strip()
        try:
            data = json.loads(text) if text else {}
        except json.JSONDecodeError as exc:
            if verbose:
                QMessageBox.warning(
                    self, "Дополнительно", f"Ошибка JSON: {exc.msg} (строка {exc.lineno})"
                )
            self._update_advanced_state()
            return False
        if not isinstance(data, dict):
            if verbose:
                QMessageBox.warning(self, "Дополнительно", "Нужен объект JSON {...}")
            return False

        self.providers[self._current] = data
        self._advanced_dirty = False
        self.tabs.setTabText(1, "Дополнительно")
        self._load_form()
        self._mark_dirty()
        if verbose:
            self._set_status("Дополнительные поля применены")
        return True

    # ------------------------------------------------------------------ сохранение

    def _validate(self) -> list[str]:
        errors: list[str] = []
        for key, provider in self.providers.items():
            if not PROVIDER_ID_RE.match(key):
                errors.append(f"«{key}»: недопустимый ID провайдера")
            if not isinstance(provider, dict):
                errors.append(f"«{key}»: должен быть объектом")
                continue
            settings = opencode.provider_settings(provider)
            base_url = settings.get("baseURL")
            if base_url and not str(base_url).startswith(("http://", "https://")):
                errors.append(f"«{key}»: baseURL должен начинаться с http:// или https://")
            seen: set[str] = set()
            for model_id in opencode.provider_models(provider):
                if not model_id:
                    errors.append(f"«{key}»: пустой ID модели")
                elif model_id in seen:
                    errors.append(f"«{key}»: модель «{model_id}» повторяется")
                seen.add(model_id)
        return errors

    def _save(self) -> bool:
        if self._advanced_dirty and not self._apply_advanced(verbose=True):
            return False
        errors = self._validate()
        if errors:
            QMessageBox.warning(
                self, "Проверьте конфиг", "\n".join(errors[:10]), QMessageBox.StandardButton.Ok
            )
            return False

        if self.doc.changed_on_disk():
            answer = QMessageBox.question(
                self,
                "Файл изменён",
                "Файл изменился на диске после открытия.\n"
                "Перезаписать его своими данными?\n\n"
                "«No» — перечитать файл и потерять правки в этом окне.",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No | QMessageBox.StandardButton.Cancel,
            )
            if answer == QMessageBox.StandardButton.Cancel:
                return False
            if answer == QMessageBox.StandardButton.No:
                self._load_document(self.doc.path)
                return False

        providers = {key: opencode.clean_provider(value) for key, value in self.providers.items()}
        try:
            self.doc = self.doc.save(providers)
        except (OSError, ValueError) as exc:
            QMessageBox.critical(self, "Не удалось сохранить", str(exc))
            return False

        self.providers = copy.deepcopy(self.doc.providers)
        self._dirty = False
        self._advanced_dirty = False
        self.saved = True
        self._refresh_list(select=self._current)
        self._set_status(f"Сохранено: {self.doc.path}")
        self.config.opencode_config_path = str(self.doc.path)
        self.config.save()
        return True

    # ------------------------------------------------------------------ прочее

    def _confirm_discard(self) -> bool:
        if not self._dirty and not self._advanced_dirty:
            return True
        answer = QMessageBox.question(
            self,
            "Несохранённые изменения",
            "Изменения не сохранены в файл. Продолжить и потерять их?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        return answer == QMessageBox.StandardButton.Yes

    _status_text = ""
    _status_error = False

    def _set_status(self, text: str, error: bool = False) -> None:
        self._status_text = text
        self._status_error = error
        color = theme.danger().name() if error else theme.muted_css()
        self.status.setStyleSheet(f"color: {color};")
        self.status.setText(text)

    def reject(self) -> None:  # noqa: N802
        if not self._confirm_discard():
            return
        self._force_close = True
        super().reject()

    def closeEvent(self, event) -> None:  # noqa: N802
        if self._force_close:
            super().closeEvent(event)
            return
        if not self._confirm_discard():
            event.ignore()
            return
        self._force_close = True
        super().closeEvent(event)

    # ---------------------------------------------------------------- создание

    def _unique_key(self, base: str) -> str:
        key = base
        counter = 2
        while key in self.providers:
            key = f"{base}-{counter}"
            counter += 1
        return key

    def _add_provider(self) -> None:
        if self._advanced_dirty and not self._apply_advanced(verbose=True):
            return
        key = self._unique_key("new-provider")
        self.providers[key] = opencode.new_provider(key)
        self._dirty = True
        self._refresh_list(select=key)
        self.id_edit.setFocus()
        self.id_edit.selectAll()

    def _remove_provider(self) -> None:
        if not self._current:
            return
        answer = QMessageBox.question(
            self,
            "Удалить провайдера",
            f"Удалить «{self._current}» из конфига?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        self.providers.pop(self._current, None)
        self._current = None
        self._dirty = True
        self._refresh_list()

    def _duplicate_provider(self) -> None:
        if not self._current:
            return
        provider = copy.deepcopy(self._current_provider() or {})
        key = self._unique_key(f"{self._current}-copy")
        if provider.get("name"):
            provider["name"] = f"{provider['name']} (копия)"
        self.providers[key] = provider
        self._dirty = True
        self._refresh_list(select=key)
