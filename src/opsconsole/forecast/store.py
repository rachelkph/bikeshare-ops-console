"""Loader for the forecast profile built offline by the DuckDB pipeline (Task 3),
and the live read path that turns it into per-poll run-out warnings (Task 4).

``load_profile`` is the only entry point for loading a build: it replaces
``forecast_profile`` and the ``forecast_meta`` keys in one transaction, so a
partial or malformed build never leaves the tables in a mixed state.

``predict_and_record`` is the live read path, called once per poll: it reads
the current profile and threshold, computes a ``Risk`` for every eligible
(station, kind) pair, and records the ones at or above threshold.

``score_due`` (Task 5) scores warnings whose 30-minute window has closed and
records run-out events, every 5 minutes from ``check-staleness``;
``track_record`` turns those into the public hit / miss rates, which
``refresh_track_record`` stores once per scoring run (and per profile load)
for the API to read back with ``stored_track_record``; and
``purge_forecast`` drops rows past the retention window. The definitions
match the offline backtest (``scripts/forecast/backtest.py``).
"""

from __future__ import annotations

import csv
import json
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo

import psycopg
from psycopg.types.json import Jsonb

from opsconsole.config import Settings
from opsconsole.forecast.model import (
    HORIZON_MINUTES,
    Risk,
    eta_minutes,
    run_out_probability,
    slot_of,
)

_REQUIRED_META_KEYS = ("threshold", "profile_built_at")

_PROFILE_COLUMNS = (
    "station_id",
    "day_type",
    "slot",
    "n",
    "bikes_drop_ge",
    "docks_drop_ge",
    "bikes_net_median",
    "docks_net_median",
)


class ProfileLoadError(Exception):
    """Raised when ``meta_json`` is missing a required key. Nothing is loaded."""


@dataclass(frozen=True)
class LoadResult:
    rows: int
    unknown_stations: int


def load_profile(
    conn: psycopg.Connection,
    profile_csv: Path,
    meta_json: Path,
    now: datetime | None = None,
) -> LoadResult:
    """Replace ``forecast_profile`` and ``forecast_meta`` from a build's output.

    ``profile_csv`` columns: ``station_id`` (feed UUID), ``day_type``,
    ``slot``, ``n``, ``bikes_drop_ge``, ``docks_drop_ge`` (Postgres array
    literals, e.g. ``"{0.1,0.2,...}"``), ``bikes_net_median``,
    ``docks_net_median``. Rows whose ``station_id`` isn't in ``stations``
    are skipped and counted in ``unknown_stations``.

    ``meta_json`` must have top-level ``threshold`` (number) and
    ``profile_built_at`` (ISO string) keys; ``forecast_meta.backtest`` is
    set to the whole decoded object. A missing required key raises
    ``ProfileLoadError`` before anything is touched. The stored track
    record is refreshed (``refresh_track_record`` at ``now``, default the
    current time) in the same transaction, so new backtest numbers show up
    right away.

    Everything else happens in one transaction: a bad CSV (e.g. a
    drop_ge array of the wrong length, caught by forecast_profile's CHECK
    constraint) rolls back the whole load, leaving the previous profile and
    meta rows untouched.

    Rows are inserted ordered by ``(day_type, slot, station)``, so the rows
    one poll reads (a single slot) sit on a few adjacent pages. The DELETE
    leaves the previous build's rows as dead tuples, so run ``VACUUM
    forecast_profile`` after a reload (see docs/forecast-backtest.md).
    """
    meta = json.loads(meta_json.read_text())
    missing = [key for key in _REQUIRED_META_KEYS if key not in meta]
    if missing:
        raise ProfileLoadError(f"meta_json missing required key(s): {', '.join(missing)}")

    try:
        with conn.cursor() as cur:
            cur.execute(
                "CREATE TEMP TABLE forecast_profile_incoming ("
                "  station_id text, day_type smallint, slot smallint, n int,"
                "  bikes_drop_ge real[], docks_drop_ge real[],"
                "  bikes_net_median real, docks_net_median real"
                ") ON COMMIT DROP"
            )

            with (
                open(profile_csv, newline="") as f,
                cur.copy(
                    f"COPY forecast_profile_incoming ({', '.join(_PROFILE_COLUMNS)}) "
                    "FROM STDIN"
                ) as copy,
            ):
                reader = csv.DictReader(f)
                for row in reader:
                    copy.write_row(tuple(row[col] for col in _PROFILE_COLUMNS))

            unknown_stations = cur.execute(
                "SELECT count(*) FROM forecast_profile_incoming i "
                "LEFT JOIN stations s ON s.station_id = i.station_id "
                "WHERE s.id IS NULL"
            ).fetchone()[0]

            cur.execute("DELETE FROM forecast_profile")
            cur.execute(
                "INSERT INTO forecast_profile (station, day_type, slot, n, "
                "bikes_drop_ge, docks_drop_ge, bikes_net_median, docks_net_median) "
                "SELECT s.id, i.day_type, i.slot, i.n, i.bikes_drop_ge, i.docks_drop_ge, "
                "i.bikes_net_median, i.docks_net_median "
                "FROM forecast_profile_incoming i "
                "JOIN stations s ON s.station_id = i.station_id "
                "ORDER BY i.day_type, i.slot, s.id"
            )
            rows = cur.rowcount

            cur.execute(
                "INSERT INTO forecast_meta (key, value) VALUES "
                "('threshold', %s), ('backtest', %s), ('profile_built_at', %s) "
                "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value",
                (
                    Jsonb(meta["threshold"]),
                    Jsonb(meta),
                    Jsonb(meta["profile_built_at"]),
                ),
            )

            cur.execute("DROP TABLE forecast_profile_incoming")

        refresh_track_record(conn, now or datetime.now(UTC))
    except Exception:
        conn.rollback()
        raise

    conn.commit()
    return LoadResult(rows=rows, unknown_stations=unknown_stations)


