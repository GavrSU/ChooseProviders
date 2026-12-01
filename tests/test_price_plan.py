from __future__ import annotations

import time
from datetime import timedelta

import httpx

from chooseproviders.config import AppConfig
from chooseproviders.models import utcnow
from chooseproviders.store import Store
from chooseproviders.sync import SyncService
from chooseproviders.sync.cloud import CloudPeer
from chooseproviders.sync.schedule import iso, parse_iso


def make_service(tmp_path, name: str = "Alpha", events: list[str] | None = None) -> SyncService:
    store = Store(tmp_path / f"{name}.db")
    config = AppConfig(
        peer_name=name,
        server_enabled=True,
        server_host="127.0.0.1",
        server_port=0,
        peers=[],
    )
    return SyncService(store, config, on_activity=(events.append if events is not None else None))


def test_newer_price_check_is_shared_with_author(tmp_path):
    events: list[str] = []
    service = make_service(tmp_path, events=events)
    assert service.price_state()["at"] == ""

    older = (utcnow() - timedelta(minutes=30)).isoformat()
    newer = (utcnow() - timedelta(minutes=2)).isoformat()
    assert service._merge_price({"at": newer, "by": "HOME-PC"})
    assert service.price_state()["by"] == "HOME-PC"
    assert events  # интерфейс узнал о новой проверке

    # более старая проверка не откатывает время назад
    assert not service._merge_price({"at": older, "by": "Old-PC"})
    assert service.price_state()["at"] == iso(parse_iso(newer))
    assert service.store.get_meta("price_check")


def test_plan_is_adopted_only_for_current_check(tmp_path):
    service = make_service(tmp_path)
    service._capable_names = lambda: ["Alpha", "HOME-PC"]  # type: ignore[method-assign]
    check = (utcnow() - timedelta(minutes=2)).isoformat()
    service._merge_price({"at": check, "by": "HOME-PC"})

    good_plan = {
        "plan_at": (utcnow() + timedelta(minutes=8)).isoformat(),
        "plan_by": "HOME-PC",
        "seed": check,
    }
    service._merge_plan(good_plan)
    assert service.price_state()["plan_by"] == "HOME-PC"
    assert service.price_state()["plan_owner"] == "HOME-PC"

    # план от старой проверки уже недействителен
    service._plan = {}
    service._merge_plan({**good_plan, "seed": "2000-01-01T00:00:00+00:00"})
    assert service.price_state()["plan_at"] == ""


def test_lone_desktop_announces_next_check(tmp_path):
    service = make_service(tmp_path)
    check = utcnow() - timedelta(minutes=3)
    service._price = {"at": check.isoformat(), "by": "Alpha"}
    service._schedule_once()

    state = service.price_state()
    assert state["plan_owner"] == "Alpha"
    assert parse_iso(state["plan_at"]) > utcnow()
    assert timedelta(minutes=5) < parse_iso(state["plan_at"]) - check <= timedelta(minutes=20)


def test_due_plan_starts_parsing(tmp_path):
    service = make_service(tmp_path)
    calls: list[str] = []
    service._start_parse = lambda reason: calls.append(reason)  # type: ignore[method-assign]
    check = utcnow() - timedelta(minutes=20)
    service._price = {"at": check.isoformat(), "by": "Alpha"}
    service._plan = {
        "at": (utcnow() - timedelta(minutes=1)).isoformat(),
        "owner": "Alpha",
        "by": "Alpha",
        "seed": check.isoformat(),
    }
    service._schedule_once()
    assert calls == ["по плану"]


def test_overdue_plan_is_taken_over_by_next_node(tmp_path):
    service = make_service(tmp_path, name="Alpha")
    calls: list[str] = []
    service._start_parse = lambda reason: calls.append(reason)  # type: ignore[method-assign]
    service._capable_names = lambda: ["Alpha", "Slow-PC"]  # type: ignore[method-assign]
    check = utcnow() - timedelta(minutes=20)
    service._price = {"at": check.isoformat(), "by": "Slow-PC"}
    service._plan = {
        "at": (utcnow() - timedelta(minutes=2)).isoformat(),
        "owner": "Slow-PC",
        "by": "Slow-PC",
        "seed": check.isoformat(),
    }
    service._schedule_once()
    assert calls == ["план просрочен"]
    assert service.price_state()["plan_owner"] == "Alpha"


def test_cloud_presence_carries_author_and_plan(tmp_path):
    service = make_service(tmp_path)
    service._capable_names = lambda: ["Alpha", "HOME-PC"]  # type: ignore[method-assign]
    check = utcnow() - timedelta(minutes=4)
    peer = CloudPeer(
        id="abc",
        name="HOME-PC",
        url="",
        seen_at=time.time(),
        role="desktop",
        prices={
            "at": check.isoformat(),
            "by": "HOME-PC",
            "plan_at": (utcnow() + timedelta(minutes=7)).isoformat(),
            "plan_by": "HOME-PC",
            "seed": check.isoformat(),
        },
    )
    service._cloud_presence(peer)
    state = service.price_state()
    assert state["by"] == "HOME-PC"
    assert state["plan_by"] == "HOME-PC"
    assert state["can_parse"] is True


def test_network_endpoint_lists_prices(tmp_path):
    service = make_service(tmp_path, name="Alpha")
    service._price = {"at": utcnow().isoformat(), "by": "Alpha"}
    assert service.start_server()
    try:
        base = f"http://127.0.0.1:{service.server.port}"
        response = httpx.get(
            f"{base}/v1/network",
            headers={"X-Peer-Token": "", "X-Peer-Name": "Phone"},
            timeout=5,
        )
        payload = response.json()
        assert payload["prices"]["by"] == "Alpha"
        assert payload["prices"]["can_parse"] is True
    finally:
        service.stop_server()


def test_phone_is_capable_only_when_it_announces_parse(tmp_path):
    service = make_service(tmp_path, name="Alpha")

    class Cloud:
        @staticmethod
        def peers():
            return [
                CloudPeer(
                    id="phone",
                    name="Android",
                    url="",
                    seen_at=time.time(),
                    role="phone",
                    prices={"can_parse": True},
                ),
                CloudPeer(
                    id="viewer",
                    name="Old-Phone",
                    url="",
                    seen_at=time.time(),
                    role="phone",
                    prices={},
                ),
            ]

    service.cloud = Cloud()
    names = service._capable_names()
    assert "Alpha" in names
    assert "Android" in names
    assert "Old-Phone" not in names


def test_presence_carries_watchlist_for_phone(tmp_path):
    service = make_service(tmp_path)
    service.config.watchlist = ["https://routerai.ru/models/author/model"]
    state = service._presence_state()
    assert state["can_parse"] is True
    assert state["watch"] == ["https://routerai.ru/models/author/model"]


def test_parse_endpoint_asks_for_update(tmp_path):
    service = make_service(tmp_path, name="Alpha")
    calls: list[str] = []
    service._start_parse = lambda reason: calls.append(reason)  # type: ignore[method-assign]
    assert service.start_server()
    try:
        base = f"http://127.0.0.1:{service.server.port}"
        response = httpx.post(
            f"{base}/v1/parse",
            headers={"X-Peer-Token": "", "X-Peer-Name": "Phone"},
            json={},
            timeout=5,
        )
        assert response.status_code == 200
        assert calls and "Phone" in calls[0]
    finally:
        service.stop_server()
