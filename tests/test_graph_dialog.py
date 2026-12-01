from __future__ import annotations

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication

from chooseproviders.estimate import Workload
from chooseproviders.models import ModelMeta, ProviderQuote, Snapshot, utcnow
from chooseproviders.ui.graph_dialog import GraphWindow

URL = "https://routerai.ru/models/deepseek/deepseek-v4.1-flash-1017"


@pytest.fixture(scope="module", autouse=True)
def qt_app():
    application = QApplication.instance() or QApplication([])
    yield application


def make_snapshot() -> Snapshot:
    meta = ModelMeta(key="routerai:deepseek/test", title="Test", url=URL)
    quotes = [
        ProviderQuote(provider="A", input_rub=1.0, output_rub=2.0, cache_read_rub=0.1),
        ProviderQuote(provider="B", input_rub=2.0, output_rub=3.0, cache_read_rub=0.2),
    ]
    return Snapshot(
        model_key=meta.key,
        source="routerai",
        url=URL,
        fetched_at=utcnow(),
        parser_version="1",
        author="test",
        meta=meta,
        quotes=quotes,
    )


def test_graph_window_builds_two_hundred_limit_points():
    window = GraphWindow(
        make_snapshot(),
        Workload(context=316_000, output=1024, cycles=3, keep=0.15),
        selected_provider="A",
    )
    assert len(window._checks) == 2
    assert window.fill_chart._series
    points = window.fill_chart._series[0].points
    assert len(points) == 200
    assert points[0][0] == 5_000
    assert points[-1][0] == 1_000_000
    assert window.normal_chart._series[0].points[-1][0] == 1_000_000
    assert window.fill_chart._mark_x == 316_000
    window.close()


def test_graph_window_can_compare_multiple_providers():
    window = GraphWindow(
        make_snapshot(),
        Workload(context=316_000, output=1024, cycles=3, keep=0.15),
    )
    window._set_all(True)
    assert len(window.fill_chart._series) == 2
    assert {series.name for series in window.fill_chart._series} == {"A", "B"}
    window.close()