# forecast_meta key: the polled_at of the latest poll predicted successfully
# (warnings or not). /api/forecast compares it with the latest ok poll.
PREDICTED_AT_KEY = "predicted_at"


@dataclass(frozen=True)
class PredictResult:
    warnings: int
    eligible: int
    no_bucket: int
    status: Literal["ok", "no_profile"]


_PREDICT_SQL = """
SELECT l.station, l.bikes, l.docks, l.is_installed, l.is_renting, l.is_returning,
       p.bikes_drop_ge, p.docks_drop_ge, p.bikes_net_median, p.docks_net_median
FROM station_latest l
LEFT JOIN forecast_profile p
  ON p.station = l.station AND p.day_type = %(day_type)s AND p.slot = %(slot)s
"""

_INSERT_WARNING_SQL = """
INSERT INTO forecast_warnings (made_at, station, kind, probability, eta_minutes, current)
VALUES (%s, %s, %s, %s, %s, %s)
ON CONFLICT (station, kind, made_at) DO NOTHING
"""


def predict_and_record(conn: psycopg.Connection, polled_at: datetime) -> PredictResult:
    """Compute and record run-out warnings for the poll at ``polled_at``.

    Reads ``threshold`` from ``forecast_meta`` and, in one query, the profile
    row for the current ``(day_type, slot)`` (``model.slot_of``) joined
    against ``station_latest``. A station with no profile row for that
    bucket is counted in ``no_bucket`` and skipped entirely (both kinds);
    with no ``threshold`` meta at all, nothing is read or written and the
    status is ``"no_profile"``.

    Otherwise, each kind is checked against the eligibility rule in the
    Global Constraints doc (mirrors ``rules.raw_conditions``): ``bikes``
    needs ``is_installed is not False and is_renting``, ``docks`` needs
    ``is_installed is not False and is_returning``. Every (station, kind)
    pair that passes counts toward ``eligible``, whether or not it ends up
    warned; a station already at zero for that kind is never forecast
    (excluded after the eligibility count, before any warning).

    A warning is recorded when ``round(probability, 4) >= threshold``: the
    profile's drop_ge arrays are Postgres ``real`` (float4), so an exact
    share like 0.7 round-trips as ~0.69999998, and the rounding keeps that
    from silently missing the threshold it was built to hit.

    Each warning stores the count it was made from (``current``), not the
    reason text; the API rebuilds the reason from that. Inserts are batched
    in one ``executemany`` and are idempotent on
    ``(station, kind, made_at)`` via ``ON CONFLICT DO NOTHING``, so a retried
    call after a partial failure never raises or duplicates rows. On
    success (status ``"ok"``, even with no warnings) its last write sets
    ``forecast_meta['predicted_at']`` to ``polled_at``, so the API can tell
    "nothing at risk" from a failed prediction. Does not commit; the caller
    owns the transaction (the poller runs it in a savepoint).
    """
    meta_row = conn.execute("SELECT value FROM forecast_meta WHERE key = 'threshold'").fetchone()
    if meta_row is None:
        return PredictResult(warnings=0, eligible=0, no_bucket=0, status="no_profile")
    threshold = float(meta_row[0])

    day_type, slot = slot_of(polled_at)
    rows = conn.execute(_PREDICT_SQL, {"day_type": day_type, "slot": slot}).fetchall()

    eligible = 0
    no_bucket = 0
    risks: list[Risk] = []
    for (
        station,
        bikes,
        docks,
        is_installed,
        is_renting,
        is_returning,
        bikes_drop_ge,
        docks_drop_ge,
        bikes_net_median,
        docks_net_median,
    ) in rows:
        if bikes_drop_ge is None:  # no forecast_profile row for this bucket
            no_bucket += 1
            continue

        for kind, current, eligible_flag, drop_ge, net_median in (
            ("bikes", bikes, is_renting, bikes_drop_ge, bikes_net_median),
            ("docks", docks, is_returning, docks_drop_ge, docks_net_median),
        ):
            if is_installed is False or not eligible_flag:
                continue
            eligible += 1
            if current <= 0:  # already empty/full: never forecast
                continue
            probability = run_out_probability(current, [float(x) for x in drop_ge])
            if round(probability, 4) < threshold:
                continue
            risks.append(
                Risk(
                    station=station,
                    kind=kind,
                    probability=probability,
                    eta_minutes=eta_minutes(current, float(net_median)),
                    current=current,
                )
            )

    if risks:
        with conn.cursor() as cur:
            cur.executemany(
                _INSERT_WARNING_SQL,
                [
                    (polled_at, r.station, r.kind, r.probability, r.eta_minutes, r.current)
                    for r in risks
                ],
            )

    # Last, so a failure anywhere above (rolled back by the caller's
    # savepoint) never marks this poll as predicted.
    conn.execute(
        "INSERT INTO forecast_meta (key, value) VALUES (%s, %s) "
        "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value",
        (PREDICTED_AT_KEY, Jsonb(polled_at.isoformat())),
    )
    return PredictResult(warnings=len(risks), eligible=eligible, no_bucket=no_bucket, status="ok")


