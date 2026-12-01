from __future__ import annotations

from datetime import timedelta

from chooseproviders.models import utcnow
from chooseproviders.sync import schedule


def test_interval_is_10_to_20_minutes_and_stable():
    seed = "2026-11-29T03:00:00+00:00"
    first = schedule.interval_for("room", seed)
    assert schedule.MIN_INTERVAL <= first <= schedule.MAX_INTERVAL
    assert first == schedule.interval_for("room", seed)
    values = {schedule.interval_for("room", f"seed-{index}") for index in range(40)}
    assert len(values) > 5


def test_seed_key_is_same_instant_in_different_notations():
    canonical = "2026-11-29T03:00:00.000000"
    assert schedule.seed_key("2026-11-29T03:00:00Z") == canonical
    assert schedule.seed_key("2026-11-29T03:00:00+00:00") == canonical
    assert schedule.seed_key("2026-11-29T05:00:00+02:00") == canonical
    assert schedule.seed_key("start") == "start"


def test_election_is_deterministic_for_every_node():
    names = ["HOME-PC", "OFFICE-PC", "LAPTOP"]
    seed = "2026-11-29T03:00:00+00:00"
    chosen = schedule.top_name("room", seed, names)
    assert chosen in names
    # каждый узел, зная тот же список и время проверки, выбирает того же лидера
    for _ in range(5):
        assert schedule.top_name("room", seed, list(reversed(names))) == chosen


def test_next_parse_is_within_interval_and_never_in_the_past():
    now = utcnow()
    check = now - timedelta(minutes=3)
    target = schedule.next_at(check, "room", check.isoformat(), now)
    delta = (target - check).total_seconds()
    assert schedule.MIN_INTERVAL <= delta <= schedule.MAX_INTERVAL
    assert target > now


def test_overdue_check_parses_soon():
    now = utcnow()
    check = now - timedelta(hours=2)
    target = schedule.next_at(check, "room", check.isoformat(), now)
    assert timedelta(0) < target - now <= timedelta(seconds=60)


def test_plan_comparison_prefers_earlier_time():
    room = "room"
    seed = "seed"
    early = {"at": "2026-11-29T03:10:00+00:00", "owner": "A"}
    late = {"at": "2026-11-29T03:20:00+00:00", "owner": "B"}
    assert schedule.plan_is_better(early, late, room, seed)
    assert not schedule.plan_is_better(late, early, room, seed)
    assert schedule.plan_is_better(early, None, room, seed)
    assert not schedule.plan_is_better(None, early, room, seed)
