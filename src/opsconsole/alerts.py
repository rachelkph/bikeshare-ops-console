"""Open, close, list, and acknowledge exception alerts.

``evaluate_alerts`` runs once per poll, after ``db.write_poll``, and keeps
the ``exceptions`` table in step with the rules in ``opsconsole.rules``.
Nothing here commits; the caller owns the transaction. See "Decisions this
plan fixes" in docs/superpowers/plans/2026-11-28-phase-1a-operator-console.md.
"""

from __future__ import annotations

from dataclasses import dataclass, fields, replace
from datetime import datetime, timedelta

import psycopg

from opsconsole.config import Settings
from opsconsole.rules import (
    SEVERITY,
    StationView,
    feed_is_stale,
    instant_alerts,
    raw_conditions,
)

# Key for one alert: (station id, kind); station is None only for feed_stale.
Key = tuple[int | None, str]


class AlertNotFound(LookupError):
    """No exception row has the given id."""


class AlertClosed(LookupError):
    """The exception exists but is already closed."""


@dataclass
class Alert:
    id: int
    station_id: str | None
    name: str | None
    kind: str
    severity: int
    opened_at: datetime
    acknowledged_at: datetime | None
    note: str | None
    reason: str

    def to_json(self) -> dict:
        return {
            "id": self.id,
            "station_id": self.station_id,
            "name": self.name,
            "kind": self.kind,
            "severity": self.severity,
            "opened_at": self.opened_at.isoformat(),
            "acknowledged_at": (
                self.acknowledged_at.isoformat() if self.acknowledged_at else None
            ),
            "note": self.note,
            "reason": self.reason,
        }


@dataclass
class AlertChanges:
    opened: int
    closed: int


def format_minutes(m: int) -> str:
    """Human-readable duration: "<1 min", "N min", "H h", or "H h M min"."""
    if m == 0:
        return "<1 min"
    if m < 60:
        return f"{m} min"
    hours, minutes = divmod(m, 60)
    if minutes == 0:
        return f"{hours} h"
    return f"{hours} h {minutes} min"


def reason_text(
    kind: str,
    *,
    minutes: int | None,
    drop: int | None,
    window: int,
    clearing: bool = False,
) -> str:
    """Operator-facing reason for an alert. ``minutes=None`` for stale means never reported.

    ``clearing`` (the condition is false and the clear timer is running)
    appends " · clearing". For empty/full, ``minutes`` is then the frozen
    length of the condition run that cleared; the other kinds have no
    meaningful number once their condition is false, so they say so instead.
    """
    if clearing:
        if kind in ("empty", "full"):
            return f"{reason_text(kind, minutes=minutes, drop=None, window=window)} · clearing"
        recovering = {
            "draining": "bikes recovering",
            "stale": "reporting again",
            "feed_stale": "feed updating again",
        }
        if kind not in recovering:
            raise ValueError(f"unknown alert kind {kind!r}")
        return f"{recovering[kind]} · clearing"
    if kind == "empty":
        return f"0 bikes for {format_minutes(minutes)} while renting"
    if kind == "full":
        return f"0 open docks for {format_minutes(minutes)} while returning"
    if kind == "draining":
        return f"lost {drop} bikes in {format_minutes(window)}"
    if kind == "stale":
        if minutes is None:
            return "no report ever received"
        return f"no report for {format_minutes(minutes)}"
    if kind == "feed_stale":
        return f"feed not updated for {format_minutes(minutes)}"
    raise ValueError(f"unknown alert kind {kind!r}")


# Stations present in this poll, with bikes as of polled_at - drain window.
_VIEWS_SQL = """
SELECT l.station, l.bikes, l.docks, l.is_installed, l.is_renting, l.is_returning,
       l.last_reported, x.bikes
FROM station_latest l
LEFT JOIN LATERAL (SELECT z.bikes FROM station_snapshots z
                   WHERE z.station = l.station AND z.polled_at <= %(then)s
                   ORDER BY z.polled_at DESC LIMIT 1) x ON true
WHERE l.polled_at = %(polled_at)s
"""


