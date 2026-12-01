from __future__ import annotations

import chooseproviders.config as config_module
from chooseproviders.config import AppConfig, ModelLimits
from chooseproviders.estimate import Workload


def test_limits_set_and_clear():
    config = AppConfig()
    config.set_limits("routerai:a/b", ModelLimits(10, 50, 1.5))
    assert config.get_limits("routerai:a/b") == ModelLimits(10.0, 50.0, 1.5)

    config.set_limits("routerai:a/b", ModelLimits(12.345, None, 0))
    assert config.get_limits("routerai:a/b") == ModelLimits(12.35, None, None)

    config.set_limits("routerai:a/b", ModelLimits())
    assert config.get_limits("routerai:a/b") == ModelLimits()
    assert "routerai:a/b" not in config.limits


def test_limits_survive_save_and_load(tmp_path, monkeypatch):
    monkeypatch.setattr(config_module, "config_file", lambda: tmp_path / "config.json")

    config = AppConfig()
    config.set_limits("routerai:a/b", ModelLimits(4.5, 30, 0.8))
    config.save()

    loaded = AppConfig.load()
    assert loaded.get_limits("routerai:a/b") == ModelLimits(4.5, 30.0, 0.8)
    assert loaded.get_limits("unknown") == ModelLimits()


def test_config_with_bom_loads(tmp_path, monkeypatch):
    monkeypatch.setattr(config_module, "config_file", lambda: tmp_path / "config.json")
    (tmp_path / "config.json").write_text(
        '\ufeff{"peer_name": "HOME-PC-1", "ttl_minutes": 7}', encoding="utf-8"
    )

    loaded = AppConfig.load()
    assert loaded.peer_name == "HOME-PC-1"
    assert loaded.ttl_minutes == 7


def test_workload_survives_save_and_load(tmp_path, monkeypatch):
    monkeypatch.setattr(config_module, "config_file", lambda: tmp_path / "config.json")

    config = AppConfig()
    assert config.get_workload("routerai:a/b") is None
    workload = Workload(context=380_000, output=64_000, cycles=4, keep=0.2)
    config.set_workload("routerai:a/b", workload)
    config.save()

    loaded = AppConfig.load()
    assert loaded.get_workload("routerai:a/b") == workload
    assert loaded.get_workload("routerai:unknown") is None


def test_invalid_workload_is_ignored():
    config = AppConfig(workloads={"empty": {"context": 0, "output": 0}})
    assert config.get_workload("empty") is None
    config.workloads["broken"] = {"context": "abc"}
    assert config.get_workload("broken") is None
    config.workloads["negative"] = {"context": -5, "output": 10}
    assert config.get_workload("negative") is None


def test_workload_survives_garbage_cycles():
    config = AppConfig(workloads={"m": {"context": 1000, "output": 100, "cycles": 0}})
    workload = config.get_workload("m")
    assert workload is not None
    assert workload.cycles == 3


def test_hidden_models_are_saved_and_unhidden_on_add(tmp_path, monkeypatch):
    monkeypatch.setattr(config_module, "config_file", lambda: tmp_path / "config.json")
    config = AppConfig(watchlist=[])
    config.hide_model("https://example.com/models/a")
    config.save()

    loaded = AppConfig.load()
    assert loaded.hidden_models == ["https://example.com/models/a"]

    assert loaded.add_to_watchlist("https://example.com/models/a")
    assert loaded.hidden_models == []
    assert loaded.watchlist == ["https://example.com/models/a"]

    # если URL остался в watchlist, повторное добавление всё равно снимает скрытие
    loaded.hide_model("https://example.com/models/a")
    assert loaded.add_to_watchlist("https://example.com/models/a")
    assert loaded.hidden_models == []


def test_cost_scenario_defaults_to_normal():
    assert AppConfig().cost_scenario == "normal"


def test_selected_model_and_provider_survive_save_and_load(tmp_path, monkeypatch):
    monkeypatch.setattr(config_module, "config_file", lambda: tmp_path / "config.json")

    config = AppConfig()
    config.select_model("https://routerai.ru/models/deepseek/test")
    config.select_provider("routerai:deepseek/test", "Ambient")
    config.save()

    loaded = AppConfig.load()
    assert loaded.selected_model == "https://routerai.ru/models/deepseek/test"
    assert loaded.selected_provider("routerai:deepseek/test") == "Ambient"
    assert loaded.selected_provider("routerai:unknown") is None

    loaded.select_provider("routerai:deepseek/test", "")
    assert loaded.selected_provider("routerai:deepseek/test") is None


def test_limits_default_empty():
    assert AppConfig().limits == {}
    assert not ModelLimits().is_set()
    assert ModelLimits(1, None, None).is_set()


def test_fits_without_limits():
    assert ModelLimits().fits(1000.0, 1000.0, 1000.0)
    assert ModelLimits().fits(1.0, 1.0, None)


def test_fits_cache_requires_known_price():
    limits = ModelLimits(cache=1.0)
    assert limits.fits(10.0, 10.0, 0.5)
    assert not limits.fits(10.0, 10.0, 1.5)
    # кэш не указан — считаем, что дешёвого кэша нет
    assert not limits.fits(10.0, 10.0, None)


def test_fits_checks_all_three():
    limits = ModelLimits(input=10, output=20, cache=1)
    assert limits.fits(10, 20, 1)
    assert not limits.fits(11, 20, 1)
    assert not limits.fits(10, 21, 1)
    assert not limits.fits(10, 20, 2)


def test_config_file_env_override_creates_parent(tmp_path, monkeypatch):
    target = tmp_path / "nested" / "config.json"
    monkeypatch.setenv("CHOOSEPROVIDERS_CONFIG", str(target))

    config = AppConfig(peer_name="env-peer", minimal_ui=True)
    config.save()

    assert target.exists()
    loaded = AppConfig.load()
    assert loaded.peer_name == "env-peer"
    assert loaded.minimal_ui is True
