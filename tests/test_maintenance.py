import logging
from datetime import UTC, datetime, timedelta

import pytest
from conftest import st
from psycopg.pq import TransactionStatus
from psycopg.rows import namedtuple_row

from opsconsole import maintenance
from opsconsole.config import Settings
from opsconsole.db import PollRecord, ensure_stations, record_poll, write_poll
from opsconsole.maintenance import purge_snapshots, rollup_hourly, run_maintenance

pytestmark = pytest.mark.db

H = datetime(2026, 11, 23, 13, 0, tzinfo=UTC)


def poll_at(db, t, statuses):
    """ensure_stations + write_poll + record_poll(ok=True) for one poll, uncommitted."""
    ids, _ = ensure_stations(db, [(s.station_id, s.legacy_id) for s in statuses])
    write_poll(db, t, statuses, ids)
    record_poll(db, PollRecord(t, True))
    return ids


def hourly(db, station_id, hour):
    """The station_hourly row for station_id at hour, or None."""
    with db.cursor(row_factory=namedtuple_row) as cur:
        cur.execute(
            """
            SELECT h.* FROM station_hourly h
            JOIN stations s ON s.id = h.station
            WHERE s.station_id = %s AND h.hour = %s
            """,
            (station_id, hour),
        )
        return cur.fetchone()


def test_full_hour_empty(db):
    for k in range(12):
        poll_at(db, H + timedelta(minutes=5 * k), [st("a", bikes=0, renting=True)])
    poll_at(db, H + timedelta(hours=1), [st("a", bikes=0, renting=True)])
    rollup_hourly(db, start=H, end=H + timedelta(hours=1), interval_seconds=300)
    row = hourly(db, "a", H)
    assert row.minutes_empty == 60 and row.minutes_observed == 60 and row.min_bikes == 0


def test_gap_reduces_minutes_observed(db):
    for k in range(6):
        poll_at(db, H + timedelta(minutes=5 * k), [st("a")])
    poll_at(db, H + timedelta(minutes=90), [st("a")])
    rollup_hourly(db, start=H, end=H + timedelta(hours=1), interval_seconds=300)
    assert hourly(db, "a", H).minutes_observed == 35  # 5 x 300 s + one gap capped at 600 s


def test_uninstalled_station_not_rolled_up(db):
    poll_at(db, H, [st("a", installed=False)])
    rollup_hourly(db, start=H, end=H + timedelta(hours=1), interval_seconds=300)
    assert hourly(db, "a", H) is None


def test_rollup_is_idempotent(db):
    poll_at(db, H, [st("a")])
    for _ in range(2):
        rollup_hourly(db, start=H, end=H + timedelta(hours=1), interval_seconds=300)
    assert db.execute("select count(*) from station_hourly").fetchone()[0] == 1


def test_purge_keeps_newest_row_before_cutoff(db):
    poll_at(db, H - timedelta(days=100), [st("a", bikes=1)])
    poll_at(db, H - timedelta(days=95), [st("a", bikes=2)])
    assert purge_snapshots(db, cutoff=H - timedelta(days=90)) == 1
    assert db.execute("select bikes from station_snapshots").fetchall() == [(2,)]


def test_vanished_station_not_rolled_up_after_last_seen(db):
    # "a" and "b" both appear at H and H+5; after that only "a" keeps polling
    # through H+60. "b" is last seen (station_latest) at H+5, so it must stop
    # accruing rollup weight after that, even though its last snapshot is
    # still sitting there and every later poll still samples every station.
    poll_at(db, H, [st("a"), st("b")])
    poll_at(db, H + timedelta(minutes=5), [st("a"), st("b")])
    for m in range(10, 61, 5):
        poll_at(db, H + timedelta(minutes=m), [st("a")])

    rollup_hourly(db, start=H, end=H + timedelta(hours=1), interval_seconds=300)

    assert hourly(db, "b", H).minutes_observed == 10  # its 2 samples, 2 x 300 s
    assert hourly(db, "a", H).minutes_observed == 60


