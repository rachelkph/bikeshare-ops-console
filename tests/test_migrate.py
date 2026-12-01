import psycopg
import pytest

from opsconsole.migrate import apply_migrations

pytestmark = pytest.mark.db


def tables(conn):
    rows = conn.execute("select tablename from pg_tables where schemaname='public'").fetchall()
    return {r[0] for r in rows}


def test_migrate_creates_tables(db):
    assert {
        "stations",
        "polls",
        "station_latest",
        "station_snapshots",
        "station_hourly",
        "schema_migrations",
        "exceptions",
        "station_conditions",
        "delivery_metrics",
        "render_acks",
        "forecast_profile",
        "forecast_meta",
        "forecast_warnings",
        "forecast_events",
    } <= tables(db)


def test_migrate_is_idempotent(db):
    assert apply_migrations(db) == []


def test_snapshot_primary_key_rejects_duplicate(db):
    sid = db.execute("insert into stations (station_id) values ('a') returning id").fetchone()[0]
    sql = "insert into station_snapshots (station, polled_at, bikes, docks) values (%s, '2026-11-23T12:00Z', 1, 1)"
    db.execute(sql, (sid,))
    with pytest.raises(psycopg.errors.UniqueViolation):
        db.execute(sql, (sid,))


def _insert_exception(conn, station, kind, closed_at=None, opened_at="2026-11-23T12:00Z"):
    conn.execute(
        "insert into exceptions (station, kind, severity, opened_at, closed_at) "
        "values (%s, %s, 1, %s, %s)",
        (station, kind, opened_at, closed_at),
    )


def test_exceptions_one_open_per_station_kind(db):
    sid = db.execute("insert into stations (station_id) values ('a') returning id").fetchone()[0]
    db.commit()
    _insert_exception(db, sid, "empty")
    db.commit()
    with pytest.raises(psycopg.errors.UniqueViolation):
        _insert_exception(db, sid, "empty")
    db.rollback()

    # Close the first, then a new open row for the same station+kind is fine.
    db.execute(
        "update exceptions set closed_at = '2026-11-23T13:00Z' where station = %s and kind = 'empty'",
        (sid,),
    )
    _insert_exception(db, sid, "empty", opened_at="2026-11-23T13:05Z")
    db.commit()


def test_feed_stale_requires_null_station(db):
    sid = db.execute("insert into stations (station_id) values ('a') returning id").fetchone()[0]
    db.commit()
    with pytest.raises(psycopg.errors.CheckViolation):
        _insert_exception(db, sid, "feed_stale")
    db.rollback()

    with pytest.raises(psycopg.errors.CheckViolation):
        _insert_exception(db, None, "empty")
    db.rollback()


def test_two_open_feed_stale_rejected(db):
    _insert_exception(db, None, "feed_stale")
    with pytest.raises(psycopg.errors.UniqueViolation):
        _insert_exception(db, None, "feed_stale")
    db.rollback()
