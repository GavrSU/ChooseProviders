from __future__ import annotations

import httpx
import pytest
from cryptography.exceptions import InvalidTag

from chooseproviders.config import AppConfig
from chooseproviders.models import ModelMeta, ProviderQuote, Snapshot, utcnow
from chooseproviders.store import Store
from chooseproviders.sync import SyncService
from chooseproviders.sync.cloud import key_for, open_sealed, room_for, seal
from chooseproviders.sync.discovery import token_hash


def make_snapshot(price: float = 4.0, author: str = "peer-a") -> Snapshot:
    quotes = [ProviderQuote(provider="Alpha", input_rub=price, output_rub=10.0)]
    meta = ModelMeta(key="routerai:deepseek/test", title="Test Model", url="https://example.com/m")
    snapshot = Snapshot(
        model_key=meta.key,
        source="routerai",
        url=meta.url,
        fetched_at=utcnow(),
        parser_version="1",
        author=author,
        meta=meta,
        quotes=quotes,
    )
    snapshot.ensure_id()
    return snapshot


def test_cloud_crypto_roundtrip():
    key = key_for("shared-token")
    payload = {"name": "HOME-PC", "url": "http://192.0.2.10:8787", "n": 42}
    blob = seal(key, payload)
    assert open_sealed(key, blob) == payload
    assert open_sealed(key, blob) == payload  # ключ детерминирован


def test_cloud_key_and_room_depend_on_token():
    assert key_for("one") != key_for("two")
    assert room_for("one") != room_for("two")
    assert len(room_for("one")) == 32
    with pytest.raises(InvalidTag):
        open_sealed(key_for("другой"), seal(key_for("один"), {"x": 1}))


def test_discovery_token_hash_is_stable():
    assert token_hash("secret") == token_hash("secret")
    assert token_hash("secret") != token_hash("другой")
    assert len(token_hash("secret")) == 16


def test_network_endpoint_and_auto_add(tmp_path, monkeypatch):
    monkeypatch.setenv("CHOOSEPROVIDERS_CONFIG", str(tmp_path / "config.json"))
    store = Store(tmp_path / "a.db")
    config = AppConfig(
        peer_name="Alpha",
        server_enabled=True,
        server_host="127.0.0.1",
        server_port=0,
        server_token="secret",
        peers=[],
    )
    service = SyncService(store, config)
    assert service.start_server()
    port = service.server.port
    base = f"http://127.0.0.1:{port}"
    try:
        headers = {
            "X-Peer-Token": "secret",
            "X-Peer-Name": "Phone",
            "X-Peer-Url": "http://192.0.2.5:8788",
        }
        response = httpx.get(f"{base}/v1/network", headers=headers, timeout=5)
        assert response.status_code == 200
        payload = response.json()
        assert payload["peer"] == "Alpha"
        assert payload["peers"][0]["name"] == "Phone"

        # телефон найден и добавлен в конфиг, чтобы пинговать его самим
        assert "http://192.0.2.5:8788" in config.peers
        assert (tmp_path / "config.json").exists()

        # без токена сеть не отдаём
        assert httpx.get(f"{base}/v1/network", timeout=5).status_code == 401
    finally:
        service.stop_server()


def test_cloud_presence_replaces_changed_url(tmp_path, monkeypatch):
    monkeypatch.setenv("CHOOSEPROVIDERS_CONFIG", str(tmp_path / "config.json"))
    store = Store(tmp_path / "a.db")
    config = AppConfig(
        peer_name="Alpha",
        server_enabled=False,
        peers=["http://10.0.0.5:8788"],
    )
    service = SyncService(store, config)
    store.record_peer("Phone", "http://10.0.0.5:8788")
    service._replace_known_url("Phone", "http://10.0.0.9:8788")
    assert config.peers == ["http://10.0.0.9:8788"]


def test_share_pushes_snapshot_immediately(tmp_path):
    store_a = Store(tmp_path / "a.db")
    store_b = Store(tmp_path / "b.db")
    config_a = AppConfig(peer_name="A", server_enabled=True, server_host="127.0.0.1", server_port=0)
    service_a = SyncService(store_a, config_a)
    assert service_a.start_server()
    port = service_a.server.port
    try:
        config_b = AppConfig(peer_name="B", peers=[f"127.0.0.1:{port}"])
        service_b = SyncService(store_b, config_b)
        snapshot = make_snapshot(3.3, author="B")
        store_b.add_snapshot(snapshot)
        assert service_b.share([snapshot]) >= 1
        stored = store_a.latest(snapshot.model_key)
        assert stored is not None
        assert stored.cheapest_input().input_rub == 3.3
        assert service_b.last_sync_at() is not None
    finally:
        service_a.stop_server()


def test_touch_records_last_sync(tmp_path):
    store = Store(tmp_path / "a.db")
    config = AppConfig(peer_name="Alpha", server_enabled=False)
    events: list[str] = []
    service = SyncService(store, config, on_activity=events.append)
    assert service.last_sync_at() is None
    service.touch("облако")
    assert service.last_sync_at() is not None
    assert events == ["облако"]


def test_auto_add_ignores_own_name(tmp_path, monkeypatch):
    monkeypatch.setenv("CHOOSEPROVIDERS_CONFIG", str(tmp_path / "config.json"))
    store = Store(tmp_path / "a.db")
    config = AppConfig(peer_name="Alpha", server_enabled=False, peers=[])
    service = SyncService(store, config)
    assert service._auto_add_peer("Alpha", "http://192.0.2.9:8787", "автопоиск") is False
    assert config.peers == []
