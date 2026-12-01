from __future__ import annotations

from datetime import datetime

from PyQt6.QtCore import QPointF, QRectF, Qt
from PyQt6.QtGui import QFont, QPainter, QPen
from PyQt6.QtWidgets import QWidget

from . import theme


class PriceChart(QWidget):
    """Простой график истории цен без внешних зависимостей."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._points: list[tuple[datetime, float, float, float | None]] = []
        self._title = ""
        self.setMinimumHeight(180)

    def set_series(
        self, points: list[tuple[datetime, float, float, float | None]], title: str = ""
    ) -> None:
        self._points = points
        self._title = title
        self.update()

    def clear(self) -> None:
        self._points = []
        self._title = ""
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = self.rect()
        painter.fillRect(rect, self.palette().base())

        text_color = theme.chart_text()
        grid_color = theme.grid()
        input_color = theme.chart_input()
        output_color = theme.chart_output()
        cache_color = theme.chart_cache()

        small = QFont(painter.font())
        small.setPointSizeF(max(7.5, small.pointSizeF() - 1))
        painter.setFont(small)

        if not self._points:
            painter.setPen(QPen(text_color))
            painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, "Нет истории цен")
            return

        left, right, top, bottom = 66, 18, 30, 30
        plot = QRectF(
            left,
            top,
            max(10.0, rect.width() - left - right),
            max(10.0, rect.height() - top - bottom),
        )

        values = [p[1] for p in self._points] + [p[2] for p in self._points]
        values += [p[3] for p in self._points if p[3] is not None]
        low, high = min(values), max(values)
        if high - low < 0.01:
            high = low + max(0.5, abs(low) * 0.1)
            low = max(0.0, low - max(0.5, abs(low) * 0.1))
        span = high - low
        low -= span * 0.08
        high += span * 0.08
        if low < 0:
            low = 0.0

        # сетка и подписи по Y
        painter.setPen(QPen(grid_color, 1))
        steps = 4
        for i in range(steps + 1):
            value = low + (high - low) * i / steps
            y = plot.bottom() - plot.height() * i / steps
            painter.drawLine(QPointF(plot.left(), y), QPointF(plot.right(), y))
            painter.setPen(QPen(text_color))
            painter.drawText(
                QRectF(0, y - 9, left - 8, 18),
                int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter),
                f"{value:.2f}".rstrip("0").rstrip("."),
            )
            painter.setPen(QPen(grid_color, 1))

        times = [p[0] for p in self._points]
        t_min, t_max = min(times), max(times)
        t_span = max(1.0, (t_max - t_min).total_seconds())

        def x_at(moment: datetime) -> float:
            if len(self._points) == 1:
                return plot.center().x()
            return plot.left() + plot.width() * ((moment - t_min).total_seconds() / t_span)

        def y_at(value: float) -> float:
            return plot.bottom() - plot.height() * ((value - low) / (high - low))

        # подписи по X
        painter.setPen(QPen(text_color))
        painter.drawText(
            QRectF(plot.left(), plot.bottom() + 6, 120, 18),
            int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
            t_min.strftime("%d.%m %H:%M"),
        )
        painter.drawText(
            QRectF(plot.right() - 120, plot.bottom() + 6, 120, 18),
            int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter),
            t_max.strftime("%d.%m %H:%M"),
        )

        for index, color in ((1, input_color), (2, output_color), (3, cache_color)):
            painter.setPen(QPen(color, 2))
            path = [
                QPointF(x_at(p[0]), y_at(p[index]))
                for p in self._points
                if p[index] is not None
            ]
            if len(path) > 1:
                painter.drawPolyline(path)
            painter.setBrush(color)
            for point in path:
                painter.drawEllipse(point, 3, 3)
            painter.setBrush(Qt.BrushStyle.NoBrush)

        # легенда
        painter.setPen(QPen(input_color, 2))
        painter.drawLine(QPointF(left, 14), QPointF(left + 18, 14))
        painter.setPen(QPen(self.palette().text().color()))
        painter.drawText(QPointF(left + 24, 18), "вход")
        painter.setPen(QPen(output_color, 2))
        painter.drawLine(QPointF(left + 78, 14), QPointF(left + 96, 14))
        painter.setPen(QPen(self.palette().text().color()))
        painter.drawText(QPointF(left + 102, 18), "выход")
        has_cache = any(p[3] is not None for p in self._points)
        if has_cache:
            painter.setPen(QPen(cache_color, 2))
            painter.drawLine(QPointF(left + 164, 14), QPointF(left + 182, 14))
            painter.setPen(QPen(self.palette().text().color()))
            painter.drawText(QPointF(left + 188, 18), "кэш")

        if self._title:
            painter.setPen(QPen(text_color))
            painter.drawText(
                QRectF(left + 240, 4, plot.width() - 240, 18),
                int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter),
                self._title,
            )

        if len(self._points) < 2:
            painter.setPen(QPen(text_color))
            painter.drawText(
                QRectF(plot.left(), plot.center().y() + 18, plot.width(), 18),
                int(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop),
                "Один замер — график появится после следующего обновления",
            )