# --- Scoring, run-out events, track record, retention (Task 5) ---------------

HORIZON = timedelta(minutes=HORIZON_MINUTES)
# A window is scored only this long after it closes, so the poll at its end
# (and the snapshot rows it wrote) is committed before we look.
SCORE_GRACE = timedelta(minutes=5)
# Fewer ok polls than this in a 30-minute window (6 expected) = unscored.
MIN_POLLS_IN_WINDOW = 5
# One scoring run covers at most this much new time, so catching up after an
# outage is spread over several cheap runs instead of one long one.
MAX_SCORE_SPAN = timedelta(hours=6)
FORECAST_RETENTION_DAYS = 30
LIVE_AFTER = timedelta(days=7)
TZ = ZoneInfo("America/New_York")

# forecast_meta key: every window ending at or before this instant has been
# processed (warnings scored, events recorded). Not touched by load_profile.
_CURSOR_KEY = "scored_through"

LABELS = {
    "backtest": "Tested on past data",
    "live": "Last 7 days",
    "none": "No track record yet",
}


def backtest_label(backtest: dict) -> str:
    """"Tested on past data (Jun–Sep 2026)", from the backtest's ``test`` window.

    ``test`` is ``[start, end)`` as ISO dates, so the last month named is the
    one holding the day before ``end``. Without a readable window the label
    names no dates at all.
    """
    try:
        start_text, end_text = backtest["test"]
        first = date.fromisoformat(start_text)
        last = date.fromisoformat(end_text) - timedelta(days=1)
    except (KeyError, TypeError, ValueError):
        return LABELS["backtest"]
    if first > last:
        return LABELS["backtest"]
    if (first.year, first.month) == (last.year, last.month):
        span = f"{first:%b %Y}"
    elif first.year == last.year:
        span = f"{first:%b}–{last:%b %Y}"
    else:
        span = f"{first:%b %Y}–{last:%b %Y}"
    return f"{LABELS['backtest']} ({span})"