def _observed_then(
    conn: psycopg.Connection, then: datetime, poll_interval_seconds: int
) -> bool:
    """Whether an ok poll actually observed the fleet shortly before ``then``.

    Snapshots are change-only, so the as-of value at ``then`` assumes the
    last stored value held. After a polling gap that is a guess, and any
    station that changed during the gap would look like it drained. Trust
    the as-of value only if an ok poll landed in
    ``[then - 2 * poll_interval, then]``.
    """
    row = conn.execute(
        "SELECT EXISTS (SELECT 1 FROM polls WHERE ok AND polled_at BETWEEN %s AND %s)",
        (then - timedelta(seconds=2 * poll_interval_seconds), then),
    ).fetchone()
    return bool(row[0])


def _load_views(
    conn: psycopg.Connection, polled_at: datetime, window: timedelta, poll_interval_seconds: int
) -> list[StationView]:
    then = polled_at - window
    rows = conn.execute(_VIEWS_SQL, {"polled_at": polled_at, "then": then}).fetchall()
    views = [StationView(*row) for row in rows]
    if not _observed_then(conn, then, poll_interval_seconds):
        views = [replace(v, bikes_then=None) for v in views]
    return views


def _sync_conditions(
    conn: psycopg.Connection, polled_at: datetime, true_now: set[tuple[int, str]]
) -> dict[tuple[int, str], datetime]:
    """Make station_conditions hold exactly ``true_now``; return each one's ``since``.

    Rows already present keep their ``since``; new ones start at ``polled_at``.
    Conditions that are false now, or belong to stations absent from this
    poll, are deleted.
    """
    stations = [s for s, _ in true_now]
    kinds = [k for _, k in true_now]
    conn.execute(
        """
        DELETE FROM station_conditions c
        WHERE NOT EXISTS (SELECT 1 FROM unnest(%s::integer[], %s::text[]) AS t(station, kind)
                          WHERE t.station = c.station AND t.kind = c.kind)
        """,
        (stations, kinds),
    )
    conn.execute(
        """
        INSERT INTO station_conditions (station, kind, since)
        SELECT station, kind, %s FROM unnest(%s::integer[], %s::text[]) AS t(station, kind)
        ON CONFLICT (station, kind) DO NOTHING
        """,
        (polled_at, stations, kinds),
    )
    rows = conn.execute("SELECT station, kind, since FROM station_conditions").fetchall()
    return {(station, kind): since for station, kind, since in rows}


