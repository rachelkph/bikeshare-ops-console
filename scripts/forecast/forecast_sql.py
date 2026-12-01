"""DuckDB SQL for the offline forecast pipeline (profile build and backtest).

Everything is a string builder over a *relation*: a table name or a
``SELECT`` (which gets parenthesised). The probability and eligibility rules
here mirror ``opsconsole.forecast.model`` and ``opsconsole.rules`` exactly;
``tests/test_forecast_pipeline.py`` proves the SQL and the Python agree.

Time handling: 5-minute buckets are counted from the Unix epoch. NY's UTC
offset is always a whole number of hours, so these are the same boundaries
as NY-local 5-minute buckets, without the repeated hour at the DST fall-back.
Window bounds (``start``/``end``) are NY-local dates or timestamps.
"""

from __future__ import annotations

import shutil
import tempfile
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from datetime import date, timedelta
from pathlib import Path

import duckdb

from opsconsole.forecast.model import HORIZON_MINUTES, MAX_K

TZ = "America/New_York"
BUCKET_SECONDS = 5 * 60
# Buckets in the forecast horizon: a window is (t, t + 30 min] = 6 buckets.
HORIZON_BUCKETS = HORIZON_MINUTES * 60 // BUCKET_SECONDS

# Same rules as opsconsole.rules.raw_conditions ("empty" / "full").
ELIGIBLE = {
    "bikes": "(is_installed IS NOT FALSE AND is_renting IS TRUE)",
    "docks": "(is_installed IS NOT FALSE AND is_returning IS TRUE)",
}
KINDS = ("bikes", "docks")


def _rel(relation: str) -> str:
    stripped = relation.lstrip().upper()
    return f"({relation})" if stripped.startswith(("SELECT", "WITH")) else relation


def _quote(s: str) -> str:
    return "'" + s.replace("'", "''") + "'"


def _files(parquet_glob: str | Sequence[str]) -> str:
    if isinstance(parquet_glob, str):
        return _quote(parquet_glob)
    return "[" + ", ".join(_quote(p) for p in parquet_glob) + "]"


def local_instant(day: str, minutes: int = 0) -> str:
    """SQL TIMESTAMPTZ for NY-local ``day`` (date or timestamp) plus ``minutes``."""
    return f"(timezone('{TZ}', TIMESTAMP {_quote(day)}) + INTERVAL ({int(minutes)}) MINUTE)"


@contextmanager
def work_connection(out_dir: Path) -> Iterator[duckdb.DuckDBPyConnection]:
    """A DuckDB connection bounded for a 16 GB Mac: 6 GB RAM, spill capped at 12 GB.

    Its database file and spill space live in a fresh directory under
    ``out_dir/tmp``, which is removed afterwards (``tmp`` too, if empty).
    """
    tmp_root = out_dir / "tmp"
    tmp_root.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(dir=tmp_root))
    con = duckdb.connect(str(work / "work.duckdb"))
    try:
        con.execute("SET memory_limit = '6GB'")
        con.execute(f"SET temp_directory = {_quote(str(work / 'spill'))}")
        con.execute("SET max_temp_directory_size = '12GB'")
        con.execute("SET preserve_insertion_order = false")
        con.execute("SET enable_progress_bar = false")
        yield con
    finally:
        con.close()
        shutil.rmtree(work, ignore_errors=True)
        try:
            tmp_root.rmdir()
        except OSError:
            pass  # not empty: something else is using it


def backfill_files(data_dir: Path, start: date, end: date) -> list[str]:
    """The yearly ``citi_bike_stations_YYYY.parquet`` files covering [start, end), padded a day."""
    years = range((start - timedelta(days=1)).year, (end + timedelta(days=1)).year + 1)
    files = [data_dir / f"citi_bike_stations_{y}.parquet" for y in years]
    found = [str(f) for f in files if f.exists()]
    if not found:
        raise FileNotFoundError(f"no backfill parquet for {start}..{end} in {data_dir}")
    return found


