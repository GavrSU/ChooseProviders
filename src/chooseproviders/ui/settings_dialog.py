from __future__ import annotations

from PyQt6.QtGui import QPalette
from PyQt6.QtWidgets import (
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
)

from ..config import AppConfig
from . import theme


def _tint_placeholder(widget) -> None:
    """Подсказка внутри поля должна читаться и на тёмной теме."""
    palette = widget.palette()
    palette.setColor(QPalette.ColorRole.PlaceholderText, theme.muted())
    widget.setPalette(palette)


class SettingsDialog(QDialog):
    def __init__(self, config: AppConfig, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Настройки")
        self.setMinimumWidth(560)
        self._config = config

        self.peer_name = QLineEdit(config.peer_name)
        self.ttl = QSpinBox()
        self.ttl.setRange(5, 24 * 60)
        self.ttl.setSuffix(" мин")
        self.ttl.setValue(config.ttl_minutes)

        self.shared_folder = QLineEdit(config.shared_folder)
        browse = QPushButton("Обзор…")
        browse.clicked.connect(self._pick_folder)
        folder_row = QHBoxLayout()
        folder_row.addWidget(self.shared_folder)
        folder_row.addWidget(browse)

        self.peers = QPlainTextEdit("\n".join(config.peers))
        self.peers.setPlaceholderText("http://100.64.0.2:8787\nhttp://192.168.1.10:8787")
        self.peers.setFixedHeight(90)
        self.server_enabled = QCheckBox("Принимать подключения других клиентов")
        self.server_enabled.setChecked(config.server_enabled)
        self.server_port = QSpinBox()
        self.server_port.setRange(1024, 65535)
        self.server_port.setValue(config.server_port)
        self.server_token = QLineEdit(config.server_token)
        self.server_token.setPlaceholderText("общий токен: он же пароль, он же имя вашей сети")
        self.cloud_enabled = QCheckBox("Облако по токену (работает за NAT, через интернет)")
        self.cloud_enabled.setChecked(config.cloud_enabled)
        self.cloud_broker = QLineEdit(config.cloud_broker)
        self.cloud_broker.setPlaceholderText("ssl://broker.hivemq.com:8883")

        for widget in (self.shared_folder, self.server_token, self.cloud_broker, self.peers):
            _tint_placeholder(widget)

        self.history_days = QSpinBox()
        self.history_days.setRange(7, 3650)
        self.history_days.setSuffix(" дн")
        self.history_days.setValue(config.history_days)

        self.peer_check = QSpinBox()
        self.peer_check.setRange(10, 3600)
        self.peer_check.setSuffix(" сек")
        self.peer_check.setValue(max(10, config.peer_check_seconds))
        self.peer_check.setToolTip(
            "15 минут — обычный режим, 30 секунд — для проверки связи"
        )

        form = QFormLayout()
        form.addRow("Имя этого компьютера:", self.peer_name)
        form.addRow("Считать данные свежими:", self.ttl)
        form.addRow("Общая папка:", folder_row)
        form.addRow("Адреса других клиентов:", self.peers)
        form.addRow("", self.server_enabled)
        form.addRow("Порт:", self.server_port)
        form.addRow("Общий токен сети:", self.server_token)
        form.addRow("", self.cloud_enabled)
        form.addRow("Брокер облака:", self.cloud_broker)
        form.addRow("Проверять устройства:", self.peer_check)
        form.addRow("Хранить историю:", self.history_days)

        hint = QLabel(
            "Одинаковый токен = одна сеть: устройства с тем же токеном находят друг "
            "друга сами в локальной сети (UDP) и через облако, даже если оба за NAT. "
            "Адреса можно не вписывать. Прямое соединение (Tailscale, LAN, проброс "
            "порта) быстрее облака и работает без стороннего брокера."
        )
        hint.setWordWrap(True)
        hint.setStyleSheet(f"color: {theme.muted_css()};")

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.button(QDialogButtonBox.StandardButton.Save).setText("Сохранить")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("Отмена")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(hint)
        layout.addWidget(buttons)

    def _pick_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Папка синхронизации", self.shared_folder.text())
        if folder:
            self.shared_folder.setText(folder)

    def result_config(self) -> AppConfig:
        cfg = self._config
        cfg.peer_name = self.peer_name.text().strip() or cfg.peer_name
        cfg.ttl_minutes = self.ttl.value()
        cfg.shared_folder = self.shared_folder.text().strip()
        cfg.peers = [line.strip() for line in self.peers.toPlainText().splitlines() if line.strip()]
        cfg.server_enabled = self.server_enabled.isChecked()
        cfg.server_port = self.server_port.value()
        cfg.server_token = self.server_token.text().strip()
        cfg.cloud_enabled = self.cloud_enabled.isChecked()
        cfg.cloud_broker = self.cloud_broker.text().strip() or cfg.cloud_broker
        cfg.peer_check_seconds = self.peer_check.value()
        cfg.history_days = self.history_days.value()
        return cfg
