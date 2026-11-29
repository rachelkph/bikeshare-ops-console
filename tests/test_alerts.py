from datetime import UTC, datetime, timedelta

import pytest
from conftest import st

from opsconsole import db as db_module
from opsconsole.alerts import (
    AlertClosed,
    AlertNotFound,
    acknowledge,
    evaluate_alerts,
    format_minutes,
    open_alerts,
    reason_text,
)
from opsconsole.config import Settings

T = datetime(2026, 11, 28, 12, 0, tzinfo=UTC)
S = Settings.from_env({"DATABASE_URL": "x"})


def m(n):
    return timedelta(minutes=n)


def poll(db, t, statuses, feed=None):
    """ensure_stations + write_poll + record_poll(ok) + evaluate_alerts, at time t."""
    feed = t if feed is None else feed
    ids, _ = db_module.ensure_stations(db, [(s.station_id, None) for s in statuses])
    rows = db_module.write_poll(db, t, statuses, ids)
    db_module.record_poll(
        db,
        db_module.PollRecord(
            polled_at=t, ok=True, feed_last_updated=feed,
            stations_seen=len(statuses), rows_inserted=rows,
        ),
    )
    return evaluate_alerts(db, polled_at=t, feed_last_updated=feed, settings=S)


def all_exceptions(db):
    return db.execute(
        "SELECT s.station_id, e.kind, e.opened_at, e.closed_at, e.clear_since "
        "FROM exceptions e LEFT JOIN stations s ON s.id = e.station ORDER BY e.id"
    ).fetchall()


def test_empty_opens_only_after_hold(db):
    assert poll(db, T, [st("a", bikes=0, last=T)]).opened == 0
    assert poll(db, T + m(5), [st("a", bikes=0, last=T + m(5))]).opened == 0
    assert all_exceptions(db) == []
    changes = poll(db, T + m(10), [st("a", bikes=0, last=T + m(10))])
    assert changes.opened == 1 and changes.closed == 0
    assert all_exceptions(db) == [("a", "empty", T + m(10), None, None)]


def test_draining_opens_immediately(db):
    poll(db, T - m(30), [st("a", bikes=8, last=T - m(30))])
    assert all_exceptions(db) == []
    poll(db, T, [st("a", bikes=3, last=T)])
    assert all_exceptions(db) == [("a", "draining", T, None, None)]


def test_no_draining_after_poll_gap(db):
    # No ok poll near T-30: the stored 8 is days old, not an observed value.
    poll(db, T - timedelta(days=3), [st("a", bikes=8, last=T - timedelta(days=3))])
    poll(db, T, [st("a", bikes=3, last=T)])
    assert [r[1] for r in all_exceptions(db)] == []


def test_close_after_clear_with_reset(db):
    for k in (0, 5, 10):
        poll(db, T + m(k), [st("a", bikes=0, last=T + m(k))])
    assert all_exceptions(db) == [("a", "empty", T + m(10), None, None)]

    poll(db, T + m(15), [st("a", bikes=2, last=T + m(15))])
    assert all_exceptions(db) == [("a", "empty", T + m(10), None, T + m(15))]

    poll(db, T + m(20), [st("a", bikes=0, last=T + m(20))])
    assert all_exceptions(db) == [("a", "empty", T + m(10), None, None)]

    poll(db, T + m(25), [st("a", bikes=2, last=T + m(25))])
    poll(db, T + m(30), [st("a", bikes=2, last=T + m(30))])
    assert all_exceptions(db) == [("a", "empty", T + m(10), None, T + m(25))]

    changes = poll(db, T + m(35), [st("a", bikes=2, last=T + m(35))])
    assert changes.closed == 1
    assert all_exceptions(db) == [("a", "empty", T + m(10), T + m(35), T + m(25))]