def test_run_maintenance_rolls_up_and_purges_then_commits(db):
    settings = Settings.from_env({"DATABASE_URL": "unused"})  # retention_days=90 default
    now = H + timedelta(hours=1, minutes=5)  # end truncates to H + 1h; H falls in [end-48h, end)

    poll_at(db, H, [st("a")])
    poll_at(db, H - timedelta(days=200), [st("b", bikes=1)])
    poll_at(db, H - timedelta(days=195), [st("b", bikes=2)])

    rolled_up, purged = run_maintenance(db, settings, now)
    assert db.info.transaction_status == TransactionStatus.IDLE  # committed

    # "b" was last seen 195 days before H (station_latest.polled_at), long
    # before the rollup window's start, so it gets no hour-H row; only "a"
    # (polled at H) does.
    assert (rolled_up, purged) == (1, 1)
    assert hourly(db, "a", H) is not None
    assert hourly(db, "b", H) is None
    assert db.execute(
        "select bikes from station_snapshots s join stations t on t.id = s.station "
        "where t.station_id = 'b'"
    ).fetchall() == [(2,)]


def test_run_maintenance_catches_up_after_a_five_day_gap(db):
    settings = Settings.from_env({"DATABASE_URL": "unused"})
    last_rolled = H - timedelta(days=5)
    # Polls every 30 minutes from the last rolled-up hour through H.
    t = last_rolled
    while t <= H + timedelta(minutes=30):
        poll_at(db, t, [st("a")])
        t += timedelta(minutes=30)
    rollup_hourly(
        db, start=last_rolled, end=last_rolled + timedelta(hours=1), interval_seconds=300
    )
    assert db.execute("select max(hour) from station_hourly").fetchone()[0] == last_rolled

    run_maintenance(db, settings, H + timedelta(hours=1, minutes=5))  # end = H + 1h

    hours = [
        r[0] for r in db.execute("select hour from station_hourly order by hour").fetchall()
    ]
    expected = [last_rolled + timedelta(hours=k) for k in range(5 * 24 + 1)]
    assert hours == expected  # every hour through H, not just the last 48


def test_purge_never_deletes_snapshots_newer_than_newest_rolled_up_hour(db):
    settings = Settings.from_env({"DATABASE_URL": "unused", "RETENTION_DAYS": "3"})
    early = H - timedelta(days=10)
    poll_at(db, early, [st("a", bikes=1)])
    rollup_hourly(db, start=early, end=early + timedelta(hours=1), interval_seconds=300)
    # Later, never-rolled-up snapshots (maintenance was down; they are also
    # older than the 3-day retention window, so no run can roll them up now).
    for k, bikes in enumerate([2, 3, 4], start=1):
        poll_at(db, early + timedelta(hours=k), [st("a", bikes=bikes)])

    rolled_up, purged = run_maintenance(db, settings, H)

    # Cutoff is early + 1h (end of the newest rolled-up hour), not H - 3 days:
    # only the bikes=1 row is before it, and it is the newest row before the
    # cutoff, so it is kept too.
    assert (rolled_up, purged) == (0, 0)
    assert [
        r[0] for r in db.execute("select bikes from station_snapshots order by polled_at")
    ] == [1, 2, 3, 4]


def test_purge_skipped_when_station_hourly_is_empty(db):
    settings = Settings.from_env({"DATABASE_URL": "unused"})
    poll_at(db, H - timedelta(days=200), [st("a", bikes=1)])
    poll_at(db, H - timedelta(days=195), [st("a", bikes=2)])

    rolled_up, purged = run_maintenance(db, settings, H)

    assert db.execute("select count(*) from station_hourly").fetchone()[0] == 0
    assert (rolled_up, purged) == (0, 0)
    assert db.execute("select count(*) from station_snapshots").fetchone()[0] == 2


def test_failed_forecast_purge_never_undoes_the_rollup(db, monkeypatch, caplog):
    settings = Settings.from_env({"DATABASE_URL": "unused"})
    now = H + timedelta(hours=1, minutes=5)
    poll_at(db, H, [st("a")])

    def boom(conn, cutoff):
        conn.execute("SELECT 1/0")  # a real DB error, inside the savepoint

    monkeypatch.setattr(maintenance, "purge_forecast", boom)
    with caplog.at_level(logging.WARNING, logger="opsconsole.maintenance"):
        rolled_up, _ = run_maintenance(db, settings, now)

    assert rolled_up == 1
    assert db.info.transaction_status == TransactionStatus.IDLE  # committed
    db.rollback()
    assert hourly(db, "a", H) is not None  # survived: it was committed
    assert any("forecast purge failed" in r.message for r in caplog.records)