@dataclass(frozen=True)
class ScoreResult:
    hits: int
    false_alarms: int
    unscored: int
    events: int


# Warnings whose window (made_at, made_at + 30 min] closed in (lo, hi].
# Unscored first (coverage), so a run-out seen through a gap never counts.
_SCORE_WARNINGS_SQL = """
WITH due AS (
  SELECT w.station, w.kind, w.made_at, w.made_at + %(horizon)s AS win_end
  FROM forecast_warnings w
  WHERE w.outcome IS NULL
    AND w.made_at > %(lo)s - %(horizon)s AND w.made_at <= %(hi)s - %(horizon)s
),
judged AS (
  SELECT d.station, d.kind, d.made_at,
    CASE
      WHEN (SELECT count(*) FROM polls p
            WHERE p.ok AND p.polled_at > d.made_at AND p.polled_at <= d.win_end)
           < %(min_polls)s
        OR l.last_reported IS NULL
        OR l.last_reported < d.win_end - %(stale)s
        THEN 'unscored'
      WHEN EXISTS (SELECT 1 FROM station_snapshots z
                   WHERE z.station = d.station
                     AND z.polled_at > d.made_at AND z.polled_at <= d.win_end
                     AND CASE d.kind WHEN 'bikes' THEN z.bikes ELSE z.docks END = 0)
        OR (SELECT CASE d.kind WHEN 'bikes' THEN z.bikes ELSE z.docks END
            FROM station_snapshots z
            WHERE z.station = d.station AND z.polled_at <= d.made_at
            ORDER BY z.polled_at DESC LIMIT 1) = 0
        THEN 'hit'
      ELSE 'false_alarm'
    END AS outcome
  FROM due d
  LEFT JOIN station_latest l ON l.station = d.station
)
UPDATE forecast_warnings w
SET outcome = j.outcome, scored_at = %(now)s
FROM judged j
WHERE w.station = j.station AND w.kind = j.kind AND w.made_at = j.made_at
RETURNING w.outcome
"""

# Run-out events at snapshot rows in (lo, hi]: an eligible kind (judged from
# that row's flags) at 0 whose previous snapshot row had it > 0.
_RECORD_EVENTS_SQL = """
INSERT INTO forecast_events (station, kind, occurred_at, warned, outcome)
SELECT z.station, k.kind, z.polled_at,
  EXISTS (SELECT 1 FROM forecast_warnings w
          WHERE w.station = z.station AND w.kind = k.kind
            AND w.made_at >= z.polled_at - %(horizon)s AND w.made_at < z.polled_at),
  CASE
    WHEN (SELECT count(*) FROM polls p
          WHERE p.ok AND p.polled_at >= z.polled_at - %(horizon)s AND p.polled_at < z.polled_at)
         < %(min_polls)s
      OR z.last_reported IS NULL
      OR z.last_reported < z.polled_at - %(stale)s
      THEN 'unscored'
    ELSE 'scored'
  END
FROM station_snapshots z
CROSS JOIN LATERAL (VALUES ('bikes', z.bikes, z.is_renting),
                           ('docks', z.docks, z.is_returning)) AS k(kind, value, open_flag)
JOIN LATERAL (SELECT p.bikes, p.docks FROM station_snapshots p
              WHERE p.station = z.station AND p.polled_at < z.polled_at
              ORDER BY p.polled_at DESC LIMIT 1) prev ON true
WHERE z.polled_at > %(lo)s AND z.polled_at <= %(hi)s
  AND z.is_installed IS NOT FALSE AND k.open_flag IS TRUE
  AND k.value = 0
  AND CASE k.kind WHEN 'bikes' THEN prev.bikes ELSE prev.docks END > 0
ON CONFLICT (station, kind, occurred_at) DO NOTHING
RETURNING outcome
"""