def test_absent_station_closes_its_alerts(db):
    for k in (0, 10):
        poll(db, T + m(k), [st("a", last=T + m(k)), st("b", bikes=0, last=T + m(k))])
    assert [(r[0], r[1], r[3]) for r in all_exceptions(db)] == [("b", "empty", None)]

    changes = poll(db, T + m(15), [st("a", last=T + m(15))])
    assert changes.closed == 1
    assert [(r[0], r[1], r[3]) for r in all_exceptions(db)] == [("b", "empty", T + m(15))]
    rows = db.execute(
        "SELECT count(*) FROM station_conditions c JOIN stations s ON s.id = c.station "
        "WHERE s.station_id = 'b'"
    ).fetchone()
    assert rows == (0,)


def test_feed_stale_single_row(db):
    poll(db, T, [st("a", last=T)], feed=T - m(20))
    poll(db, T + m(5), [st("a", last=T + m(5))], feed=T - m(20))
    assert all_exceptions(db) == [(None, "feed_stale", T, None, None)]


def test_ack_sets_note_but_stays_open(db):
    poll(db, T - m(30), [st("a", bikes=8, last=T - m(30))])
    poll(db, T, [st("a", bikes=3, last=T)])
    [alert] = open_alerts(db, now=T)
    acked = acknowledge(db, alert.id, "truck en route", now=T + m(1))
    assert acked.id == alert.id
    assert acked.acknowledged_at == T + m(1) and acked.note == "truck en route"
    assert db.execute(
        "SELECT closed_at, acknowledged_at, note FROM exceptions WHERE id = %s", (alert.id,)
    ).fetchone() == (None, T + m(1), "truck en route")
    [listed] = open_alerts(db, now=T + m(2))
    assert listed.id == alert.id and listed.note == "truck en route"

    again = acknowledge(db, alert.id, "second look", now=T + m(3))
    assert again.acknowledged_at == T + m(3) and again.note == "second look"


def test_ack_unknown_and_closed_raise(db):
    with pytest.raises(AlertNotFound):
        acknowledge(db, 999, "x", now=T)

    for k in (0, 10):
        poll(db, T + m(k), [st("a", bikes=0, last=T + m(k))])
    [alert] = open_alerts(db, now=T + m(10))
    poll(db, T + m(15), [])  # station absent → closed
    with pytest.raises(AlertClosed):
        acknowledge(db, alert.id, "x", now=T + m(16))
    assert issubclass(AlertNotFound, LookupError) and issubclass(AlertClosed, LookupError)


def test_open_alerts_order(db):
    def at(k, a_bikes=0, b_bikes=3, c_bikes=8, feed=None):
        t = T + m(k)
        return poll(
            db, t,
            [st("a", bikes=a_bikes, last=t), st("b", bikes=b_bikes, last=t),
             st("c", bikes=c_bikes, last=t), st("d", last=None)],
            feed=feed,
        )

    at(-30)                       # a empty since T-30; d stale opens now
    at(-20, b_bikes=0)            # a's empty opens; b empty since T-20
    at(-10, b_bikes=0)            # b's empty opens
    at(0, b_bikes=0, c_bikes=3, feed=T - m(20))  # c draining, feed stale

    alerts = open_alerts(db, now=T)
    assert [(a.station_id, a.kind) for a in alerts] == [
        (None, "feed_stale"),
        ("a", "empty"),
        ("b", "empty"),
        ("c", "draining"),
        ("d", "stale"),
    ]
    assert [a.severity for a in alerts] == [4, 3, 3, 2, 1]
    assert [a.reason for a in alerts] == [
        "feed not updated for 20 min",
        "0 bikes for 30 min while renting",
        "0 bikes for 20 min while renting",
        "lost 5 bikes in 30 min",
        "no report ever received",
    ]
    feed_alert = alerts[0]
    assert feed_alert.name is None
    j = alerts[1].to_json()
    assert j["opened_at"] == (T - m(20)).isoformat() and j["acknowledged_at"] is None
    assert j["station_id"] == "a" and j["kind"] == "empty" and j["severity"] == 3


