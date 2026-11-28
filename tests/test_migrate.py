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
    } <= tables(db)


def test_migrate_is_idempotent(db):
    assert apply_migrations(db) == []


def test_snapshot_primary_key_rejects_duplicate(db):
    sid = db.execute("insert into stations (station_id) values ('a') returning id").fetchone()[0]
    sql = "insert into station_snapshots (station, polled_at, bikes, docks) values (%s, '2026-11-23T12:00Z', 1, 1)"
    db.execute(sql, (sid,))
    with pytest.raises(psycopg.errors.UniqueViolation):
        db.execute(sql, (sid,))
