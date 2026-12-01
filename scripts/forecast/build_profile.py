"""Build the per-station change profile from backfill parquet (DuckDB, on the Mac).

For every (station, day type, 15-minute NY slot) it records, over the
training window's complete 30-minute windows, P(drop >= k) for k = 1..15
and the median 30-minute net change, for bikes and for open docks. Each
kind uses only rows that could be forecast for it: eligible (installed and
renting / returning, as on the Operator tab) and above 0, so the profile
is P(drop >= k | value > 0). Buckets with fewer than MIN_SAMPLES such rows
for either kind are not written; ``n`` is the smaller of the two counts.

The window is read one month at a time into small histograms, so the
14 GB history never has to fit in memory. Outcome windows never look past
the training window's end (the following data is for threshold selection).

    uv run --group forecast python scripts/forecast/build_profile.py \\
        --data data/backfill --start 2025-06-01 --end 2026-05-01 \\
        --out data/forecast/profile.csv

Writes ``profile.csv`` (the format ``opsconsole forecast-load`` reads) and a
sidecar ``profile.meta.json`` (training window, build time) for backtest.py.
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
import time
from collections.abc import Sequence
from datetime import UTC, date, datetime
from pathlib import Path

import forecast_sql

from opsconsole.forecast.model import HORIZON_MINUTES, MAX_K, MIN_SAMPLES

CSV_COLUMNS = (
    "station_id",
    "day_type",
    "slot",
    "n",
    "bikes_drop_ge",
    "docks_drop_ge",
    "bikes_net_median",
    "docks_net_median",
)


def meta_path(profile_csv: Path) -> Path:
    """Sidecar metadata for a profile CSV: ``profile.csv`` -> ``profile.meta.json``."""
    return profile_csv.with_suffix(".meta.json")


def _hist_insert_sql(files: str | Sequence[str], lo: date, hi: date, lookahead: int) -> str:
    """Histogram rows (station, day_type, slot, kind, drop, net, cnt) for t in [lo, hi)."""
    windows = forecast_sql.windows_sql(forecast_sql.grid_sql(files, str(lo), str(hi), 0, lookahead))
    parts = []
    for kind in forecast_sql.KINDS:
        parts.append(f"""
SELECT station_id, day_type, slot, '{kind}' AS kind,
       least(greatest({kind} - {kind}_min30, 0), {MAX_K}) AS drop,
       {kind}_net30 AS net, count(*) AS cnt
FROM w
WHERE complete AND {forecast_sql.ELIGIBLE[kind]} AND {kind} > 0
  AND {kind}_min30 IS NOT NULL AND {kind}_net30 IS NOT NULL
GROUP BY ALL""")
    return f"""
INSERT INTO hist
WITH w AS (SELECT * FROM ({windows}) WHERE t < {forecast_sql.local_instant(str(hi))})
{" UNION ALL ".join(parts)}
"""


def _profile_sql() -> str:
    """Final per-bucket profile from the accumulated histograms."""
    drop_ge = ", ".join(
        f"coalesce(sum(cnt) FILTER (WHERE drop >= {k}), 0) / sum(cnt)" for k in range(1, MAX_K + 1)
    )
    key = "station_id, day_type, slot, kind"
    return f"""
