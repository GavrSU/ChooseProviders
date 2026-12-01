"""Окно сравнения провайдеров на графиках."""

from __future__ import annotations

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import (
    QCheckBox,
    QDialog,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from ..estimate import (
    FILL_TARGET,
    SCENARIO_BY_KEY,
    Workload,
    estimate,
    fill_events,
    plural_ru,
    target_estimate,
)
from ..models import ProviderQuote, Snapshot
from .line_chart import SERIES_COLORS, LineChart, Series

STEP = 5_000


class GraphWindow(QDialog):
    """Два графика цен и — на ПК — три графика симуляции."""

    def __init__(
        self,
        snapshot: Snapshot,
        workload: Workload,
        selected_provider: str | None = None,
        tab: int = 0,
        parent=None,
    ):
        super().__init__(parent)
        self.snapshot = snapshot
        self.workload = workload
        self._selected_provider = selected_provider
        self._checks: list[tuple[QCheckBox, ProviderQuote]] = []
        self._colors: dict[str, QColor] = {}

        self.setWindowTitle(f"Графики · {snapshot.meta.title}")
        self.resize(1060, 900)
        self._build()
        self._fill_providers()
        self.tabs.setCurrentIndex(max(0, min(tab, self.tabs.count() - 1)))
        self.refresh()

    # ------------------------------------------------------------------ ui

    def _build(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(10, 8, 10, 8)
        outer.setSpacing(8)

        caption = QLabel(
            f"<b>{self.snapshot.meta.title}</b> · лимит "
            f"{self.workload.context:,}".replace(",", " ")
            + f" · выход {self.workload.output:,}".replace(",", " ")
            + f" · keep {self.workload.keep * 100:.0f} %"
        )
        outer.addWidget(caption)

        providers_box = QWidget()
        providers_layout = QVBoxLayout(providers_box)
        providers_layout.setContentsMargins(0, 0, 0, 0)
        providers_layout.setSpacing(2)
        self.providers_widget = QWidget()
        self.providers_layout = QVBoxLayout(self.providers_widget)
        self.providers_layout.setContentsMargins(4, 2, 4, 2)
        self.providers_layout.setSpacing(1)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setMaximumHeight(150)
        scroll.setWidget(self.providers_widget)
        providers_layout.addWidget(scroll)
        buttons = QHBoxLayout()
        all_button = QPushButton("Все")
        all_button.clicked.connect(lambda: self._set_all(True))
        none_button = QPushButton("Ничего")
        none_button.clicked.connect(lambda: self._set_all(False))
        buttons.addWidget(all_button)
        buttons.addWidget(none_button)
        buttons.addStretch(1)
        providers_layout.addLayout(buttons)
        outer.addWidget(providers_box)

        self.tabs = QTabWidget()
        self.tabs.addTab(self._price_tab(), "Цены")
        self.tabs.addTab(self._simulation_tab(), "Симуляция работы")
        outer.addWidget(self.tabs, 1)

    def _price_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(4, 4, 4, 4)
        self.fill_chart = LineChart()
        self.fill_chart.setMinimumHeight(260)
        self.normal_chart = LineChart()
        self.normal_chart.setMinimumHeight(260)
        layout.addWidget(self.fill_chart)
        layout.addWidget(self.normal_chart)
        return page

    def _simulation_tab(self) -> QWidget:
        page = QWidget()
        outer = QVBoxLayout(page)
        outer.setContentsMargins(4, 4, 4, 4)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        inner = QWidget()
        layout = QVBoxLayout(inner)
        layout.setContentsMargins(0, 0, 0, 0)
        self.context_chart = LineChart()
        self.context_chart.setMinimumHeight(240)
        self.volume_chart = LineChart()
        self.volume_chart.setMinimumHeight(240)
        self.cumulative_chart = LineChart()
        self.cumulative_chart.setMinimumHeight(240)
        layout.addWidget(self.context_chart)
        layout.addWidget(self.volume_chart)
        layout.addWidget(self.cumulative_chart)
        scroll.setWidget(inner)
        outer.addWidget(scroll)
        return page

    def _fill_providers(self) -> None:
        scenario = SCENARIO_BY_KEY["normal"]
        pool = [
            quote
            for quote in self.snapshot.quotes
            if quote.input_rub > 0 and quote.output_rub > 0
        ]
        # Тот же порядок, что и в списках моделей: по цене 1M нового контекста.
        ranked = sorted(
            (estimate(quote, self.workload, scenario) for quote in pool),
            key=lambda item: item.fill_per_million,
        )
        by_name = {quote.provider: quote for quote in pool}
        for item in ranked:
            quote = by_name[item.provider]
            check = QCheckBox(quote.provider)
            check.setChecked(
                quote.provider == self._selected_provider
                if self._selected_provider
                else not self._checks
            )
            check.stateChanged.connect(self._on_checks)
            self.providers_layout.addWidget(check)
            self._checks.append((check, quote))
        self.providers_layout.addStretch(1)

    def _set_all(self, value: bool) -> None:
        for check, _quote in self._checks:
            check.blockSignals(True)
            check.setChecked(value)
            check.blockSignals(False)
        self.refresh()

    def _on_checks(self, _state: int) -> None:
        self.refresh()

    def _chosen(self) -> list[ProviderQuote]:
        return [quote for check, quote in self._checks if check.isChecked()]

    def _color(self, name: str, index: int) -> QColor:
        color = self._colors.get(name)
        if color is None:
            color = QColor(SERIES_COLORS[index % len(SERIES_COLORS)])
            self._colors[name] = color
        return color

    # --------------------------------------------------------------- данные

    def _limit_points(self, quote: ProviderQuote) -> list:
        """Точки «цена от лимита контекста»: 5K … 1M."""
        scenario = SCENARIO_BY_KEY["normal"]
        points = []
        for limit in range(STEP, int(FILL_TARGET) + 1, STEP):
            workload = Workload(
                context=limit,
                output=self.workload.output,
                cycles=self.workload.cycles,
                keep=self.workload.keep,
            )
            fill = target_estimate(quote, workload, scenario, float(FILL_TARGET))
            normal = estimate(quote, workload, scenario)
            points.append(
                (
                    limit,
                    fill.fill_per_million,
                    normal.cost_per_million,
                    fill.windows,
                )
            )
        return points

    def _target_points(self, quote: ProviderQuote) -> list:
        """Точки симуляции: накопленный новый контекст 5K … 1M."""
        scenario = SCENARIO_BY_KEY["normal"]
        points = []
        target = STEP
        while target <= FILL_TARGET:
            points.append(
                target_estimate(quote, self.workload, scenario, float(target))
            )
            target += STEP
        return points

    def refresh(self) -> None:
        chosen = self._chosen()
        fill_series: list[Series] = []
        normal_series: list[Series] = []
        volume_series: list[Series] = []
        cumulative_series: list[Series] = []

        for index, quote in enumerate(chosen):
            color = QColor(SERIES_COLORS[index % len(SERIES_COLORS)])
            limits = self._limit_points(quote)
            notes = {
                limit: f"{windows} " + plural_ru(windows, "окно", "окна", "окон")
                for limit, _fill, _normal, windows in limits
            }
            fill_series.append(
                Series(
                    quote.provider,
                    color,
                    [(limit, fill) for limit, fill, _normal, _windows in limits],
                    notes,
                )
            )
            normal_series.append(
                Series(
                    quote.provider,
                    color,
                    [(limit, normal) for limit, _fill, normal, _windows in limits],
                )
            )

            points = self._target_points(quote)
            cumulative_series.append(
                Series(
                    quote.provider,
                    color,
                    [(point.target, point.cost) for point in points],
                )
            )
            increments = []
            previous = 0.0
            for point in points:
                increments.append((point.target, point.cost - previous))
                previous = point.cost
            volume_series.append(Series(quote.provider, color, increments))

        # Заполненность окна от провайдера не зависит — одна линия.
        context_series = [
            Series(
                "Заполненность",
                QColor(SERIES_COLORS[0]),
                [
                    (new_context, context)
                    for new_context, context in fill_events(self.workload)
                    if STEP <= new_context <= FILL_TARGET
                ],
            )
        ]

        self.fill_chart.set_series(
            fill_series,
            "Цена 1M нового контекста от лимита контекста",
            "Лимит контекста, токены",
            "₽ за 1M новых",
            x_min=STEP,
            mark_x=self.workload.context,
            y_unit="₽ за 1M",
        )
        self.normal_chart.set_series(
            normal_series,
            "Нормальная цена от лимита контекста",
            "Лимит контекста, токены",
            "₽ за 1M токенов",
            x_min=STEP,
            mark_x=self.workload.context,
            y_unit="₽ за 1M",
        )
        self.context_chart.set_series(
            context_series,
            "Заполненность контекста",
            "Накопленный новый контекст, токены",
            "Токенов в окне",
            x_min=STEP,
            x_name="Новый контекст",
            y_unit="токенов",
        )
        self.volume_chart.set_series(
            volume_series,
            "Стоимость очередных 5K нового контекста",
            "Накопленный новый контекст, токены",
            "₽ за 5K",
            x_min=STEP,
            x_name="Новый контекст",
            y_unit="₽ за 5K",
        )
        self.cumulative_chart.set_series(
            cumulative_series,
            "Накопленная стоимость",
            "Накопленный новый контекст, токены",
            "₽",
            x_min=STEP,
            x_name="Новый контекст",
            y_unit="₽",
        )
