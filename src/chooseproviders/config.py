from __future__ import annotations

import json
import os
import socket
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path

from platformdirs import user_config_dir, user_data_dir

from .estimate import Workload

APP_NAME = "ChooseProviders"

DEFAULT_URL = "https://routerai.ru/models/deepseek/deepseek-v4.1-flash-1017"


def config_dir() -> Path:
    path = Path(user_config_dir(APP_NAME, appauthor=False))
    path.mkdir(parents=True, exist_ok=True)
    return path


def data_dir() -> Path:
    path = Path(user_data_dir(APP_NAME, appauthor=False))
    path.mkdir(parents=True, exist_ok=True)
    return path


def config_file() -> Path:
    override = os.environ.get("CHOOSEPROVIDERS_CONFIG", "").strip()
    if override:
        return Path(override).expanduser()
    return config_dir() / "config.json"


def database_file() -> Path:
    return data_dir() / "prices.db"


def default_peer_name() -> str:
    host = socket.gethostname().split(".")[0] or "peer"
    return f"{host}-{uuid.uuid4().hex[:4]}"


@dataclass(frozen=True)
class ModelLimits:
    """Пороги цены (₽ за 1M токенов). None — без ограничения."""

    input: float | None = None
    output: float | None = None
    cache: float | None = None

    def is_set(self) -> bool:
        return self.input is not None or self.output is not None or self.cache is not None

    def fits(self, input_rub: float, output_rub: float, cache_rub: float | None) -> bool:
        if self.input is not None and input_rub > self.input:
            return False
        if self.output is not None and output_rub > self.output:
            return False
        if self.cache is not None:
            # кэш не указан — считаем, что дешёвого кэша нет
            if cache_rub is None or cache_rub > self.cache:
                return False
        return True


@dataclass
class AppConfig:
    peer_name: str = field(default_factory=default_peer_name)
    watchlist: list[str] = field(default_factory=lambda: [DEFAULT_URL])
    # модели, убранные из списка вручную; история в базе остаётся
    hidden_models: list[str] = field(default_factory=list)
    ttl_minutes: int = 30
    peers: list[str] = field(default_factory=list)
    shared_folder: str = ""
    server_enabled: bool = True
    server_host: str = "0.0.0.0"
    server_port: int = 8787
    server_token: str = ""
    # облачная mesh-сеть: общий токен = общая комната у публичного брокера
    cloud_enabled: bool = True
    cloud_broker: str = "ssl://broker.hivemq.com:8883"
    # адрес, которым представляемся другим; пусто — определить автоматически
    advertise_url: str = ""
    # как часто проверять связь со всеми устройствами (по умолчанию 15 минут)
    peer_check_seconds: int = 900
    # когда последний раз реально обменивались данными с сетью (ISO, UTC)
    last_sync_at: str = ""
    history_days: int = 90
    # путь к opencode.json(c); пусто — искать автоматически
    opencode_config_path: str = ""
    # model_key -> {"input": руб, "output": руб, "cache": руб}; локальные лимиты
    limits: dict[str, dict[str, float]] = field(default_factory=dict)
    # model_key -> {"context": int, "output": int, "cycles": int, "keep": доля}
    workloads: dict[str, dict[str, float]] = field(default_factory=dict)
    cost_scenario: str = "normal"
    # URL модели, отмеченной пользователем («Выбрать модель»)
    selected_model: str = ""
    # model_key -> выбранный провайдер («Выбрать провайдера»)
    selected_providers: dict[str, str] = field(default_factory=dict)
    # открывать при запуске минималистичный интерфейс
    minimal_ui: bool = False

    @classmethod
    def load(cls) -> "AppConfig":
        path = config_file()
        if not path.exists():
            cfg = cls()
            cfg.save()
            return cfg
        try:
            # utf-8-sig: файл могли сохранить в Блокноте/PowerShell с BOM
            raw = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, json.JSONDecodeError):
            return cls()
        known = {f for f in cls.__dataclass_fields__}  # type: ignore[attr-defined]
        return cls(**{k: v for k, v in raw.items() if k in known})

    def save(self) -> None:
        path = config_file()
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(
            json.dumps(asdict(self), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        os.replace(tmp, path)

    def add_to_watchlist(self, url: str) -> bool:
        url = url.strip()
        if not url:
            return False
        was_hidden = url in self.hidden_models
        self.unhide_model(url)
        if url in self.watchlist:
            return was_hidden
        self.watchlist.append(url)
        return True

    def remove_from_watchlist(self, url: str) -> None:
        if url in self.watchlist:
            self.watchlist.remove(url)

    def hide_model(self, url: str) -> None:
        """Убрать модель из списка, не удаляя её историю из базы."""
        url = url.strip()
        if url and url not in self.hidden_models:
            self.hidden_models.append(url)

    def unhide_model(self, url: str) -> None:
        url = url.strip()
        while url in self.hidden_models:
            self.hidden_models.remove(url)

    # ------------------------------------------------------------------ лимиты

    def get_limits(self, model_key: str) -> ModelLimits:
        entry = self.limits.get(model_key) or {}

        def value(name: str) -> float | None:
            raw = entry.get(name)
            return float(raw) if raw else None

        return ModelLimits(value("input"), value("output"), value("cache"))

    def set_limits(self, model_key: str, limits: ModelLimits) -> None:
        entry: dict[str, float] = {}
        for name in ("input", "output", "cache"):
            raw = getattr(limits, name)
            if raw and raw > 0:
                entry[name] = round(float(raw), 2)
        if entry:
            self.limits[model_key] = entry
        else:
            self.limits.pop(model_key, None)

    # -------------------------------------------------------------- нагрузка

    def get_workload(self, model_key: str) -> Workload | None:
        """Сохранённые условия расчёта стоимости для модели."""
        raw = self.workloads.get(model_key)
        if not isinstance(raw, dict):
            return None
        try:
            workload = Workload(
                context=int(raw.get("context") or 0),
                output=int(raw.get("output") or 0),
                cycles=max(1, int(raw.get("cycles") or 3)),
                keep=float(raw.get("keep", 0.15)),
            )
        except (TypeError, ValueError):
            return None
        return workload if workload.is_valid() else None

    def set_workload(self, model_key: str, workload: Workload) -> None:
        self.workloads[model_key] = {
            "context": int(workload.context),
            "output": int(workload.output),
            "cycles": int(workload.cycles),
            "keep": round(float(workload.keep), 3),
        }

    # ------------------------------------------------- выбрано в интерфейсе

    def select_model(self, url: str) -> None:
        """Запомнить модель, с которой пользователь работает («Выбрать модель»)."""
        self.selected_model = url.strip()

    def selected_provider(self, model_key: str) -> str | None:
        return self.selected_providers.get(model_key) or None

    def select_provider(self, model_key: str, provider: str) -> None:
        provider = provider.strip()
        if provider:
            self.selected_providers[model_key] = provider
        else:
            self.selected_providers.pop(model_key, None)