WITH h AS (
    SELECT {key}, drop, net, sum(cnt) AS cnt FROM hist GROUP BY ALL
),
agg AS (
    SELECT {key}, sum(cnt) AS n, [{drop_ge}] AS drop_ge FROM h GROUP BY ALL
),
nets AS (
    SELECT {key}, net, sum(cnt) AS c FROM h GROUP BY ALL
),
cum AS (
    SELECT *,
           sum(c) OVER (PARTITION BY {key} ORDER BY net ROWS UNBOUNDED PRECEDING) AS cum,
           sum(c) OVER (PARTITION BY {key}) AS n
    FROM nets
),
med AS (
    -- median of n values: mean of the values at 1-based positions
    -- (n+1)//2 and n//2+1 (the same position when n is odd)
    SELECT {key},
           (min(net) FILTER (WHERE cum >= (n + 1) // 2)
            + min(net) FILTER (WHERE cum >= n // 2 + 1)) / 2.0 AS net_median
    FROM cum GROUP BY ALL
)
SELECT b.station_id, b.day_type, b.slot, least(b.n, d.n) AS n,
       b.drop_ge, d.drop_ge, bm.net_median, dm.net_median
FROM agg b
JOIN agg d ON d.kind = 'docks' AND (d.station_id, d.day_type, d.slot)
                                   = (b.station_id, b.day_type, b.slot)
JOIN med bm ON bm.kind = 'bikes' AND (bm.station_id, bm.day_type, bm.slot)
                                     = (b.station_id, b.day_type, b.slot)
JOIN med dm ON dm.kind = 'docks' AND (dm.station_id, dm.day_type, dm.slot)
                                     = (b.station_id, b.day_type, b.slot)
WHERE b.kind = 'bikes' AND b.n >= {MIN_SAMPLES} AND d.n >= {MIN_SAMPLES}
ORDER BY b.station_id, b.day_type, b.slot
"""


def _num(x: float) -> str:
    return f"{round(float(x), 4):g}"


def _array(values: Sequence[float]) -> str:
    return "{" + ",".join(_num(v) for v in values) + "}"


def build_profile(files: str | Sequence[str], start: date, end: date, out: Path, log=print) -> dict:
    """Build the profile for [start, end) NY local into ``out`` (+ sidecar meta)."""
    out.parent.mkdir(parents=True, exist_ok=True)
    with forecast_sql.work_connection(out.parent) as con:
        con.execute(
            "CREATE TABLE hist (station_id VARCHAR, day_type INTEGER, slot INTEGER, "
            "kind VARCHAR, drop INTEGER, net INTEGER, cnt BIGINT)"
        )
        for lo, hi in forecast_sql.month_chunks(start, end):
            t0 = time.monotonic()
            # Look 30 min past the chunk for its last windows, but never past
            # the training window: those rows are left incomplete instead.
            lookahead = HORIZON_MINUTES if hi < end else 0
            con.execute(_hist_insert_sql(files, lo, hi, lookahead))
            log(f"  {lo}..{hi}: {time.monotonic() - t0:.0f}s")
        rows = con.execute(_profile_sql()).fetchall()
        unmapped = forecast_sql.unmapped_station_ids(con, files, str(start), str(end))

    with open(out, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(CSV_COLUMNS)
        for station, day_type, slot, n, bikes_ge, docks_ge, bikes_med, docks_med in rows:
            w.writerow(
                [
                    station,
                    day_type,
                    slot,
                    n,
                    _array(bikes_ge),
                    _array(docks_ge),
                    _num(bikes_med),
                    _num(docks_med),
                ]
            )
    stats = {
        "train": [str(start), str(end)],
        "profile_built_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "rows": len(rows),
        "stations": len({r[0] for r in rows}),
        "unmapped_stations": len(unmapped),
        "min_samples": MIN_SAMPLES,
    }
    meta_path(out).write_text(json.dumps(stats, indent=2) + "\n")
    return stats


def main(argv: Sequence[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument(
        "--data", type=Path, required=True, help="dir with citi_bike_stations_YYYY.parquet"
    )
    p.add_argument("--start", type=date.fromisoformat, required=True, help="first day, NY local")
    p.add_argument("--end", type=date.fromisoformat, required=True, help="end day (exclusive)")
    p.add_argument("--out", type=Path, required=True, help="profile CSV to write")
    args = p.parse_args(argv)
    if args.start >= args.end:
        p.error("--start must be before --end")

    t0 = time.monotonic()
    files = forecast_sql.backfill_files(args.data, args.start, args.end)
    print(f"building profile {args.start}..{args.end} from {len(files)} file(s)")
    stats = build_profile(files, args.start, args.end, args.out)
    size = args.out.stat().st_size
    print(
        f"wrote {stats['rows']} rows ({stats['stations']} stations, {size / 1e6:.1f} MB) "
        f"to {args.out}; unmapped stations: {stats['unmapped_stations']}; "
        f"{time.monotonic() - t0:.0f}s"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
