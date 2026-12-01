from __future__ import annotations

from datetime import datetime, timedelta, timezone

from chooseproviders.models import age_seconds, fmt_age


def test_naive_time_is_treated_as_utc():
    naive = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(hours=2)
    assert 7100 < age_seconds(naive) < 7300
    assert fmt_age(naive) == "2 ч назад"


def test_age_buckets():
    now = datetime.now(timezone.utc)
    assert fmt_age(None) == "нет данных"
    assert fmt_age(now - timedelta(seconds=5)) == "5 с назад"
    assert fmt_age(now - timedelta(minutes=3)) == "3 мин назад"
    assert fmt_age(now - timedelta(days=2)) == "2 дн назад"
