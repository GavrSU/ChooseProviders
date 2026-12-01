from __future__ import annotations

import sys

from PyQt6.QtWidgets import QApplication

from .config import AppConfig, database_file
from .store import Store
from .ui.main_window import MainWindow


def run_gui() -> int:
    app = QApplication(sys.argv)
    app.setApplicationName("ChooseProviders")
    app.setApplicationDisplayName("ChooseProviders")
    app.setOrganizationName("ChooseProviders")

    store = Store(database_file())
    config = AppConfig.load()

    window = MainWindow(store, config)
    window.show()
    return app.exec()
