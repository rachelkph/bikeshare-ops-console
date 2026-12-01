"""The poll cycle and the supervised loop that runs it forever.

``run_once`` performs a single fetch-parse-write cycle against an already
open database connection and httpx client, and never raises: any failure is
recorded as a failed poll and returned. ``run_forever`` owns the connection
and client lifecycle and repeats ``run_once`` (or a substitute, for testing)
on a fixed interval, reconnecting whenever the connection breaks.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import httpx
import psycopg

from opsconsole import alerts, db, feed
from opsconsole.config import Settings
from opsconsole.db import PollRecord
from opsconsole.forecast import store as forecast_store

logger = logging.getLogger(__name__)

POLL_CHANNEL = "poll_done"


def utcnow() -> datetime:
    return datetime.now(UTC)


@dataclass
class PollerState:
    """Mutable state carried between poll cycles."""

    last_info_refresh: datetime | None = None


def _info_due(state: PollerState, polled_at: datetime, settings: Settings) -> bool:
    if state.last_info_refresh is None:
        return True
    return polled_at - state.last_info_refresh >= timedelta(hours=settings.info_refresh_hours)


def run_once(
    conn: psycopg.Connection,
    client: httpx.Client,
    settings: Settings,
    state: PollerState,
    *,
    now: Callable[[], datetime] = utcnow,
    sleep: Callable[[float], None] = time.sleep,
) -> PollRecord:
    """Run one poll cycle. Never raises; failures are recorded and returned."""
    polled_at = now().replace(microsecond=0)
    start = time.monotonic()
    duplicates = 0
    skipped = 0
    alerts_opened: int | None = None
    alerts_closed: int | None = None
    forecast_warnings: int | None = None

    try:
        status_payload = feed.fetch_json(
            client, settings.status_url, max_retries=settings.max_retries, sleep=sleep
        )
        feed_status = feed.parse_status(status_payload)
        duplicates = feed_status.duplicates
        skipped = feed_status.skipped

        ids, new = db.ensure_stations(
            conn, [(s.station_id, s.legacy_id) for s in feed_status.stations]
        )

        if new or _info_due(state, polled_at, settings):
            try:
                info_payload = feed.fetch_json(
                    client, settings.info_url, max_retries=settings.max_retries, sleep=sleep
                )
                feed_info = feed.parse_info(info_payload)
                # A savepoint: a DB error writing station info (e.g. a bad
                # value in the feed) must not abort the whole poll's
                # transaction, or write_poll/record_poll/commit below would
                # all fail with a misleading InFailedSqlTransaction error.
                with conn.transaction():
                    db.upsert_station_info(conn, feed_info.stations)
                state.last_info_refresh = polled_at
            except Exception as exc:  # noqa: BLE001 - any info-refresh failure is non-fatal
                logger.warning("station info refresh failed: %s: %s", type(exc).__name__, exc)

        statuses = feed_status.stations
        if settings.region_id is not None:
            region_ids = db.region_station_ids(conn, settings.region_id)
            statuses = [s for s in statuses if s.station_id in region_ids]

        rows_inserted = db.write_poll(conn, polled_at, statuses, ids)

        try:
            # A savepoint: a rules bug or a transient DB error evaluating
            # alerts must not abort the whole poll's transaction, or the
            # notify/record_poll/commit below would all fail.
            with conn.transaction():
                changes = alerts.evaluate_alerts(
                    conn,
                    polled_at=polled_at,
                    feed_last_updated=feed_status.last_updated,
                    settings=settings,
                )
            alerts_opened, alerts_closed = changes.opened, changes.closed
        except Exception as exc:  # noqa: BLE001 - any rule failure is non-fatal
            logger.warning("alert evaluation failed: %s: %s", type(exc).__name__, exc)

        try:
            # A savepoint, like alerts above: a forecasting bug or a
            # transient DB error must not abort the whole poll's
            # transaction, or the notify/record_poll/commit below would
            # all fail.
            with conn.transaction():
                predict_result = forecast_store.predict_and_record(conn, polled_at)
            forecast_warnings = predict_result.warnings
        except Exception as exc:  # noqa: BLE001 - any forecast failure is non-fatal
            logger.warning("forecast prediction failed: %s: %s", type(exc).__name__, exc)

        conn.execute(
            "SELECT pg_notify(%s, %s)",
            (POLL_CHANNEL, json.dumps({"polled_at": polled_at.isoformat()})),
        )

        rec = PollRecord(
            polled_at=polled_at,
            ok=True,
            feed_last_updated=feed_status.last_updated,
            stations_seen=len(statuses),
            rows_inserted=rows_inserted,
            duration_ms=int((time.monotonic() - start) * 1000),
        )
        db.record_poll(conn, rec)
        conn.commit()
        # No heartbeat here: it is sent by `check-staleness` (see __main__),
        # so that it also stops when the feed freezes or the DB is down.

    except Exception as exc:
        logger.exception("poll failed")
        try:
            conn.rollback()
        except Exception:
            logger.exception("rollback after failed poll also failed")

        error = f"{type(exc).__name__}: {exc}"[:500]
        rec = PollRecord(
            polled_at=polled_at,
            ok=False,
            duration_ms=int((time.monotonic() - start) * 1000),
            error=error,
        )
        try:
            db.record_poll(conn, rec)
            conn.commit()
        except Exception:
            logger.exception("failed to record the failed poll")

    logger.info(
        "poll %s: stations_seen=%s rows_inserted=%s duplicates=%d skipped=%d "
        "feed_last_updated=%s duration_ms=%s alerts_opened=%s alerts_closed=%s "
        "forecast_warnings=%s",
        "ok" if rec.ok else "failed",
        rec.stations_seen,
        rec.rows_inserted,
        duplicates,
        skipped,
        rec.feed_last_updated,
        rec.duration_ms,
        alerts_opened,
        alerts_closed,
        forecast_warnings,
    )
    return rec


def run_forever(
    settings: Settings,
    *,
    stop: threading.Event | None = None,
    cycle: Callable[..., PollRecord] = run_once,
    connect: Callable[[str], psycopg.Connection] = db.connect,
    _interval_override: float | None = None,
) -> None:
    """Run ``cycle`` every ``settings.poll_interval_seconds`` until ``stop`` is set.

    Reconnects to the database whenever the connection is closed, broken, or
    an exception escapes ``cycle``. Cycles never overlap: each one finishes
    (or fails) before the next starts.
    """
    if stop is None:
        stop = threading.Event()
    interval = settings.poll_interval_seconds if _interval_override is None else _interval_override

    client = feed.make_client(settings)
    state = PollerState()
    conn: psycopg.Connection | None = None

    while not stop.is_set():
        if conn is None:
            try:
                conn = connect(settings.database_url)
            except Exception:
                logger.exception("failed to connect to the database; will retry")
                if stop.wait(interval):
                    break
                continue

        start = time.monotonic()
        try:
            cycle(conn, client, settings, state)
        except Exception:
            logger.exception("poll cycle raised an unhandled exception")
            try:
                conn.close()
            except Exception:
                logger.exception("error closing connection after a failed cycle")
            conn = None
        else:
            if conn.closed or conn.broken:
                try:
                    conn.close()
                except Exception:
                    logger.exception("error closing a broken connection")
                conn = None

        # Always wait out the rest of the interval, including after an
        # exception: reconnecting happens lazily on the next tick, but we
        # never hammer the database or feed with a tight retry loop.
        elapsed = time.monotonic() - start
        stop.wait(max(0.0, interval - elapsed))
