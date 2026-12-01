from __future__ import annotations

import sqlite3
from datetime import timedelta

from chooseproviders.models import ModelMeta, ProviderQuote, Snapshot, utcnow
from chooseproviders.store import Store


def make_snapshot(
    input_price: float = 4.0,
    author: str = "peer-a",
    fetched_at=None,
) -> Snapshot:
    quotes = [
        ProviderQuote(provider="Alpha", input_rub=input_price, output_rub=10.0, cache_read_rub=1.0),
        ProviderQuote(provider="Beta", input_rub=8.0, output_rub=20.0),
    ]
    meta = ModelMeta(key="routerai:deepseek/test", title="Test Model", url="https://example.com/m")
    snapshot = Snapshot(
        model_key=meta.key,
        source="routerai",
        url=meta.url,
        fetched_at=fetched_at or utcnow(),
        parser_version="1",
        author=author,
        meta=meta,
        quotes=quotes,
    )
    snapshot.ensure_id()
    return snapshot


def test_add_and_dedupe(tmp_path):
    store = Store(tmp_path / "db.sqlite")
    first = make_snapshot(4.0)
    status, snapshot_id = store.add_snapshot(first)
    assert status == "new"
    assert snapshot_id == first.id

    same = make_snapshot(4.0, author="peer-b")
    status, same_id = store.add_snapshot(same, origin="peer")
    assert status == "duplicate"
    assert same_id == first.id
    assert store.count_snapshots() == 1

    changed = make_snapshot(5.0)
    status, changed_id = store.add_snapshot(changed)
    assert status == "new"
    assert changed_id != first.id
    assert store.count_snapshots() == 2


def test_latest_and_previous(tmp_path):
    store = Store(tmp_path / "db.sqlite")
    store.add_snapshot(make_snapshot(4.0))
    store.add_snapshot(make_snapshot(6.0))

    latest = store.latest("routerai:deepseek/test")
    previous = store.previous("routerai:deepseek/test")
    assert latest is not None and previous is not None
    assert latest.cheapest_input().input_rub == 6.0
    assert previous.cheapest_input().input_rub == 4.0


def test_history(tmp_path):
    store = Store(tmp_path / "db.sqlite")
    store.add_snapshot(make_snapshot(4.0))
    store.add_snapshot(make_snapshot(5.0))
    store.add_snapshot(make_snapshot(6.0))

    history = store.history("routerai:deepseek/test", "Alpha")
    assert [row["input_rub"] for row in history] == [4.0, 5.0, 6.0]


def test_freshness(tmp_path):
    store = Store(tmp_path / "db.sqlite")
    assert not store.is_fresh("routerai:deepseek/test", timedelta(minutes=30))
    store.add_snapshot(make_snapshot())
    assert store.is_fresh("routerai:deepseek/test", timedelta(minutes=30))
    assert not store.is_fresh("routerai:deepseek/test", timedelta(seconds=0))


def test_latest_uses_measurement_time_not_arrival_time(tmp_path):
    store = Store(tmp_path / "db.sqlite")
    now = utcnow()
    # новый снимок пришёл раньше, старый — позже (store-and-forward)
    store.add_snapshot(make_snapshot(6.0, fetched_at=now))
    store.add_snapshot(make_snapshot(4.0, fetched_at=now - timedelta(hours=1)))
    store.add_snapshot(make_snapshot(3.0, fetched_at=now - timedelta(days=1)))

    latest = store.latest("routerai:deepseek/test")
    previous = store.previous("routerai:deepseek/test")
    assert latest is not None and latest.cheapest_input().input_rub == 6.0
    assert previous is not None and previous.cheapest_input().input_rub == 4.0


def test_peer_arrival_does_not_count_as_fresh_check(tmp_path):
    store = Store(tmp_path / "db.sqlite")
    old = make_snapshot(fetched_at=utcnow() - timedelta(days=1))
    store.add_snapshot(old, origin="peer")

    assert store.last_checked(old.model_key) is None
    assert not store.is_fresh(old.model_key, timedelta(minutes=30))

    # свежий замер пира уже полезен, даже если локально страницу не проверяли
    fresh = make_snapshot(5.0, fetched_at=utcnow())
    store.add_snapshot(fresh, origin="peer")
    assert store.is_fresh(fresh.model_key, timedelta(minutes=30))


