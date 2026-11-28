"""Hourly rollup and snapshot retention.

Neither ``rollup_hourly`` nor ``purge_snapshots`` commits; the caller owns
the transaction. ``run_maintenance`` is the one entry point that commits.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta

import psycopg

from opsconsole.config import Settings

logger = logging.getLogger(__name__)

_ROLLUP_SQL = """
WITH p AS (
  SELECT polled_at,
         LEAST(COALESCE(EXTRACT(EPOCH FROM LEAD(polled_at) OVER (ORDER BY polled_at) - polled_at),
                        %(iv)s), 2 * %(iv)s) AS w
  FROM polls WHERE ok AND polled_at >= %(start)s          -- no end bound here, so the
)                                                          -- last in-range poll sees its real next poll
, pr AS (SELECT * FROM p WHERE polled_at < %(end)s)
SELECT s.id, date_trunc('hour', p.polled_at) AS hour,
       (SUM(x.bikes * p.w) / SUM(p.w))::real,
       MIN(x.bikes)::smallint,
       (SUM(x.docks * p.w) / SUM(p.w))::real,
       MIN(x.docks)::smallint,
       LEAST(60, ROUND(SUM(p.w) FILTER (WHERE x.bikes = 0 AND x.is_renting) / 60))::smallint,
       LEAST(60, ROUND(SUM(p.w) FILTER (WHERE x.docks = 0 AND x.is_returning) / 60))::smallint,
       LEAST(60, ROUND(SUM(p.w) / 60))::smallint
FROM pr p CROSS JOIN stations s
JOIN station_latest l ON l.station = s.id AND p.polled_at <= l.polled_at
JOIN LATERAL (SELECT * FROM station_snapshots z
              WHERE z.station = s.id AND z.polled_at <= p.polled_at
              ORDER BY z.polled_at DESC LIMIT 1) x ON true
WHERE x.is_installed IS DISTINCT FROM false
GROUP BY 1, 2
"""

_UPSERT_SQL = """
INSERT INTO station_hourly (station, hour, avg_bikes, min_bikes, avg_docks, min_docks,
       minutes_empty, minutes_full, minutes_observed)
""" + _ROLLUP_SQL + """
ON CONFLICT (station, hour) DO UPDATE SET
    avg_bikes = EXCLUDED.avg_bikes,
    min_bikes = EXCLUDED.min_bikes,
    avg_docks = EXCLUDED.avg_docks,
    min_docks = EXCLUDED.min_docks,
    minutes_empty = EXCLUDED.minutes_empty,
    minutes_full = EXCLUDED.minutes_full,
    minutes_observed = EXCLUDED.minutes_observed
"""


def rollup_hourly(
    conn: psycopg.Connection, *, start: datetime, end: datetime, interval_seconds: int
) -> int:
    """Upsert station_hourly for whole UTC hours in [start, end). Idempotent.

    Samples each station's state at every successful poll, weighting each
    poll by the time until the next successful poll (capped at
    ``2 * interval_seconds``; a poll with no later successful poll gets
    ``interval_seconds``), and attributes the weight to the poll's hour.
    Stations with no snapshot row as of a poll, or whose latest snapshot as
    of that poll has ``is_installed = false``, are skipped for that poll.
    A station is also skipped for any poll after the last poll at which it
    was still present in the feed (``station_latest.polled_at``), so a
    station that vanishes from the feed stops accruing rollup rows instead
    of being rolled up forever with frozen, stale values. (A station that
    is briefly absent and then reappears is still counted during the gap,
    since ``station_latest`` only records its most recent appearance.)
    """
    cur = conn.execute(
        _UPSERT_SQL,
        {"iv": interval_seconds, "start": start, "end": end},
    )
    return cur.rowcount


def purge_snapshots(conn: psycopg.Connection, *, cutoff: datetime) -> int:
    """Delete station_snapshots rows with polled_at < cutoff.

    Keeps each station's newest row before the cutoff, so state as of the
    cutoff can still be reconstructed. Returns the number of rows deleted.
    """
    cur = conn.execute(
        """
        DELETE FROM station_snapshots z
        WHERE z.polled_at < %(cutoff)s
          AND z.polled_at < (
              SELECT MAX(z2.polled_at) FROM station_snapshots z2
              WHERE z2.station = z.station AND z2.polled_at < %(cutoff)s
          )
        """,
        {"cutoff": cutoff},
    )
    return cur.rowcount


def run_maintenance(
    conn: psycopg.Connection, settings: Settings, now: datetime
) -> tuple[int, int]:
    """Roll up the 48 completed hours before now, purge old snapshots, and commit.

    Returns (rows rolled up, rows purged).
    """
    end = now.replace(minute=0, second=0, microsecond=0)
    start = end - timedelta(hours=48)
    cutoff = now - timedelta(days=settings.retention_days)

    rolled_up = rollup_hourly(
        conn, start=start, end=end, interval_seconds=settings.poll_interval_seconds
    )
    purged = purge_snapshots(conn, cutoff=cutoff)
    conn.commit()

    logger.info("maintenance: rolled_up=%d purged=%d", rolled_up, purged)
    return rolled_up, purged