def test_full_and_stale_reasons(db):
    for k in (0, 10):
        poll(db, T + m(k), [st("a", docks=0, last=T - m(70))])
    alerts = open_alerts(db, now=T + m(12))
    assert [(a.kind, a.reason) for a in alerts] == [
        ("full", "0 open docks for 12 min while returning"),
        ("stale", "no report for 1 h 22 min"),
    ]


def test_reason_text():
    assert reason_text("empty", minutes=12, drop=None, window=30) == (
        "0 bikes for 12 min while renting"
    )
    assert reason_text("full", minutes=3, drop=None, window=30) == (
        "0 open docks for 3 min while returning"
    )
    assert reason_text("draining", minutes=0, drop=6, window=30) == "lost 6 bikes in 30 min"
    assert reason_text("stale", minutes=75, drop=None, window=30) == "no report for 1 h 15 min"
    assert reason_text("stale", minutes=None, drop=None, window=30) == "no report ever received"
    assert reason_text("feed_stale", minutes=18, drop=None, window=30) == (
        "feed not updated for 18 min"
    )


def test_uninstalled_station_closes_its_alerts_immediately(db):
    for k in (0, 10):
        poll(db, T + m(k), [st("a", bikes=0, last=T + m(k))])
    assert [(r[1], r[3]) for r in all_exceptions(db)] == [("empty", None)]

    changes = poll(db, T + m(15), [st("a", bikes=0, installed=False, last=T + m(15))])
    assert changes.closed == 1
    assert [(r[1], r[3]) for r in all_exceptions(db)] == [("empty", T + m(15))]
    assert open_alerts(db, now=T + m(15)) == []


def test_empty_reason_freezes_while_clearing(db):
    for k in (0, 5, 10):
        poll(db, T + m(k), [st("a", bikes=0, last=T + m(k))])
    [alert] = open_alerts(db, now=T + m(10))
    assert alert.reason == "0 bikes for 10 min while renting"

    poll(db, T + m(15), [st("a", bikes=2, last=T + m(15))])  # condition cleared at T+15
    for now in (T + m(15), T + m(19)):
        [alert] = open_alerts(db, now=now)
        assert alert.reason == "0 bikes for 15 min while renting · clearing"


def test_full_reason_freezes_while_clearing_after_a_reset(db):
    # full T..T+10 (opens at T+10), clears at T+15, full again at T+20
    # (a new condition run), clears again at T+30: frozen at 10 min.
    for k, docks in ((0, 0), (5, 0), (10, 0), (15, 3), (20, 0), (25, 0), (30, 3)):
        poll(db, T + m(k), [st("a", docks=docks, last=T + m(k))])
    [alert] = open_alerts(db, now=T + m(33))
    assert alert.reason == "0 open docks for 10 min while returning · clearing"


def test_draining_reason_while_clearing(db):
    poll(db, T - m(30), [st("a", bikes=8, last=T - m(30))])
    poll(db, T, [st("a", bikes=3, last=T)])
    [alert] = open_alerts(db, now=T)
    assert alert.reason == "lost 5 bikes in 30 min"

    poll(db, T + m(5), [st("a", bikes=8, last=T + m(5))])  # back up: clearing
    [alert] = open_alerts(db, now=T + m(5))
    assert alert.reason == "bikes recovering · clearing"


def test_stale_and_feed_stale_reasons_while_clearing(db):
    poll(db, T, [st("a", last=T - m(70))], feed=T - m(20))
    assert {a.kind for a in open_alerts(db, now=T)} == {"stale", "feed_stale"}
    poll(db, T + m(5), [st("a", last=T + m(5))], feed=T + m(5))
    reasons = {a.kind: a.reason for a in open_alerts(db, now=T + m(5))}
    assert reasons == {
        "stale": "reporting again · clearing",
        "feed_stale": "feed updating again · clearing",
    }