def month_chunks(start: date, end: date) -> Iterator[tuple[date, date]]:
    """[start, end) split at the first of each month."""
    lo = start
    while lo < end:
        nxt = date(lo.year + lo.month // 12, lo.month % 12 + 1, 1)
        hi = min(nxt, end)
        yield lo, hi
        lo = hi


def grid_sql(
    parquet_glob: str | Sequence[str],
    start: str,
    end: str,
    lookback_minutes: int = 0,
    lookahead_minutes: int = 0,
) -> str:
    """One row per (station_id, 5-minute bucket) in [start, end) NY local, padded.

    ``station_id`` is the history's ``current_station_id`` (present-day feed
    UUID); rows without one are excluded (see ``unmapped_station_ids``).
    Each bucket keeps its *last* observation. Columns: ``station_id``, ``b``
    (bucket number since the epoch), ``t`` (bucket start), ``day_type``,
    ``slot`` (as ``model.slot_of``), ``bikes``, ``docks``, ``is_installed``,
    ``is_renting``, ``is_returning``.
    """
    lo = local_instant(start, -lookback_minutes)
    hi = local_instant(end, lookahead_minutes)
    return f"""
SELECT station_id, b, t,
       CASE WHEN isodow(timezone('{TZ}', t)) >= 6 THEN 1 ELSE 0 END AS day_type,
       hour(timezone('{TZ}', t)) * 4 + minute(timezone('{TZ}', t)) // 15 AS slot,
       o.bikes AS bikes, o.docks AS docks, o.is_installed AS is_installed,
       o.is_renting AS is_renting, o.is_returning AS is_returning
FROM (
    SELECT station_id, b, to_timestamp(b * {BUCKET_SECONDS}) AS t, o
    FROM (
        SELECT current_station_id AS station_id,
               CAST(floor(epoch(fetched_at) / {BUCKET_SECONDS}) AS BIGINT) AS b,
               arg_max({{'bikes': num_bikes_available, 'docks': num_docks_available,
                         'is_installed': is_installed, 'is_renting': is_renting,
                         'is_returning': is_returning}}, fetched_at) AS o
        FROM read_parquet({_files(parquet_glob)})
        WHERE current_station_id IS NOT NULL
          AND fetched_at >= {lo} AND fetched_at < {hi}
        GROUP BY ALL
    )
)
"""


def unmapped_station_ids(
    con: duckdb.DuckDBPyConnection, parquet_glob: str | Sequence[str], start: str, end: str
) -> set[str]:
    """History ``station_id``s in [start, end) with no present-day ``current_station_id``."""
    rows = con.execute(
        f"SELECT DISTINCT station_id FROM read_parquet({_files(parquet_glob)}) "
        "WHERE current_station_id IS NULL "
        f"AND fetched_at >= {local_instant(start)} AND fetched_at < {local_instant(end)}"
    ).fetchall()
    return {r[0] for r in rows}


def windows_sql(grid: str) -> str:
    """Adds the next-30-minute outcome for every grid row.

    ``bikes_min30``/``docks_min30``: min over the next 6 buckets (t, t+30];
    ``bikes_net30``/``docks_net30``: value at t+30 minus value at t;
    ``complete``: all 6 future buckets exist (otherwise the row is unscored).
    """
    fut = (
        "(PARTITION BY station_id ORDER BY b "
        f"RANGE BETWEEN 1 FOLLOWING AND {HORIZON_BUCKETS} FOLLOWING)"
    )
    at30 = (
        "(PARTITION BY station_id ORDER BY b "
        f"RANGE BETWEEN {HORIZON_BUCKETS} FOLLOWING AND {HORIZON_BUCKETS} FOLLOWING)"
    )
    return f"""
SELECT g.*,
       min(bikes) OVER {fut} AS bikes_min30,
       min(docks) OVER {fut} AS docks_min30,
       first(bikes) OVER {at30} - bikes AS bikes_net30,
       first(docks) OVER {at30} - docks AS docks_net30,
       count(*) OVER {fut} = {HORIZON_BUCKETS} AS complete
FROM {_rel(grid)} AS g
"""


def profile_sql(csv_path: str) -> str:
    """The profile CSV as a relation with ``DOUBLE[]`` drop_ge arrays."""

    def arr(col: str) -> str:
        return f"CAST(string_split(trim({col}, '{{}}'), ',') AS DOUBLE[]) AS {col}"

    return f"""
SELECT station_id, CAST(day_type AS INTEGER) AS day_type, CAST(slot AS INTEGER) AS slot,
       {arr("bikes_drop_ge")}, {arr("docks_drop_ge")}
FROM read_csv({_quote(csv_path)}, header = true, all_varchar = true)
"""


def probability_sql(kind: str, drop_ge: str) -> str:
    """``model.run_out_probability`` for an eligible row with ``kind`` > 0, else NULL.

    Stations already at 0 are never forecast; a missing profile bucket
    (NULL ``drop_ge``) gives NULL. DuckDB lists are 1-indexed, so element
    ``least(current, MAX_K)`` is Python's ``drop_ge[min(current, MAX_K) - 1]``.
    """
    return f"CASE WHEN {ELIGIBLE[kind]} AND {kind} > 0 THEN {drop_ge}[least({kind}, {MAX_K})] END"


def warn_sql(p: str, threshold: float) -> str:
    """Warning flag: probability ``p`` >= ``threshold`` (NULL ``p`` never warns)."""
    return f"coalesce({p} >= CAST({float(threshold)!r} AS DOUBLE), false)"


def predictions_sql(windows: str, profile: str) -> str:
    """Windows joined to the profile on (station, day_type, slot), plus probabilities.

    Adds ``elig_bikes``/``elig_docks`` and ``p_bikes``/``p_docks``.
    """
    return f"""
SELECT w.*,
       coalesce({ELIGIBLE["bikes"]}, false) AS elig_bikes,
       coalesce({ELIGIBLE["docks"]}, false) AS elig_docks,
       {probability_sql("bikes", "pr.bikes_drop_ge")} AS p_bikes,
       {probability_sql("docks", "pr.docks_drop_ge")} AS p_docks
FROM {_rel(windows)} AS w
LEFT JOIN {_rel(profile)} AS pr USING (station_id, day_type, slot)
"""


def scoring_sql(predictions: str) -> str:
    """Adds what scoring run-out events needs, per kind.

    ``*_prev``: the station's previous grid value (an event is value 0 after
    a previous value > 0); ``past_complete``: all 6 buckets before exist
    (otherwise the event is unscored); ``*_max_p_before``: the highest
    warning probability in those 6 buckets (the event was warned iff it is
    >= the threshold); ``*_min_before``: the lowest eligible value > 0 in
    those 6 buckets (for the naive baseline: warned iff it is <= k).
    """
    order = "PARTITION BY station_id ORDER BY b"
    past = f"({order} RANGE BETWEEN {HORIZON_BUCKETS} PRECEDING AND 1 PRECEDING)"
    return f"""
SELECT s.*,
       lag(bikes) OVER ({order}) AS bikes_prev,
       lag(docks) OVER ({order}) AS docks_prev,
       count(*) OVER {past} = {HORIZON_BUCKETS} AS past_complete,
       max(p_bikes) OVER {past} AS bikes_max_p_before,
       max(p_docks) OVER {past} AS docks_max_p_before,
       min(CASE WHEN elig_bikes AND bikes > 0 THEN bikes END) OVER {past} AS bikes_min_before,
       min(CASE WHEN elig_docks AND docks > 0 THEN docks END) OVER {past} AS docks_min_before
FROM {_rel(predictions)} AS s
"""
