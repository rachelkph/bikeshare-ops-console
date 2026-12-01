"""Loader for the forecast profile built offline by the DuckDB pipeline (Task 3).

``load_profile`` is the only entry point: it replaces ``forecast_profile``
and the ``forecast_meta`` keys in one transaction, so a partial or malformed
build never leaves the tables in a mixed state.
"""

from __future__ import annotations

import csv
import json
from dataclasses import dataclass
from pathlib import Path

import psycopg
from psycopg.types.json import Jsonb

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