def score_due(
    conn: psycopg.Connection,
    now: datetime,
    station_stale_minutes: int = Settings.station_stale_minutes,
) -> ScoreResult:
    """Score warnings whose window has closed and record run-out events.

    A cursor in ``forecast_meta`` (``scored_through``) marks how far this
    has got; each call handles windows ending in (cursor, new cursor], where
    the new cursor is ``now - 5 min`` (at most 6 hours past the old one).
    With no cursor yet, it starts at the first warning ever made, so
    tracking begins when forecasting does. Everything is a bounded range
    or an indexed lookup, so a 5-minute run stays cheap.

    Warning (window ``(made_at, made_at + 30 min]``):

    - ``unscored``: fewer than 5 ok polls in the window, or the station's
      ``last_reported`` (from ``station_latest``) older than
      ``station_stale_minutes`` at the window end;
    - ``hit``: the kind's value is 0 at any point in the window, including a
      0 carried in from the last snapshot row at or before ``made_at``
      (snapshots are change-only);
    - ``false_alarm``: otherwise.

    Event: a snapshot row whose kind is 0, eligible by that row's flags
    (``is_installed is not false`` and renting / returning), where the
    station's previous row had it > 0. ``warned`` if a warning for that
    station and kind has ``made_at`` in ``[occurred_at - 30 min,
    occurred_at)``; ``unscored`` by the same coverage rule over that
    interval, using the event row's own ``last_reported``.

    Only rows with ``outcome IS NULL`` are updated and events go in with
    ``ON CONFLICT DO NOTHING``, so reruns are harmless. Does not commit.
    """
    hi = now - SCORE_GRACE
    row = conn.execute(
        "SELECT value FROM forecast_meta WHERE key = %s", (_CURSOR_KEY,)
    ).fetchone()
    if row is not None:
        lo = datetime.fromisoformat(row[0])
    else:
        lo = conn.execute("SELECT min(made_at) FROM forecast_warnings").fetchone()[0]
        if lo is None:  # nothing forecast yet: nothing to score, no cursor
            return ScoreResult(0, 0, 0, 0)
    hi = min(hi, lo + MAX_SCORE_SPAN)
    if hi <= lo:
        return ScoreResult(0, 0, 0, 0)

    params = {
        "lo": lo,
        "hi": hi,
        "now": now,
        "horizon": HORIZON,
        "stale": timedelta(minutes=station_stale_minutes),
        "min_polls": MIN_POLLS_IN_WINDOW,
    }
    outcomes = [r[0] for r in conn.execute(_SCORE_WARNINGS_SQL, params).fetchall()]
    events = conn.execute(_RECORD_EVENTS_SQL, params).fetchall()
    conn.execute(
        "INSERT INTO forecast_meta (key, value) VALUES (%s, %s) "
        "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value",
        (_CURSOR_KEY, Jsonb(hi.isoformat())),
    )
    return ScoreResult(
        hits=outcomes.count("hit"),
        false_alarms=outcomes.count("false_alarm"),
        unscored=outcomes.count("unscored"),
        events=len(events),
    )


def _rate(num: int, den: int) -> float | None:
    return round(num / den, 4) if den else None