def test_local_duplicate_marks_snapshot_checked(tmp_path):
    store = Store(tmp_path / "db.sqlite")
    snapshot = make_snapshot(fetched_at=utcnow() - timedelta(hours=2))
    store.add_snapshot(snapshot, origin="peer")
    assert not store.is_fresh(snapshot.model_key, timedelta(minutes=30))

    # тот же снимок подтверждён локальным парсингом: данные старые, проверка новая
    store.add_snapshot(snapshot, origin="local")
    assert store.is_fresh(snapshot.model_key, timedelta(minutes=30))


def test_history_returns_latest_rows_in_chronological_order(tmp_path):
    store = Store(tmp_path / "db.sqlite")
    now = utcnow()
    for index, price in enumerate((1.0, 2.0, 3.0, 4.0, 5.0)):
        store.add_snapshot(make_snapshot(price, fetched_at=now + timedelta(minutes=index)))

    history = store.history("routerai:deepseek/test", "Alpha", limit=2)
    assert [row["input_rub"] for row in history] == [4.0, 5.0]


def test_snapshots_since_uses_fetched_at(tmp_path):
    store = Store(tmp_path / "db.sqlite")
    now = utcnow()
    store.add_snapshot(make_snapshot(4.0, fetched_at=now - timedelta(days=2)))

    assert store.snapshots_since(now - timedelta(days=1)) == []

    store.add_snapshot(make_snapshot(5.0, fetched_at=now))
    assert len(store.snapshots_since(now - timedelta(days=1))) == 1


def test_models_registry(tmp_path):
    store = Store(tmp_path / "db.sqlite")
    store.add_snapshot(make_snapshot())
    models = store.models()
    assert len(models) == 1
    assert models[0]["title"] == "Test Model"
    assert models[0]["snapshots"] == 1


def test_provider_speeds_are_cached_with_age(tmp_path):
    store = Store(tmp_path / "db.sqlite")
    key = "routerai:deepseek/test"
    assert store.provider_speeds(key, ["1"]) == {}

    store.set_provider_speed(key, "1", "Alpha", 134.0)
    store.set_provider_speed(key, "2", "Beta", None)

    assert store.provider_speeds(key, ["1", "2", "3"]) == {"1": 134.0}
    # None тоже считается опрошенным — не дёргаем страницу каждый раз
    assert store.fresh_speed_ids(key, ["1", "2", "3"], timedelta(hours=12)) == {"1", "2"}
    assert store.fresh_speed_ids(key, ["1"], timedelta(seconds=0)) == set()
    # у другой модели своя скорость того же провайдера
    assert store.provider_speeds("routerai:other/model", ["1"]) == {}

    store.set_provider_speed(key, "1", "Alpha", 150.0)
    assert store.provider_speeds(key, ["1"]) == {"1": 150.0}


def test_early_speed_table_is_migrated(tmp_path):
    path = tmp_path / "db.sqlite"
    Store(path)
    with sqlite3.connect(path) as conn:
        conn.execute("DROP TABLE provider_speeds")
        conn.execute(
            "CREATE TABLE provider_speeds ("
            "endpoint_id TEXT PRIMARY KEY, provider TEXT NOT NULL, "
            "speed_tps REAL, checked_at TEXT NOT NULL)"
        )

    store = Store(path)
    assert store.provider_speeds("routerai:deepseek/test", ["1"]) == {}
    store.set_provider_speed("routerai:deepseek/test", "1", "Alpha", 42.0)
    assert store.provider_speeds("routerai:deepseek/test", ["1"]) == {"1": 42.0}

def test_peer_history_and_30_day_retention(tmp_path):
    store = Store(tmp_path / "db.sqlite")
    now = utcnow()
    store.record_peer("Alpha", "http://a:8787", source="прямое", seen_at=now - timedelta(days=2))
    store.record_peer("Alpha", "http://a:8787", source="прямое", seen_at=now)
    # тот же час не плодит историю
    store.record_peer("Alpha", "http://a:8787", source="прямое", seen_at=now)

    rows = store.peers()
    assert len(rows) == 1
    assert rows[0]["name"] == "Alpha"
    assert rows[0]["address"] == "http://a:8787"
    assert rows[0]["active_days"] == 2
    assert rows[0]["seen_hours"] == 2

    # старше 30 дней не храним
    store.record_peer("Old", "http://old:8787", seen_at=now - timedelta(days=31))
    assert [row["name"] for row in store.peers()] == ["Alpha"]


def test_peer_name_merges_folder_and_direct_sightings(tmp_path):
    store = Store(tmp_path / "db.sqlite")
    store.record_peer("Alpha", "", source="папка")
    store.record_peer("Alpha", "http://a:8787", source="прямое")

    rows = store.peers()
    assert len(rows) == 1
    assert rows[0]["address"] == "http://a:8787"
    assert rows[0]["source"] == "прямое"
