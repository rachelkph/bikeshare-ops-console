"""Read queries backing the REST API: live stations and per-station history.

Both functions only read; neither commits (the caller's connection may be
read-only as far as these are concerned). See "API shapes" in
docs/superpowers/plans/2026-11-28-phase-1a-operator-console.md.
"""

from __future__ import annotations

from datetime import datetime, timedelta

import psycopg

_LATEST_OK_POLL_SQL = (
    "SELECT polled_at, feed_last_updated FROM polls WHERE ok "
    "ORDER BY polled_at DESC LIMIT 1"
)

# A station's state is its highest-severity open alert's kind, else
# "inactive" (is_installed is False) or "ok". feed_stale alerts have no
# station, so they never affect a per-station state here.
#
# The top open alert per station comes from one set-based DISTINCT ON over
# the open rows, joined once. (A per-station LATERAL lookup re-scanned the
# whole exceptions table -- closed rows are never deleted -- once per
# station.)
_LIVE_SQL = """
SELECT s.station_id, s.name, s.lat, s.lon, s.capacity,
       l.bikes, l.ebikes, l.docks, l.is_installed, l.is_renting, l.is_returning,
       l.last_reported, a.kind
FROM station_latest l
JOIN stations s ON s.id = l.station
LEFT JOIN (
    SELECT DISTINCT ON (e.station) e.station, e.kind FROM exceptions e
    WHERE e.closed_at IS NULL AND e.station IS NOT NULL
    ORDER BY e.station, e.severity DESC, e.opened_at ASC
) a ON a.station = l.station
WHERE l.polled_at = %(polled_at)s
ORDER BY s.station_id
"""


def _station_json(row: tuple) -> dict:
    (
        station_id, name, lat, lon, capacity, bikes, ebikes, docks,
        is_installed, is_renting, is_returning, last_reported, alert_kind,
    ) = row
    if alert_kind is not None:
        state = alert_kind
    elif is_installed is False:
        state = "inactive"
    else:
        state = "ok"
    return {
        "station_id": station_id,
        "name": name,
        "lat": lat,
        "lon": lon,
        "capacity": capacity,
        "bikes": bikes,
        "ebikes": ebikes,
        "docks": docks,
        "is_installed": is_installed,
        "is_renting": is_renting,
        "is_returning": is_returning,
        "last_reported": last_reported.isoformat() if last_reported else None,
        "state": state,
    }


def live_stations(conn: psycopg.Connection) -> dict:
    """The ``/stations/live`` body.

    ``polled_at``/``feed_last_updated`` come from the newest ok poll (null
    when there has never been one). Only stations whose ``station_latest``
    row matches that poll's time are included, so a station absent from the
    latest poll drops off the list.
    """
    poll_row = conn.execute(_LATEST_OK_POLL_SQL).fetchone()
    if poll_row is None:
        return {"polled_at": None, "feed_last_updated": None, "stations": []}
    polled_at, feed_last_updated = poll_row
    rows = conn.execute(_LIVE_SQL, {"polled_at": polled_at}).fetchall()
    return {
        "polled_at": polled_at.isoformat(),
        "feed_last_updated": feed_last_updated.isoformat() if feed_last_updated else None,
        "stations": [_station_json(row) for row in rows],
    }


_STATION_LOOKUP_SQL = "SELECT id FROM stations WHERE station_id = %s"

_AS_OF_SQL = """
SELECT bikes, docks FROM station_snapshots
WHERE station = %(station)s AND polled_at <= %(window_start)s
ORDER BY polled_at DESC LIMIT 1
"""

_CHANGES_SQL = """
SELECT polled_at, bikes, docks FROM station_snapshots
WHERE station = %(station)s AND polled_at > %(window_start)s AND polled_at <= %(now)s
ORDER BY polled_at ASC
"""


def station_history(
    conn: psycopg.Connection, station_id: str, hours: int, *, now: datetime
) -> dict | None:
    """The up-to-6-hour history for one station, or ``None`` if unknown.

    The first point is the value as of the window start (the latest
    snapshot at or before ``now - hours``), omitted if no such snapshot
    exists. Every change strictly inside the window follows, ascending.
    """
    row = conn.execute(_STATION_LOOKUP_SQL, (station_id,)).fetchone()
    if row is None:
        return None
    station = row[0]
    window_start = now - timedelta(hours=hours)

    points: list[dict] = []
    as_of = conn.execute(
        _AS_OF_SQL, {"station": station, "window_start": window_start}
    ).fetchone()
    if as_of is not None:
        points.append({"t": window_start.isoformat(), "bikes": as_of[0], "docks": as_of[1]})

    changes = conn.execute(
        _CHANGES_SQL, {"station": station, "window_start": window_start, "now": now}
    ).fetchall()
    points.extend({"t": t.isoformat(), "bikes": bikes, "docks": docks} for t, bikes, docks in changes)

    return {"station_id": station_id, "points": points}
