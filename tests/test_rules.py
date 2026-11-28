from datetime import UTC, datetime, timedelta

from opsconsole.config import Settings
from opsconsole.rules import StationView, feed_is_stale, instant_alerts, raw_conditions

NOW = datetime(2026, 11, 28, 12, 0, tzinfo=UTC)
S = Settings.from_env({"DATABASE_URL": "x"})


def v(**kw):
    return StationView(
        **{
            "station": 1,
            "bikes": 5,
            "docks": 5,
            "is_installed": True,
            "is_renting": True,
            "is_returning": True,
            "last_reported": NOW,
            "bikes_then": 5,
        }
        | kw
    )


def test_empty_needs_renting():
    assert raw_conditions(v(bikes=0)) == {"empty"}
    assert raw_conditions(v(bikes=0, is_renting=False)) == set()


def test_full_needs_returning():
    assert raw_conditions(v(docks=0)) == {"full"}
    assert raw_conditions(v(docks=0, is_returning=False)) == set()


def test_uninstalled_never_alerts():
    u = v(bikes=0, docks=0, is_installed=False, last_reported=None)
    assert raw_conditions(u) == set() and instant_alerts(u, NOW, S) == set()


def test_draining_threshold():
    assert "draining" in instant_alerts(v(bikes=3, bikes_then=8), NOW, S)
    assert "draining" not in instant_alerts(v(bikes=4, bikes_then=8), NOW, S)
    assert "draining" not in instant_alerts(v(bikes=3, bikes_then=None), NOW, S)


def test_stale():
    assert "stale" in instant_alerts(v(last_reported=NOW - timedelta(minutes=61)), NOW, S)
    assert "stale" in instant_alerts(v(last_reported=None), NOW, S)
    assert "stale" not in instant_alerts(v(last_reported=NOW - timedelta(minutes=59)), NOW, S)


def test_feed_is_stale():
    assert feed_is_stale(NOW - timedelta(minutes=16), NOW, S) and not feed_is_stale(
        NOW - timedelta(minutes=14), NOW, S
    )
    assert feed_is_stale(None, NOW, S)
