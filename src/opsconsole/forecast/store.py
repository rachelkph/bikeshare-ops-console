"""Loader for the forecast profile built offline by the DuckDB pipeline (Task 3),
and the live read path that turns it into per-poll run-out warnings (Task 4).

``load_profile`` is the only entry point for loading a build: it replaces
``forecast_profile`` and the ``forecast_meta`` keys in one transaction, so a
partial or malformed build never leaves the tables in a mixed state.

``predict_and_record`` is the live read path, called once per poll: it reads
the current profile and threshold, computes a ``Risk`` for every eligible
(station, kind) pair, and records the ones at or above threshold.
"""

from __future__ import annotations

import csv
import json
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Literal

import psycopg
from psycopg.types.json import Jsonb

from opsconsole.forecast.model import Risk, eta_minutes, reason_text, run_out_probability, slot_of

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


def load_profile(conn: psycopg.Connection, profile_csv: Path, meta_json: Path) -> LoadResult:
    """Replace ``forecast_profile`` and ``forecast_meta`` from a build's output.

    ``profile_csv`` columns: ``station_id`` (feed UUID), ``day_type``,
    ``slot``, ``n``, ``bikes_drop_ge``, ``docks_drop_ge`` (Postgres array
    literals, e.g. ``"{0.1,0.2,...}"``), ``bikes_net_median``,
    ``docks_net_median``. Rows whose ``station_id`` isn't in ``stations``
    are skipped and counted in ``unknown_stations``.

    ``meta_json`` must have top-level ``threshold`` (number) and
    ``profile_built_at`` (ISO string) keys; ``forecast_meta.backtest`` is
    set to the whole decoded object. A missing required key raises
    ``ProfileLoadError`` before anything is touched.

    Everything else happens in one transaction: a bad CSV (e.g. a
    drop_ge array of the wrong length, caught by forecast_profile's CHECK
    constraint) rolls back the whole load, leaving the previous profile and
    meta rows untouched.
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
                "JOIN stations s ON s.station_id = i.station_id"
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
    except Exception:
        conn.rollback()
        raise

    conn.commit()
    return LoadResult(rows=rows, unknown_stations=unknown_stations)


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
INSERT INTO forecast_warnings (made_at, station, kind, probability, eta_minutes, reason)
VALUES (%s, %s, %s, %s, %s, %s)
ON CONFLICT (made_at, station, kind) DO NOTHING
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

    Inserts are batched in one ``executemany`` and are idempotent on
    ``(made_at, station, kind)`` via ``ON CONFLICT DO NOTHING``, so a retried
    call after a partial failure never raises or duplicates rows. Does not
    commit; the caller owns the transaction.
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
                    reason=reason_text(kind, current, float(net_median), day_type, slot),
                    current=current,
                )
            )

    if risks:
        with conn.cursor() as cur:
            cur.executemany(
                _INSERT_WARNING_SQL,
                [
                    (polled_at, r.station, r.kind, r.probability, r.eta_minutes, r.reason)
                    for r in risks
                ],
            )

    return PredictResult(warnings=len(risks), eligible=eligible, no_bucket=no_bucket, status="ok")