def evaluate_alerts(
    conn: psycopg.Connection,
    *,
    polled_at: datetime,
    feed_last_updated: datetime | None,
    settings: Settings,
) -> AlertChanges:
    """Open and close exceptions for the poll at ``polled_at``. Does not commit.

    An alert opens when its rule fires (empty/full only after their hold
    time). An open alert stays open while its condition is true (even
    before the hold time is met again); once the condition is false the
    clear timer starts, and the alert closes when the condition has stayed
    false for ``close_after_clear_minutes``. Alerts of stations absent from
    this poll, or reported as not installed, close immediately. Draining is not evaluated (bikes_then is
    None for every station) unless an ok poll observed the fleet within
    two poll intervals before the drain window's start.
    """
    s = settings
    views = _load_views(
        conn, polled_at, timedelta(minutes=s.drain_window_minutes), s.poll_interval_seconds
    )
    # Stations present and installed. An absent or uninstalled station's
    # alerts close immediately rather than waiting out the clear timer.
    present = {v.station for v in views if v.is_installed is not False}

    raw: set[tuple[int, str]] = set()
    instant: set[Key] = set()
    for v in views:
        raw.update((v.station, kind) for kind in raw_conditions(v))
        instant.update((v.station, kind) for kind in instant_alerts(v, polled_at, s))

    since = _sync_conditions(conn, polled_at, raw)
    hold = {
        "empty": timedelta(minutes=s.empty_after_minutes),
        "full": timedelta(minutes=s.full_after_minutes),
    }
    held: set[Key] = {key for key in raw if since[key] <= polled_at - hold[key[1]]}

    feed: set[Key] = set()
    if feed_is_stale(feed_last_updated, polled_at, s):
        feed.add((None, "feed_stale"))

    should_open = held | instant | feed  # rule fires: open if not already open
    still_true = set(raw) | instant | feed  # condition true: keeps an open alert open

    open_rows = conn.execute(
        "SELECT id, station, kind, clear_since FROM exceptions WHERE closed_at IS NULL"
    ).fetchall()
    open_keys: set[Key] = set()
    reset: list[int] = []
    start_clear: list[int] = []
    close: list[int] = []
    clear_after = timedelta(minutes=s.close_after_clear_minutes)
    for alert_id, station, kind, clear_since in open_rows:
        key = (station, kind)
        open_keys.add(key)
        if key in still_true:
            if clear_since is not None:
                reset.append(alert_id)
        elif station is not None and station not in present:
            close.append(alert_id)
        elif clear_since is None:
            start_clear.append(alert_id)
        elif clear_since <= polled_at - clear_after:
            close.append(alert_id)

    to_open = sorted(should_open - open_keys, key=lambda k: (k[0] or 0, k[1]))

    if reset:
        conn.execute(
            "UPDATE exceptions SET clear_since = NULL WHERE id = ANY(%s)", (reset,)
        )
    if start_clear:
        conn.execute(
            "UPDATE exceptions SET clear_since = %s WHERE id = ANY(%s)",
            (polled_at, start_clear),
        )
    if close:
        conn.execute(
            "UPDATE exceptions SET closed_at = %s WHERE id = ANY(%s)", (polled_at, close)
        )
    if to_open:
        conn.execute(
            """
            INSERT INTO exceptions (station, kind, severity, opened_at)
            SELECT station, kind, severity, %s
            FROM unnest(%s::integer[], %s::text[], %s::smallint[]) AS t(station, kind, severity)
            """,
            (
                polled_at,
                [k[0] for k in to_open],
                [k[1] for k in to_open],
                [SEVERITY[k[1]] for k in to_open],
            ),
        )
    return AlertChanges(opened=len(to_open), closed=len(close))


_DEFAULT_DRAIN_WINDOW: int = next(
    f.default for f in fields(Settings) if f.name == "drain_window_minutes"
)

# ``cs.start`` is, for an empty/full alert that is clearing, when the
# condition run that cleared at ``clear_since`` began: the first snapshot
# after the last one (before clear_since) where the condition was false.
# Snapshots are change-only and carry the flags, so a condition change
# always writes one; station_conditions has already dropped the row.
_ALERTS_SQL = """
SELECT e.id, s.station_id, s.name, e.kind, e.severity, e.opened_at, e.acknowledged_at,
       e.note, c.since, l.last_reported, l.bikes, x.bikes,
       (SELECT p.feed_last_updated FROM polls p WHERE p.ok
        ORDER BY p.polled_at DESC LIMIT 1),
       e.clear_since, cs.start
FROM exceptions e
LEFT JOIN stations s ON s.id = e.station
LEFT JOIN station_latest l ON l.station = e.station
LEFT JOIN station_conditions c ON c.station = e.station AND c.kind = e.kind
LEFT JOIN LATERAL (SELECT z.bikes FROM station_snapshots z
                   WHERE e.kind = 'draining' AND z.station = e.station
                     AND z.polled_at <= %(then)s
                   ORDER BY z.polled_at DESC LIMIT 1) x ON true
LEFT JOIN LATERAL (
    SELECT min(z.polled_at) AS start FROM station_snapshots z
    WHERE e.clear_since IS NOT NULL AND e.kind IN ('empty', 'full')
      AND z.station = e.station AND z.polled_at < e.clear_since
      AND z.polled_at > coalesce(
          (SELECT max(y.polled_at) FROM station_snapshots y
           WHERE y.station = e.station AND y.polled_at < e.clear_since
             AND NOT (y.is_installed IS NOT FALSE AND CASE e.kind
                      WHEN 'empty' THEN y.bikes = 0 AND coalesce(y.is_renting, false)
                      ELSE y.docks = 0 AND coalesce(y.is_returning, false) END)),
          '-infinity')
) cs ON true
WHERE e.closed_at IS NULL AND (%(id)s::bigint IS NULL OR e.id = %(id)s::bigint)
ORDER BY e.severity DESC, e.opened_at ASC, e.id ASC
"""


