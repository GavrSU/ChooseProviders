"""Шапка окна: панель действий вместо системного заголовка.

Окно без рамки, поэтому заголовок рисуем сами: здесь же живут кнопки
«Обновить» и «Настройки», а справа — свернуть, развернуть и закрыть.
Панель можно тащить мышью, двойной клик разворачивает окно.
"""

from __future__ import annotations

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QMouseEvent
from PyQt6.QtWidgets import QToolBar, QWidget


class TitleBar(QToolBar):
    def __init__(self, title: str, parent: QWidget | None = None):
        super().__init__(title, parent)
        self.setMovable(False)
        self.setFloatable(False)
        self._drag_offset = None
        self.setObjectName("titleBar")

    # ------------------------------------------------------------- перетаскивание

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton and not self._maximized():
            self._drag_offset = event.globalPosition().toPoint() - self.window().pos()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._drag_offset is not None and event.buttons() & Qt.MouseButton.LeftButton:
            if not self._maximized():
                self.window().move(event.globalPosition().toPoint() - self._drag_offset)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        self._drag_offset = None
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.toggle_maximize()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    # -------------------------------------------------------------------- окно

    def toggle_maximize(self) -> None:
        window = self.window()
        if window.isMaximized():
            window.showNormal()
        else:
            window.showMaximized()

    def _maximized(self) -> bool:
        window = self.window()
        return window is not None and window.isMaximized()
