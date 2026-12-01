from __future__ import annotations

import os

import pytest

from chooseproviders.ui import theme


@pytest.fixture(scope="module", autouse=True)
def qt_app():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PyQt6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


def _palette(dark: bool):
    from PyQt6.QtGui import QColor, QPalette

    palette = QPalette()
    if dark:
        window, base, text = QColor(30, 32, 36), QColor(22, 24, 28), QColor(232, 234, 238)
    else:
        window, base, text = QColor(240, 240, 240), QColor(255, 255, 255), QColor(0, 0, 0)
    palette.setColor(QPalette.ColorRole.Window, window)
    palette.setColor(QPalette.ColorRole.Base, base)
    palette.setColor(QPalette.ColorRole.Text, text)
    return palette


def _luminance(color) -> float:
    def channel(value: float) -> float:
        value /= 255
        return value / 12.92 if value <= 0.03928 else ((value + 0.055) / 1.055) ** 2.4

    return (
        0.2126 * channel(color.red())
        + 0.7152 * channel(color.green())
        + 0.0722 * channel(color.blue())
    )


def _contrast(first, second) -> float:
    a, b = _luminance(first), _luminance(second)
    lighter, darker = max(a, b), min(a, b)
    return (lighter + 0.05) / (darker + 0.05)


@pytest.mark.parametrize("dark", [False, True], ids=["light", "dark"])
def test_text_colors_are_readable(qt_app, dark):
    from PyQt6.QtGui import QPalette

    original = qt_app.palette()
    try:
        palette = _palette(dark)
        qt_app.setPalette(palette)
        theme.invalidate()

        background = palette.color(QPalette.ColorRole.Base)
        for getter in (theme.text, theme.muted, theme.danger, theme.success, theme.chart_text):
            ratio = _contrast(getter(), background)
            assert ratio >= 4.5, f"{getter.__name__} читается плохо: {ratio:.1f}:1"

        for getter in (theme.chart_input, theme.chart_output):
            ratio = _contrast(getter(), background)
            assert ratio >= 3.0, f"{getter.__name__} сливается с фоном: {ratio:.1f}:1"
    finally:
        qt_app.setPalette(original)
        theme.invalidate()


def test_muted_is_dimmer_than_text(qt_app):
    from PyQt6.QtGui import QPalette

    original = qt_app.palette()
    try:
        for dark in (False, True):
            palette = _palette(dark)
            qt_app.setPalette(palette)
            theme.invalidate()
            background = palette.color(QPalette.ColorRole.Base)
            assert _contrast(theme.muted(), background) < _contrast(theme.text(), background)
    finally:
        qt_app.setPalette(original)
        theme.invalidate()


def test_cache_is_dropped_on_palette_change(qt_app):
    first = theme.muted()
    theme.invalidate()
    assert theme.muted() is not first