def track_record(conn: psycopg.Connection, now: datetime, days: int = 7) -> dict:
    """The public track record: live numbers, or the backtest's until there are 7 days.

    ``source`` is ``"live"`` once some warning scored ``hit`` or
    ``false_alarm`` was made at least 7 days before ``now``; the rates then
    cover warnings made and events occurring in the last ``days`` days:

    - ``hit_rate`` = hits / ``checked`` (warnings scored hit or false alarm);
    - ``miss_rate`` = scored events with no warning / scored events;
    - ``unscored`` / ``events_unscored`` = warnings / events that could not
      be scored (shown, never dropped); warnings still waiting for their
      window to close are not counted;
    - ``daily``: per America/New_York date with any scored or unscored
      warning, ``{"date", "hit_rate", "checked"}``.

    Otherwise it is ``"backtest"`` with the backtest summary's numbers
    (``forecast_meta.backtest``) and ``daily: []``, or ``"none"`` with
    everything null when there is no backtest either. Rates are rounded to
    4 places, like the backtest's.
    """
    meta = dict(
        conn.execute(
            "SELECT key, value FROM forecast_meta WHERE key IN ('threshold', 'backtest')"
        ).fetchall()
    )
    threshold = meta.get("threshold")

    live = conn.execute(
        "SELECT EXISTS (SELECT 1 FROM forecast_warnings "
        "WHERE outcome IN ('hit', 'false_alarm') AND made_at <= %s)",
        (now - LIVE_AFTER,),
    ).fetchone()[0]

    if live:
        since = now - timedelta(days=days)
        daily_rows = conn.execute(
            "SELECT (made_at AT TIME ZONE %(tz)s)::date AS day, "
            "count(*) FILTER (WHERE outcome = 'hit'), "
            "count(*) FILTER (WHERE outcome IN ('hit', 'false_alarm')), "
            "count(*) FILTER (WHERE outcome = 'unscored') "
            "FROM forecast_warnings "
            "WHERE made_at >= %(since)s AND made_at <= %(now)s AND outcome IS NOT NULL "
            "GROUP BY day ORDER BY day",
            {"tz": str(TZ), "since": since, "now": now},
        ).fetchall()
        hits = sum(r[1] for r in daily_rows)
        checked = sum(r[2] for r in daily_rows)
        unscored = sum(r[3] for r in daily_rows)
        events, missed, events_unscored = conn.execute(
            "SELECT count(*) FILTER (WHERE outcome = 'scored'), "
            "count(*) FILTER (WHERE outcome = 'scored' AND NOT warned), "
            "count(*) FILTER (WHERE outcome = 'unscored') "
            "FROM forecast_events WHERE occurred_at >= %s AND occurred_at <= %s",
            (since, now),
        ).fetchone()
        return {
            "source": "live",
            "label": LABELS["live"],
            "hit_rate": _rate(hits, checked),
            "miss_rate": _rate(missed, events),
            "checked": checked,
            "unscored": unscored,
            "events_unscored": events_unscored,
            "daily": [
                {"date": day.isoformat(), "hit_rate": _rate(h, c), "checked": c}
                for day, h, c, _ in daily_rows
            ],
            "threshold": threshold,
        }

    backtest = meta.get("backtest")
    if backtest is not None:
        return {
            "source": "backtest",
            "label": backtest_label(backtest),
            "hit_rate": backtest.get("hit_rate"),
            "miss_rate": backtest.get("miss_rate"),
            "checked": backtest.get("checked"),
            "unscored": backtest.get("unscored"),
            "events_unscored": backtest.get("events_unscored"),
            "daily": [],
            "threshold": backtest.get("threshold", threshold),
        }

    return {
        "source": "none",
        "label": LABELS["none"],
        "hit_rate": None,
        "miss_rate": None,
        "checked": None,
        "unscored": None,
        "events_unscored": None,
        "daily": [],
        "threshold": threshold,
    }


_TRACK_RECORD_KEY = "track_record"


def refresh_track_record(conn: psycopg.Connection, now: datetime) -> dict:
    """Compute ``track_record(conn, now)`` and store it in ``forecast_meta``.

    Stored under ``track_record`` with an extra ``computed_at`` (ISO
    string), and returned. Called after every scoring run and every profile
    load, so the API never has to run the track record's queries per
    request. Does not commit.
    """
    record = {**track_record(conn, now), "computed_at": now.isoformat()}
    conn.execute(
        "INSERT INTO forecast_meta (key, value) VALUES (%s, %s) "
        "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value",
        (_TRACK_RECORD_KEY, Jsonb(record)),
    )
    return record


def stored_track_record(conn: psycopg.Connection, now: datetime) -> dict:
    """The track record as last stored by ``refresh_track_record``.

    With nothing stored yet (a fresh deploy, before the first scoring run),
    it is computed here instead, with ``computed_at`` = ``now``, and not
    stored. Read-only.
    """
    row = conn.execute(
        "SELECT value FROM forecast_meta WHERE key = %s", (_TRACK_RECORD_KEY,)
    ).fetchone()
    if row is not None:
        return row[0]
    return {**track_record(conn, now), "computed_at": now.isoformat()}


def purge_forecast(conn: psycopg.Connection, cutoff: datetime) -> int:
    """Delete warnings made and events occurring before ``cutoff``.

    Returns the total rows deleted. Does not commit. ``run_maintenance``
    calls it with ``now - FORECAST_RETENTION_DAYS``.
    """
    warnings = conn.execute(
        "DELETE FROM forecast_warnings WHERE made_at < %s", (cutoff,)
    ).rowcount
    events = conn.execute(
        "DELETE FROM forecast_events WHERE occurred_at < %s", (cutoff,)
    ).rowcount
    return warnings + events
