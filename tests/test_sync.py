from __future__ import annotations

from chooseproviders.config import AppConfig
from chooseproviders.models import ModelMeta, ProviderQuote, Snapshot, utcnow
from chooseproviders.store import Store
from chooseproviders.sync import DirectTransport, FolderTransport, SyncService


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


def test_folder_roundtrip(tmp_path):
    shared = tmp_path / "shared"
    shared.mkdir()
    store_a = Store(tmp_path / "a.db")
    store_b = Store(tmp_path / "b.db")
    snapshot = make_snapshot()
    store_a.add_snapshot(snapshot)

    sender = FolderTransport(shared)
    assert sender.push([snapshot]) == 1
    assert sender.push([snapshot]) == 0  # повторно не пишем

    receiver = FolderTransport(shared)
    pulled = receiver.pull()
    assert len(pulled) == 1
    assert pulled[0].id == snapshot.id

    service_b = SyncService(store_b, AppConfig(shared_folder=str(shared), peers=[]))
    assert service_b.pull()["папка"] == 1
    assert store_b.latest(snapshot.model_key) is not None


def test_direct_transport(tmp_path):
    store_a = Store(tmp_path / "a.db")
    store_b = Store(tmp_path / "b.db")
    snapshot = make_snapshot(7.5)
    store_a.add_snapshot(snapshot)

    config_a = AppConfig(server_enabled=True, server_host="127.0.0.1", server_port=0, peers=[])
    service_a = SyncService(store_a, config_a)
    assert service_a.start_server()
    port = service_a.server.port
    assert port > 0

    try:
        client = DirectTransport([f"http://127.0.0.1:{port}"])
        pulled = client.pull()
        assert [s.id for s in pulled] == [snapshot.id]

        service_b = SyncService(store_b, AppConfig(server_enabled=False, peers=[f"127.0.0.1:{port}"]))
        assert service_b.pull()["прямое"] == 1
        assert store_b.latest(snapshot.model_key).cheapest_input().input_rub == 7.5

        # отправка в обратную сторону: у B появился новый снимок, A его принимает
        newer = make_snapshot(9.0, author="peer-b")
        store_b.add_snapshot(newer)
        service_b.push()
        assert store_a.latest(snapshot.model_key).cheapest_input().input_rub == 9.0
    finally:
        service_a.stop_server()


def test_token_protection(tmp_path):
    store = Store(tmp_path / "a.db")
    store.add_snapshot(make_snapshot())
    config = AppConfig(server_enabled=True, server_host="127.0.0.1", server_port=0, server_token="secret")
    service = SyncService(store, config)
    assert service.start_server()
    port = service.server.port
    try:
        assert DirectTransport([f"http://127.0.0.1:{port}"]).pull() == []
        allowed = DirectTransport([f"http://127.0.0.1:{port}"], token="secret").pull()
        assert len(allowed) == 1
    finally:
        service.stop_server()


def test_merge_rejects_broken(tmp_path):
    store = Store(tmp_path / "a.db")
    service = SyncService(store, AppConfig(server_enabled=False))
    broken = make_snapshot()
    broken.quotes = []
    assert service.merge([broken], origin="peer") == 0
    assert store.count_snapshots() == 0


def test_merge_fixes_tampered_hash(tmp_path):
    store = Store(tmp_path / "a.db")
    service = SyncService(store, AppConfig(server_enabled=False))
    snapshot = make_snapshot()
    snapshot.id = "0" * 32
    assert service.merge([snapshot], origin="peer") == 1
    stored = store.latest(snapshot.model_key)
    assert stored is not None
    assert stored.id == snapshot.compute_id()
    assert stored.id != "0" * 32

def test_ping_records_connected_peers(tmp_path):
    store_a = Store(tmp_path / "a.db")
    config_a = AppConfig(
        peer_name="Alpha",
        server_enabled=True,
        server_host="127.0.0.1",
        server_port=0,
        peers=[],
    )
    service_a = SyncService(store_a, config_a)
    assert service_a.start_server()
    port = service_a.server.port
    try:
        store_b = Store(tmp_path / "b.db")
        config_b = AppConfig(
            peer_name="Phone",
            server_enabled=False,
            peers=[f"127.0.0.1:{port}"],
        )
        service_b = SyncService(store_b, config_b)
        online = service_b.check_peers()
        assert online[f"http://127.0.0.1:{port}"] is True

        # Phone сам записал Alpha в свой список...
        names_b = {row["name"] for row in store_b.peers()}
        assert "Alpha" in names_b
        # ...а сервер Alpha запомнил входящий контакт Phone
        names_a = {row["name"] for row in store_a.peers()}
        assert "Phone" in names_a
    finally:
        service_a.stop_server()


def test_pull_records_snapshot_authors(tmp_path):
    shared = tmp_path / "shared"
    shared.mkdir()
    sender = FolderTransport(shared)
    sender.push([make_snapshot(author="Remote-PC")])

    store = Store(tmp_path / "local.db")
    service = SyncService(store, AppConfig(shared_folder=str(shared), peers=[]))
    service.pull()

    rows = store.peers()
    assert [row["name"] for row in rows] == ["Remote-PC"]
    assert rows[0]["source"] == "папка"
