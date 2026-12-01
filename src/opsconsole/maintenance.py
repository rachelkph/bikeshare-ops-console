"""Hourly rollup and snapshot retention.

Neither ``rollup_hourly`` nor ``purge_snapshots`` commits; the caller owns
the transaction. ``run_maintenance`` is the one entry point that commits.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta

import psycopg

from opsconsole.config import Settings
from opsconsole.forecast.store import FORECAST_RETENTION_DAYS, purge_forecast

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


def _hour_floor(t: datetime) -> datetime:
    return t.replace(minute=0, second=0, microsecond=0)


def _hour_ceil(t: datetime) -> datetime:
    floor = _hour_floor(t)
    return floor if floor == t else floor + timedelta(hours=1)


def rollup_window(
    conn: psycopg.Connection, now: datetime, retention_days: int
) -> tuple[datetime, datetime] | None:
    """The [start, end) range of whole hours the next maintenance run rolls up.

    ``end`` is ``now`` truncated to the hour. ``start`` re-rolls at least the
    48 hours before ``end`` (so late-arriving polls near the boundary get
    counted), and reaches further back to catch up on every hour since the
    newest hour already in ``station_hourly`` (or, if that table is empty,
    since the first successful poll), so a maintenance outage longer than
    48 hours loses nothing. ``start`` is never earlier than the first whole
    hour inside the retention window, since snapshots older than that may
    already have been purged. Returns None when there are no successful
    polls at all.
    """
    end = _hour_floor(now)
    newest_hour, first_ok = conn.execute(
        "SELECT (SELECT max(hour) FROM station_hourly), "
        "(SELECT min(polled_at) FROM polls WHERE ok)"
    ).fetchone()
    if first_ok is None:
        return None

    catch_up_from = (
        newest_hour + timedelta(hours=1) if newest_hour is not None else _hour_floor(first_ok)
    )
    start = min(end - timedelta(hours=48), catch_up_from)
    start = max(start, _hour_ceil(now - timedelta(days=retention_days)))
    return start, end


def purge_cutoff(
    conn: psycopg.Connection, now: datetime, retention_days: int
) -> datetime | None:
    """The snapshot purge cutoff, or None if nothing may be purged yet.

    ``now - retention_days``, but never later than the end of the newest
    rolled-up hour, so snapshots that have not been rolled up into
    ``station_hourly`` yet are never deleted. None when ``station_hourly``
    is empty (nothing has been rolled up, so nothing is safe to delete).
    """
    newest_hour = conn.execute("SELECT max(hour) FROM station_hourly").fetchone()[0]
    if newest_hour is None:
        return None
    return min(now - timedelta(days=retention_days), newest_hour + timedelta(hours=1))


def run_maintenance(
    conn: psycopg.Connection, settings: Settings, now: datetime
) -> tuple[int, int]:
    """Roll up completed hours (see ``rollup_window``), purge old snapshots
    (see ``purge_cutoff``), purge forecast warnings and events older than
    ``FORECAST_RETENTION_DAYS`` (in a savepoint: a failure there is logged
    and never undoes the rollup), and commit.

    Returns (rows rolled up, snapshot rows purged).
    """
    rolled_up = 0
    window = rollup_window(conn, now, settings.retention_days)
    if window is not None:
        start, end = window
        rolled_up = rollup_hourly(
            conn, start=start, end=end, interval_seconds=settings.poll_interval_seconds
        )

    purged = 0
    cutoff = purge_cutoff(conn, now, settings.retention_days)
    if cutoff is not None:
        purged = purge_snapshots(conn, cutoff=cutoff)
    forecast_purged = None
    try:
        # A savepoint: a failed forecast purge rolls back only itself, never
        # the rollup and snapshot purge above.
        with conn.transaction():
            forecast_purged = purge_forecast(
                conn, now - timedelta(days=FORECAST_RETENTION_DAYS)
            )
    except Exception as exc:  # noqa: BLE001 - logged; the rollup still commits
        logger.warning("forecast purge failed: %s: %s", type(exc).__name__, exc)
    conn.commit()

    logger.info(
        "maintenance: rolled_up=%d purged=%d forecast_purged=%s window=%s purge_cutoff=%s",
        rolled_up,
        purged,
        forecast_purged,
        f"{window[0].isoformat()}..{window[1].isoformat()}" if window else None,
        cutoff.isoformat() if cutoff else None,
    )
    return rolled_up, purged


@dataclass
class StalenessResult:
    ok: bool
    message: str


def check_staleness(
    conn: psycopg.Connection, now: datetime, stale_after_minutes: int
) -> StalenessResult:
    """Check whether the collection is up to date as of ``now``. Read-only.

    Not ok when there is no successful poll, when the newest successful
    poll is older than ``stale_after_minutes``, or when that poll's
    ``feed_last_updated`` is older than ``stale_after_minutes`` (the feed
    itself has stopped updating even though polling succeeds).
    """
    threshold = timedelta(minutes=stale_after_minutes)
    row = conn.execute(
        "SELECT polled_at, feed_last_updated FROM polls WHERE ok "
        "ORDER BY polled_at DESC LIMIT 1"
    ).fetchone()

    if row is None:
        return StalenessResult(False, "no successful poll has been recorded")

    polled_at, feed_last_updated = row
    poll_age = now - polled_at
    if poll_age > threshold:
        return StalenessResult(
            False,
            f"last successful poll was {poll_age} ago, older than the "
            f"{stale_after_minutes}m threshold",
        )

    if feed_last_updated is not None:
        feed_age = now - feed_last_updated
        if feed_age > threshold:
            return StalenessResult(
                False,
                f"feed's last_updated was {feed_age} ago, older than the "
                f"{stale_after_minutes}m threshold",
            )

    return StalenessResult(True, "fresh")


def collection_report(conn: psycopg.Connection) -> dict:
    """Summarize the collection so far. Read-only.

    ``change_ratio`` is ``sum(rows_inserted) / candidate_rows`` over
    successful polls, or ``None`` when ``candidate_rows`` is zero or NULL
    (no successful polls recorded).

    Delivery metrics (each None when there are no rows): ``poll_to_render_p95_ms``
    is the 95th percentile of ``render_acks.poll_to_render_ms``;
    ``freshness_p50_s`` is the median of the per-poll median freshness and
    ``freshness_p95_s`` the 95th percentile of the per-poll p95 freshness in
    ``delivery_metrics``. Percentiles are ``percentile_cont`` (interpolated).
    """
    row = conn.execute(
        """
        SELECT
            (SELECT count(*) FROM station_snapshots) AS snapshots,
            min(polled_at) AS first_polled_at,
            max(polled_at) AS last_polled_at,
            count(*) FILTER (WHERE ok) AS polls_ok,
            count(*) FILTER (WHERE NOT ok) AS polls_failed,
            sum(stations_seen) FILTER (WHERE ok) AS candidate_rows,
            sum(rows_inserted) FILTER (WHERE ok) AS rows_inserted
        FROM polls
        """
    ).fetchone()
    (
        snapshots,
        first_polled_at,
        last_polled_at,
        polls_ok,
        polls_failed,
        candidate_rows,
        rows_inserted,
    ) = row

    change_ratio = rows_inserted / candidate_rows if candidate_rows else None

    poll_to_render_p95_ms, freshness_p50_s, freshness_p95_s = conn.execute(
        """
        SELECT
            (SELECT percentile_cont(0.95) WITHIN GROUP (ORDER BY poll_to_render_ms)
             FROM render_acks),
            (SELECT percentile_cont(0.5) WITHIN GROUP (ORDER BY freshness_p50_s)
             FROM delivery_metrics),
            (SELECT percentile_cont(0.95) WITHIN GROUP (ORDER BY freshness_p95_s)
             FROM delivery_metrics)
        """
    ).fetchone()

    return {
        "snapshots": snapshots,
        "first_polled_at": first_polled_at,
        "last_polled_at": last_polled_at,
        "polls_ok": polls_ok,
        "polls_failed": polls_failed,
        "candidate_rows": candidate_rows,
        "change_ratio": change_ratio,
        "poll_to_render_p95_ms": poll_to_render_p95_ms,
        "freshness_p50_s": freshness_p50_s,
        "freshness_p95_s": freshness_p95_s,
    }
