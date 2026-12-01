"""Панель «Стоимость»: условия сессии, сценарии и формула с числами."""

from __future__ import annotations

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import QFont
from PyQt6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from ..estimate import SCENARIOS, Estimate, Workload, fmt_int, fmt_money, fmt_num, formula_lines
from ..models import ProviderQuote
from . import theme


class ScenarioCard(QFrame):
    """Карточка одного сценария: цена за 1M, лучший провайдер, стоимость сессии."""

    clicked = pyqtSignal(str)

    def __init__(self, key: str, title: str, note: str, parent=None):
        super().__init__(parent)
        self.key = key
        self.setObjectName("scenarioCard")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip(note)
        self.setMinimumWidth(170)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 8, 12, 10)
        layout.setSpacing(2)

        self.caption = QLabel(title)
        self.price = QLabel("—")
        price_font = QFont()
        price_font.setPointSizeF(price_font.pointSizeF() + 4)
        price_font.setBold(True)
        self.price.setFont(price_font)
        self.provider = QLabel("")
        self.provider.setWordWrap(True)
        self.session = QLabel("")

        layout.addWidget(self.caption)
        layout.addWidget(self.price)
        layout.addWidget(self.provider)
        layout.addWidget(self.session)

        self._selected = False
        self.apply_theme()

    def apply_theme(self) -> None:
        self.caption.setStyleSheet(f"color: {theme.muted_css()};")
        self.session.setStyleSheet(f"color: {theme.muted_css()};")
        self._paint_border()

    def _paint_border(self) -> None:
        color = theme.accent().name() if self._selected else theme.border().name()
        width = 2 if self._selected else 1
        self.setStyleSheet(
            f"#scenarioCard {{ border: {width}px solid {color}; border-radius: 6px; }}"
        )

    def set_selected(self, selected: bool) -> None:
        self._selected = selected
        self._paint_border()

    def set_result(self, item: Estimate | None) -> None:
        if item is None:
            self.price.setText("—")
            self.provider.setText("нет данных")
            self.session.setText("")
            return
        self.price.setText(f"{fmt_num(item.cost_per_million)} ₽/M")
        self.provider.setText(item.provider)
        self.session.setText(
            f"сессия ≈ {fmt_money(item.session_cost)} · {fmt_int(item.requests)} запр."
        )

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit(self.key)
        super().mouseReleaseEvent(event)


