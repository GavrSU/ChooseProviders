"""Цвета, выведенные из системной палитры.

Жёстко заданные цвета ломаются при смене светлой/тёмной темы: тёмно-красный текст
на чёрном фоне не читается. Здесь все цвета считаются от текущей палитры Qt
и кэшируются до следующей смены темы.
"""

from __future__ import annotations

from PyQt6.QtGui import QColor, QGuiApplication, QPalette

_cache: dict[str, QColor] = {}


def invalidate() -> None:
    """Сбросить кэш после смены палитры/темы."""
    _cache.clear()


def _color(role: QPalette.ColorRole) -> QColor:
    app = QGuiApplication.instance()
    if app is None:
        return QColor(0, 0, 0)
    return app.palette().color(role)


def is_dark() -> bool:
    return _color(QPalette.ColorRole.Window).lightness() < 128


def _blend(first: QColor, second: QColor, t: float) -> QColor:
    return QColor(
        round(first.red() * (1 - t) + second.red() * t),
        round(first.green() * (1 - t) + second.green() * t),
        round(first.blue() * (1 - t) + second.blue() * t),
    )


def _cached(key: str, factory) -> QColor:
    value = _cache.get(key)
    if value is None:
        value = factory()
        _cache[key] = value
    return value


def text() -> QColor:
    """Основной цвет текста."""
    return _cached("text", lambda: _color(QPalette.ColorRole.Text))


def window() -> QColor:
    """Фон окна — им же красим шапку, чтобы она не отличалась от содержимого."""
    return _cached("window", lambda: _color(QPalette.ColorRole.Window))


def window_css() -> str:
    return window().name()


def base() -> QColor:
    """Фон таблиц и полей ввода."""
    return _cached("base", lambda: _color(QPalette.ColorRole.Base))


def muted() -> QColor:
    """Второстепенный текст: подписи, «—», приглушённые строки.

    Смешиваем текст с фоном, но не больше чем до 55 % — иначе на светлой теме
    серый текст перестаёт читаться.
    """
    def build() -> QColor:
        foreground = _color(QPalette.ColorRole.Text)
        background = _color(QPalette.ColorRole.Base)
        return _blend(foreground, background, 0.45)

    return _cached("muted", build)


def muted_css() -> str:
    return muted().name()


def danger() -> QColor:
    """Дорожание: читаемый красный в обеих темах."""
    return _cached("danger", lambda: QColor("#ff8a80") if is_dark() else QColor("#b3261e"))


def accent() -> QColor:
    """Акцент: выделение выбранного."""
    return _cached("accent", lambda: _color(QPalette.ColorRole.Highlight))


def border() -> QColor:
    """Рамки карточек: не такая яркая, как текст."""
    return _cached("border", lambda: _color(QPalette.ColorRole.Mid))


def success() -> QColor:
    """Удешевление: читаемый зелёный в обеих темах."""
    return _cached("success", lambda: QColor("#7ee787") if is_dark() else QColor("#1b6e2e"))


def grid() -> QColor:
    def build() -> QColor:
        color = _blend(_color(QPalette.ColorRole.Base), _color(QPalette.ColorRole.Text), 0.18)
        color.setAlpha(90)
        return color

    return _cached("grid", build)


def chart_text() -> QColor:
    """Подписи на графике: чуть контрастнее обычного «приглушённого», шрифт мелкий."""
    def build() -> QColor:
        return _blend(_color(QPalette.ColorRole.Text), _color(QPalette.ColorRole.Base), 0.28)

    return _cached("chart_text", build)


def chart_input() -> QColor:
    return _cached("chart_input", lambda: QColor("#7aa2ff") if is_dark() else QColor("#2d67f6"))


def chart_output() -> QColor:
    return _cached("chart_output", lambda: QColor("#ffb86b") if is_dark() else QColor("#c25e00"))


def chart_cache() -> QColor:
    return _cached("chart_cache", lambda: QColor("#7ee787") if is_dark() else QColor("#1b6e2e"))