def _minutes_since(t: datetime, now: datetime) -> int:
    return max(0, int((now - t).total_seconds() // 60))


def _select_alerts(
    conn: psycopg.Connection, now: datetime, window_minutes: int, alert_id: int | None
) -> list[Alert]:
    rows = conn.execute(
        _ALERTS_SQL, {"then": now - timedelta(minutes=window_minutes), "id": alert_id}
    ).fetchall()
    alerts = []
    for (
        id_, station_id, name, kind, severity, opened_at, acked_at, note,
        since, last_reported, bikes_now, bikes_then, feed_last_updated,
        clear_since, run_start,
    ) in rows:
        minutes: int | None = None
        drop: int | None = None
        clearing = clear_since is not None
        if clearing:
            # Frozen at the moment the condition cleared, not growing.
            if kind in ("empty", "full"):
                minutes = _minutes_since(run_start or opened_at, clear_since)
        elif kind in ("empty", "full"):
            minutes = _minutes_since(since or opened_at, now)
        elif kind == "stale":
            minutes = None if last_reported is None else _minutes_since(last_reported, now)
        elif kind == "feed_stale":
            minutes = _minutes_since(feed_last_updated or opened_at, now)
        elif kind == "draining":
            if bikes_then is not None and bikes_now is not None:
                drop = max(0, bikes_then - bikes_now)
            else:
                drop = 0
        reason = reason_text(
            kind, minutes=minutes, drop=drop, window=window_minutes, clearing=clearing
        )
        alerts.append(
            Alert(id_, station_id, name, kind, severity, opened_at, acked_at, note, reason)
        )
    return alerts


def open_alerts(
    conn: psycopg.Connection, *, now: datetime, drain_window_minutes: int | None = None
) -> list[Alert]:
    """All open alerts, severity desc then opened_at asc, with reasons as of ``now``.

    ``drain_window_minutes`` defaults to the Settings default; pass the
    configured value when it differs.
    """
    window = drain_window_minutes or _DEFAULT_DRAIN_WINDOW
    return _select_alerts(conn, now, window, None)


def acknowledge(
    conn: psycopg.Connection,
    alert_id: int,
    note: str,
    *,
    now: datetime,
    drain_window_minutes: int | None = None,
) -> Alert:
    """Set acknowledged_at = now and note on an open alert (overwriting any earlier ack).

    Raises AlertNotFound for an unknown id and AlertClosed for a closed
    alert. Acknowledging never closes an alert. Does not commit.
    """
    row = conn.execute(
        "SELECT closed_at FROM exceptions WHERE id = %s FOR UPDATE", (alert_id,)
    ).fetchone()
    if row is None:
        raise AlertNotFound(alert_id)
    if row[0] is not None:
        raise AlertClosed(alert_id)
    conn.execute(
        "UPDATE exceptions SET acknowledged_at = %s, note = %s WHERE id = %s",
        (now, note, alert_id),
    )
    window = drain_window_minutes or _DEFAULT_DRAIN_WINDOW
    [alert] = _select_alerts(conn, now, window, alert_id)
    return alert
