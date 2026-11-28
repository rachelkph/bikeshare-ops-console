"""Database connection and write helpers.

None of the write functions in this module commit; the caller owns the
transaction.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime

import psycopg

from opsconsole.feed import StationInfo, StationStatus


def connect(url: str) -> psycopg.Connection:
    """Open a connection with autocommit off and the session TimeZone set to UTC."""
    return psycopg.connect(url, autocommit=False, options="-c TimeZone=UTC")


def ensure_stations(
    conn: psycopg.Connection, stations: Iterable[tuple[str, str | None]]
) -> tuple[dict[str, int], set[str]]:
    """Insert placeholder rows for any station_id not already known.

    Returns a mapping of station_id -> id for every input station_id (whether
    newly inserted or already present), and the set of station_ids that were
    newly inserted by this call.
    """
    items = list(stations)
    if not items:
        return {}, set()

    unique_ids = [sid for sid, _ in items]
    existing = {
        row[0]
        for row in conn.execute(
            "SELECT station_id FROM stations WHERE station_id = ANY(%s)",
            (unique_ids,),
        ).fetchall()
    }
    new = {sid for sid in unique_ids if sid not in existing}

    # Insert only the ids not already present. Postgres evaluates the
    # identity default before checking ON CONFLICT, so inserting every
    # station on every poll would burn one identity value per station per
    # poll even when nothing is inserted (and eventually overflow the
    # column). ON CONFLICT stays as a guard against a concurrent insert.
    to_insert: dict[str, str | None] = {}
    for sid, legacy_id in items:
        if sid in new and sid not in to_insert:
            to_insert[sid] = legacy_id
    if to_insert:
        with conn.cursor() as cur:
            cur.executemany(
                "INSERT INTO stations (station_id, legacy_id) VALUES (%s, %s) "
                "ON CONFLICT (station_id) DO NOTHING",
                list(to_insert.items()),
            )

    rows = conn.execute(
        "SELECT station_id, id FROM stations WHERE station_id = ANY(%s)",
        (unique_ids,),
    ).fetchall()
    ids = dict(rows)
    return ids, new


def upsert_station_info(conn: psycopg.Connection, infos: Sequence[StationInfo]) -> int:
    """Upsert station metadata by station_id, bumping updated_at. Returns rows touched."""
    sql = """
        INSERT INTO stations (station_id, legacy_id, name, short_name, lat, lon, capacity,
                               region_id, updated_at)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, now())
        ON CONFLICT (station_id) DO UPDATE SET
            legacy_id = EXCLUDED.legacy_id,
            name = EXCLUDED.name,
            short_name = EXCLUDED.short_name,
            lat = EXCLUDED.lat,
            lon = EXCLUDED.lon,
            capacity = EXCLUDED.capacity,
            region_id = EXCLUDED.region_id,
            updated_at = EXCLUDED.updated_at
    """
    touched = 0
    for info in infos:
        cur = conn.execute(
            sql,
            (
                info.station_id,
                info.legacy_id,
                info.name,
                info.short_name,
                info.lat,
                info.lon,
                info.capacity,
                info.region_id,
            ),
        )
        touched += cur.rowcount
    return touched


def write_poll(
    conn: psycopg.Connection,
    polled_at: datetime,
    statuses: Sequence[StationStatus],
    ids: Mapping[str, int],
) -> int:
    """Write a poll's station statuses, inserting a snapshot row only for changed stations.

    Compares each status against station_latest (ignoring last_reported, which
    changes on its own schedule) before station_latest is overwritten with the
    new values. Returns the number of snapshot rows inserted.

    Raises KeyError naming the station_id if a status's station_id is not in
    ``ids``.
    """
    statuses = list(statuses)
    for status in statuses:
        if status.station_id not in ids:
            raise KeyError(status.station_id)

    with conn.cursor() as cur:
        cur.execute("CREATE TEMP TABLE incoming (LIKE station_latest) ON COMMIT DROP")

        with cur.copy(
            "COPY incoming (station, polled_at, last_reported, bikes, ebikes, docks, "
            "bikes_disabled, docks_disabled, is_installed, is_renting, is_returning) "
            "FROM STDIN"
        ) as copy:
            for status in statuses:
                copy.write_row(
                    (
                        ids[status.station_id],
                        polled_at,
                        status.last_reported,
                        status.bikes,
                        status.ebikes,
                        status.docks,
                        status.bikes_disabled,
                        status.docks_disabled,
                        status.is_installed,
                        status.is_renting,
                        status.is_returning,
                    )
                )

        inserted = cur.execute(
            """
            INSERT INTO station_snapshots (station, polled_at, last_reported, bikes, ebikes,
                   docks, bikes_disabled, docks_disabled, is_installed, is_renting, is_returning)
            SELECT i.station, i.polled_at, i.last_reported, i.bikes, i.ebikes, i.docks,
                   i.bikes_disabled, i.docks_disabled, i.is_installed, i.is_renting,
                   i.is_returning
            FROM incoming i
            LEFT JOIN station_latest l USING (station)
            WHERE l.station IS NULL
               OR (i.bikes, i.ebikes, i.docks, i.bikes_disabled, i.docks_disabled,
                   i.is_installed, i.is_renting, i.is_returning)
                  IS DISTINCT FROM
                  (l.bikes, l.ebikes, l.docks, l.bikes_disabled, l.docks_disabled,
                   l.is_installed, l.is_renting, l.is_returning)
            """
        ).rowcount

        cur.execute(
            """
            INSERT INTO station_latest (station, polled_at, last_reported, bikes, ebikes, docks,
                   bikes_disabled, docks_disabled, is_installed, is_renting, is_returning)
            SELECT station, polled_at, last_reported, bikes, ebikes, docks, bikes_disabled,
                   docks_disabled, is_installed, is_renting, is_returning
            FROM incoming
            ON CONFLICT (station) DO UPDATE SET
                polled_at = EXCLUDED.polled_at,
                last_reported = EXCLUDED.last_reported,
                bikes = EXCLUDED.bikes,
                ebikes = EXCLUDED.ebikes,
                docks = EXCLUDED.docks,
                bikes_disabled = EXCLUDED.bikes_disabled,
                docks_disabled = EXCLUDED.docks_disabled,
                is_installed = EXCLUDED.is_installed,
                is_renting = EXCLUDED.is_renting,
                is_returning = EXCLUDED.is_returning
            """
        )

        # Drop explicitly rather than relying on ON COMMIT DROP: the caller
        # may call write_poll again before committing this transaction.
        cur.execute("DROP TABLE incoming")

    return inserted


@dataclass
class PollRecord:
    polled_at: datetime
    ok: bool
    feed_last_updated: datetime | None = None
    stations_seen: int | None = None
    rows_inserted: int | None = None
    duration_ms: int | None = None
    error: str | None = None


def record_poll(conn: psycopg.Connection, rec: PollRecord) -> None:
    """Record one poll attempt, successful or not."""
    conn.execute(
        """
        INSERT INTO polls (polled_at, feed_last_updated, ok, stations_seen, rows_inserted,
                            duration_ms, error)
        VALUES (%s, %s, %s, %s, %s, %s, %s)
        """,
        (
            rec.polled_at,
            rec.feed_last_updated,
            rec.ok,
            rec.stations_seen,
            rec.rows_inserted,
            rec.duration_ms,
            rec.error,
        ),
    )


def region_station_ids(conn: psycopg.Connection, region_id: str) -> set[str]:
    """Return the station_ids currently assigned to region_id."""
    rows = conn.execute(
        "SELECT station_id FROM stations WHERE region_id = %s", (region_id,)
    ).fetchall()
    return {row[0] for row in rows}