class CostPanel(QWidget):
    changed = pyqtSignal()
    scenario_changed = pyqtSignal(str)
    pull_requested = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._selected = "normal"

        layout = QVBoxLayout(self)
        layout.setContentsMargins(6, 6, 6, 6)
        layout.setSpacing(6)

        controls = QHBoxLayout()
        controls.setSpacing(6)

        self.context_spin = self._spin(1_000, 20_000_000, 1000)
        self.context_spin.setToolTip("Предел контекста C — до него заполняется контекст")
        controls.addWidget(QLabel("Контекст, ток.:"))
        controls.addWidget(self.context_spin)

        self.output_spin = self._spin(50, 2_000_000, 500)
        self.output_spin.setToolTip(
            "Средняя длина ответа O — на столько растёт контекст за шаг.\n"
            "По реальным запросам: медиана ~330, среднее ~720, p90 ~1 650 токенов.\n"
            "Лимит выхода модели (например, 64 000) — это максимум, а не среднее."
        )
        controls.addWidget(QLabel("Ответ, ток.:"))
        controls.addWidget(self.output_spin)

        self.cycles_spin = self._spin(1, 50, 1)
        self.cycles_spin.setToolTip("Сколько раз контекст заполняется заново после компактизации")
        controls.addWidget(QLabel("Циклов:"))
        controls.addWidget(self.cycles_spin)

        self.keep_spin = self._spin(0, 50, 5, " %")
        self.keep_spin.setToolTip(
            "Сколько контекста остаётся после компактизации.\n"
            "По реальным данным — около 15 % (разброс 7–42 %)."
        )
        controls.addWidget(QLabel("Остаток:"))
        controls.addWidget(self.keep_spin)

        self.pull_button = QPushButton("Из конфига")
        self.pull_button.setToolTip(
            "Взять контекст из limit модели в конфиге OpenCode\n"
            "(за вычетом резерва на ответ), а если модели там нет —\n"
            "из характеристик страницы.\n"
            "Средний ответ берётся типичный (1 024 токена): лимит ответа — это максимум."
        )
        self.pull_button.clicked.connect(self.pull_requested.emit)
        controls.addWidget(self.pull_button)
        controls.addStretch(1)

        self.hint = QLabel("")
        self.hint.setWordWrap(False)
        controls.addWidget(self.hint)
        layout.addLayout(controls)

        cards = QHBoxLayout()
        cards.setSpacing(8)
        self.cards: dict[str, ScenarioCard] = {}
        for scenario in SCENARIOS:
            card = ScenarioCard(scenario.key, scenario.title, scenario.note)
            card.clicked.connect(self.select_scenario)
            self.cards[scenario.key] = card
            cards.addWidget(card, 1)
        layout.addLayout(cards)

        self.formula = QPlainTextEdit()
        self.formula.setReadOnly(True)
        self.formula.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        font = QFont("Consolas")
        font.setStyleHint(QFont.StyleHint.Monospace)
        font.setPointSize(9)
        self.formula.setFont(font)
        self.formula.setMinimumHeight(120)
        layout.addWidget(self.formula, 1)

        for spin in (self.context_spin, self.output_spin, self.cycles_spin, self.keep_spin):
            spin.valueChanged.connect(self._on_changed)
        self.select_scenario(self._selected)

        self.apply_theme()

    @staticmethod
    def _spin(minimum: int, maximum: int, step: int, suffix: str = "") -> QSpinBox:
        spin = QSpinBox()
        spin.setRange(minimum, maximum)
        spin.setSingleStep(step)
        spin.setSuffix(suffix)
        spin.setKeyboardTracking(False)
        spin.setMinimumWidth(140)
        return spin

    # ------------------------------------------------------------------ api

    def apply_theme(self) -> None:
        theme.invalidate()
        self.hint.setStyleSheet(f"color: {theme.muted_css()};")
        for card in self.cards.values():
            card.apply_theme()

    def workload(self) -> Workload:
        return Workload(
            context=self.context_spin.value(),
            output=self.output_spin.value(),
            cycles=self.cycles_spin.value(),
            keep=self.keep_spin.value() / 100,
        )

    def set_workload(self, workload: Workload) -> None:
        for spin, value in (
            (self.context_spin, workload.context),
            (self.output_spin, workload.output),
            (self.cycles_spin, workload.cycles),
            (self.keep_spin, round(workload.keep * 100)),
        ):
            spin.blockSignals(True)
            spin.setValue(int(value))
            spin.blockSignals(False)

    def scenario_key(self) -> str:
        return self._selected

    def select_scenario(self, key: str) -> None:
        if key not in self.cards:
            key = "normal"
        self._selected = key
        for card_key, card in self.cards.items():
            card.set_selected(card_key == key)
        self.scenario_changed.emit(key)

    def set_results(self, results: dict[str, tuple[Estimate, ProviderQuote] | None]) -> None:
        for key, card in self.cards.items():
            pair = results.get(key)
            card.set_result(pair[0] if pair else None)
        self._render_formula(results.get(self._selected))

    def set_hint(self, text: str) -> None:
        self.hint.setText(text)
        self.hint.setToolTip(text)

    def _render_formula(self, pair: tuple[Estimate, ProviderQuote] | None) -> None:
        if pair is None:
            self.formula.setPlainText(
                "Недостаточно данных: нужен хотя бы один провайдер с ценами "
                "и валидные длина контекста и ответа."
            )
            return
        item, quote = pair
        self.formula.setPlainText("\n".join(formula_lines(item, quote)))
        self.formula.verticalScrollBar().setValue(0)

    def _on_changed(self) -> None:
        self.changed.emit()