def test_draining_closes_via_clear_since(db):
    poll(db, T - m(30), [st("a", bikes=8, last=T - m(30))])
    poll(db, T, [st("a", bikes=3, last=T)])
    poll(db, T + m(5), [st("a", bikes=8, last=T + m(5))])
    assert all_exceptions(db) == [("a", "draining", T, None, T + m(5))]
    poll(db, T + m(10), [st("a", bikes=8, last=T + m(10))])
    assert all_exceptions(db) == [("a", "draining", T, None, T + m(5))]
    changes = poll(db, T + m(15), [st("a", bikes=8, last=T + m(15))])
    assert changes.closed == 1
    assert all_exceptions(db) == [("a", "draining", T, T + m(15), T + m(5))]


def test_stale_closes_via_clear_since(db):
    poll(db, T, [st("a", last=T - m(70))])
    assert all_exceptions(db) == [("a", "stale", T, None, None)]
    poll(db, T + m(5), [st("a", last=T + m(5))])
    assert all_exceptions(db) == [("a", "stale", T, None, T + m(5))]
    changes = poll(db, T + m(15), [st("a", last=T + m(15))])
    assert changes.closed == 1
    assert all_exceptions(db) == [("a", "stale", T, T + m(15), T + m(5))]


def test_feed_stale_closes_then_reopens_as_new_row(db):
    poll(db, T, [st("a", last=T)], feed=T - m(20))
    poll(db, T + m(5), [st("a", last=T + m(5))], feed=T + m(5))
    poll(db, T + m(15), [st("a", last=T + m(15))], feed=T + m(15))
    assert all_exceptions(db) == [(None, "feed_stale", T, T + m(15), T + m(5))]
    poll(db, T + m(40), [st("a", last=T + m(40))], feed=T + m(15))
    assert all_exceptions(db) == [
        (None, "feed_stale", T, T + m(15), T + m(5)),
        (None, "feed_stale", T + m(40), None, None),
    ]


def test_bikes_then_uses_value_holding_at_window_start(db):
    # 4 at T-40, 8 at T-35 (holds through T-30, the window start), 10 at T-10.
    # bikes_then is 8 (not 4, not 10): 8 -> 3 is a drop of 5, so draining.
    poll(db, T - m(40), [st("a", bikes=4, last=T - m(40))])
    poll(db, T - m(35), [st("a", bikes=8, last=T - m(35))])
    poll(db, T - m(30), [st("a", bikes=8, last=T - m(30))])
    poll(db, T - m(10), [st("a", bikes=10, last=T - m(10))])
    poll(db, T, [st("a", bikes=3, last=T)])
    [alert] = open_alerts(db, now=T)
    assert (alert.kind, alert.reason) == ("draining", "lost 5 bikes in 30 min")
    assert [r[1:3] for r in all_exceptions(db)] == [("draining", T)]


def test_reason_text_clearing():
    assert reason_text("empty", minutes=15, drop=None, window=30, clearing=True) == (
        "0 bikes for 15 min while renting · clearing"
    )
    assert reason_text("draining", minutes=None, drop=None, window=30, clearing=True) == (
        "bikes recovering · clearing"
    )


@pytest.mark.parametrize(
    "m,expected",
    [(0, "<1 min"), (1, "1 min"), (59, "59 min"), (60, "1 h"), (876, "14 h 36 min"), (1440, "24 h")],
)
def test_format_minutes(m, expected):
    assert format_minutes(m) == expected


def test_reason_text_uses_readable_durations():
    assert reason_text("empty", minutes=876, drop=None, window=30) == (
        "0 bikes for 14 h 36 min while renting"
    )
    assert reason_text("full", minutes=90, drop=None, window=30, clearing=True) == (
        "0 open docks for 1 h 30 min while returning · clearing"
    )
    assert reason_text("feed_stale", minutes=120, drop=None, window=30) == (
        "feed not updated for 2 h"
    )
