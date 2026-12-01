"""Многолинейный график с наведением для сравнения провайдеров."""

from __future__ import annotations

from dataclasses import dataclass

from PyQt6.QtCore import QPointF, QRectF, Qt
from PyQt6.QtGui import QColor, QFont, QPainter, QPen
from PyQt6.QtWidgets import QWidget

from . import theme

SERIES_COLORS = (
    "#4f8cff",
    "#ff9f43",
    "#3ccf91",
    "#b277ff",
    "#ff6b81",
    "#2ec5d3",
    "#d4b106",
    "#8d99ae",
)


@dataclass
class Series:
    name: str
    color: QColor
    points: list[tuple[float, float]]
    notes: dict[float, str] | None = None


def _fmt_compact(value: float) -> str:
    if value >= 1_000_000:
        text = f"{value / 1_000_000:.1f}".rstrip("0").rstrip(".")
        return text + "M"
    if value >= 1_000:
        text = f"{value / 1_000:.0f}"
        return text + "K"
    return f"{value:.0f}"


def _fmt_value(value: float) -> str:
    if abs(value) >= 100:
        return f"{value:,.0f}".replace(",", " ")
    return f"{value:,.2f}".replace(",", " ").replace(".", ",")


class LineChart(QWidget):
    """График нескольких серий по общей оси X.

    Наведение мыши рисует пунктирные линии, точки и подпись с точным X и
    значением каждой серии.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self._series: list[Series] = []
        self._title = ""
        self._x_label = "Контекст, токены"
        self._y_label = "₽"
        self._x_name = "Контекст"
        self._y_unit = "₽"
        self._x_min = 0.0
        self._x_max = 1_000_000.0
        self._mark_x: float | None = None
        self._hover_x: float | None = None
        self.setMinimumHeight(240)
        self.setMouseTracking(True)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, False)

    def set_series(
        self,
        series: list[Series],
        title: str = "",
        x_label: str = "Контекст, токены",
        y_label: str = "₽",
        x_max: float = 1_000_000.0,
        x_min: float = 0.0,
        mark_x: float | None = None,
        x_name: str = "Контекст",
        y_unit: str = "₽",
    ) -> None:
        self._series = list(series)
        self._title = title
        self._x_label = x_label
        self._y_label = y_label
        self._x_name = x_name
        self._y_unit = y_unit
        self._x_min = max(0.0, min(float(x_min), float(x_max) - 1.0))
        self._x_max = max(self._x_min + 1.0, x_max)
        self._mark_x = mark_x
        self._hover_x = None
        self.update()

    def clear(self) -> None:
        self._series = []
        self._title = ""
        self._hover_x = None
        self.update()

    # ---------------------------------------------------------------- paint

    def _plot_rect(self) -> QRectF:
        rect = self.rect()
        return QRectF(
            78,
            56,
            max(20.0, rect.width() - 100),
            max(20.0, rect.height() - 98),
        )

    def _bounds(self) -> tuple[float, float]:
        values = [
            value
            for series in self._series
            for _x, value in series.points
            if value == value
        ]
        if not values:
            return 0.0, 1.0
        low, high = min(values), max(values)
        if high - low < 1e-9:
            high = low + max(1.0, abs(low) * 0.1)
            low = max(0.0, low - max(1.0, abs(low) * 0.1))
        span = high - low
        low = max(0.0, low - span * 0.10)
        high += span * 0.10
        return low, high

    def _x_at(self, value: float, plot: QRectF) -> float:
        span = self._x_max - self._x_min
        return plot.left() + plot.width() * min(
            1.0, max(0.0, (value - self._x_min) / span)
        )

    def _y_at(self, value: float, plot: QRectF, low: float, high: float) -> float:
        return plot.bottom() - plot.height() * ((value - low) / (high - low))

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.fillRect(self.rect(), self.palette().base())

        text = theme.chart_text()
        grid = theme.grid()
        small = QFont(painter.font())
        small.setPointSizeF(max(7.5, small.pointSizeF() - 1))
        painter.setFont(small)

        plot = self._plot_rect()
        if not self._series:
            painter.setPen(QPen(text))
            painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "Нет данных для графика")
            return

        low, high = self._bounds()
        painter.setPen(QPen(grid, 1))
        for index in range(5):
            value = low + (high - low) * index / 4
            y = plot.bottom() - plot.height() * index / 4
            painter.drawLine(QPointF(plot.left(), y), QPointF(plot.right(), y))
            painter.setPen(QPen(text))
            painter.drawText(
                QRectF(4, y - 9, 68, 18),
                int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter),
                _fmt_value(value),
            )
            painter.setPen(QPen(grid, 1))

        for index in range(5):
            value = self._x_min + (self._x_max - self._x_min) * index / 4
            x = plot.left() + plot.width() * index / 4
            painter.drawLine(QPointF(x, plot.top()), QPointF(x, plot.bottom()))
            painter.setPen(QPen(text))
            painter.drawText(
                QRectF(x - 40, plot.bottom() + 7, 80, 18),
                int(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop),
                _fmt_compact(value),
            )
            painter.setPen(QPen(grid, 1))

        painter.setPen(QPen(text))
        painter.drawText(
            QRectF(plot.left(), plot.bottom() + 25, plot.width(), 18),
            int(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop),
            self._x_label,
        )
        painter.save()
        painter.translate(10, plot.center().y())
        painter.rotate(-90)
        painter.drawText(
            QRectF(-plot.height() / 2, -8, plot.height(), 16),
            int(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter),
            self._y_label,
        )
        painter.restore()

        if self._title:
            title_font = QFont(painter.font())
            title_font.setBold(True)
            painter.setFont(title_font)
            painter.setPen(QPen(self.palette().text().color()))
            painter.drawText(
                QRectF(plot.left(), 2, plot.width(), 22),
                int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                self._title,
            )
            painter.setFont(small)

        # легенда
        legend_x = plot.left()
        for index, series in enumerate(self._series):
            if not series.points:
                continue
            painter.setPen(QPen(series.color, 2))
            painter.drawLine(QPointF(legend_x, 28), QPointF(legend_x + 16, 28))
            painter.setPen(QPen(text))
            painter.drawText(QPointF(legend_x + 21, 31), series.name)
            legend_x += 32 + painter.fontMetrics().horizontalAdvance(series.name)

        if self._mark_x is not None and self._x_min <= self._mark_x <= self._x_max:
            marker_x = self._x_at(self._mark_x, plot)
            marker_pen = QPen(theme.muted(), 1, Qt.PenStyle.DashLine)
            painter.setPen(marker_pen)
            painter.drawLine(
                QPointF(marker_x, plot.top()), QPointF(marker_x, plot.bottom())
            )
            painter.setPen(QPen(theme.muted()))
            painter.drawText(
                QRectF(marker_x - 50, plot.bottom() + 7, 100, 16),
                int(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop),
                f"конфиг {_fmt_compact(self._mark_x)}",
            )

        for series in self._series:
            if not series.points:
                continue
            painter.setPen(QPen(series.color, 2))
            path = [
                QPointF(self._x_at(x, plot), self._y_at(y, plot, low, high))
                for x, y in series.points
            ]
            if len(path) > 1:
                painter.drawPolyline(path)

        if self._hover_x is not None:
            self._draw_hover(painter, plot, low, high)

    def _draw_hover(self, painter: QPainter, plot: QRectF, low: float, high: float) -> None:
        x_value = min(self._x_max, max(self._x_min, self._hover_x or self._x_min))
        x = self._x_at(x_value, plot)
        dash = QPen(self.palette().text().color(), 1, Qt.PenStyle.DashLine)
        painter.setPen(dash)
        painter.drawLine(QPointF(x, plot.top()), QPointF(x, plot.bottom()))

        rows: list[tuple[QColor, str, float, str]] = []
        nearest_value: float | None = None
        for series in self._series:
            if not series.points:
                continue
            point = min(series.points, key=lambda item: abs(item[0] - x_value))
            if abs(point[0] - x_value) > self._x_max * 0.02:
                continue
            y = self._y_at(point[1], plot, low, high)
            painter.setPen(QPen(series.color, 2))
            painter.setBrush(series.color)
            painter.drawEllipse(QPointF(self._x_at(point[0], plot), y), 4, 4)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            note = series.notes.get(point[0], "") if series.notes else ""
            rows.append((series.color, series.name, point[1], note))
            if nearest_value is None:
                nearest_value = point[1]
                painter.setPen(dash)
                painter.drawLine(QPointF(plot.left(), y), QPointF(plot.right(), y))

        if not rows:
            return
        lines = [f"{self._x_name}: {_fmt_value(x_value)} токенов"]
        for _color, name, value, note in rows:
            line = f"{name}: {_fmt_value(value)} {self._y_unit}".rstrip()
            if note:
                line += f" · {note}"
            lines.append(line)
        text = "\n".join(lines)
        metrics = painter.fontMetrics()
        width = max(metrics.horizontalAdvance(line) for line in lines) + 18
        height = metrics.height() * len(lines) + 12
        box_x = x + 12
        if box_x + width > plot.right():
            box_x = x - width - 12
        box_y = plot.top() + 12
        painter.setPen(QPen(theme.border(), 1))
        painter.setBrush(self.palette().base())
        painter.drawRoundedRect(QRectF(box_x, box_y, width, height), 6, 6)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(self.palette().text().color()))
        for index, line in enumerate(lines):
            painter.drawText(
                QRectF(box_x + 9, box_y + 6 + index * metrics.height(), width - 18, metrics.height()),
                int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                line,
            )

    # ---------------------------------------------------------------- mouse

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        plot = self._plot_rect()
        pos = event.position()
        if plot.contains(pos):
            fraction = min(1.0, max(0.0, (pos.x() - plot.left()) / plot.width()))
            self._hover_x = self._x_min + fraction * (self._x_max - self._x_min)
        else:
            self._hover_x = None
        self.update()

    def leaveEvent(self, event) -> None:  # noqa: N802
        self._hover_x = None
        self.update()
        super().leaveEvent(event)
