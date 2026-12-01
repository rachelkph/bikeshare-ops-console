"""Backtest the change profile on held-out months and pick the warning threshold.

Replays the history on the live site's 5-minute grid. At every bucket each
eligible station with bikes (docks) > 0 gets the profile's run-out
probability; it is a *warning* when that is >= the threshold. Scoring
follows the server:

- a warning is a hit if the value touches 0 in (t, t+30 min]; if any of
  those 6 buckets is missing it is unscored;
- a run-out event is a bucket where the value is 0 (station eligible) and
  the previous bucket was > 0; it is missed if no warning for that station
  and kind fired in the 6 buckets before it, and unscored if any of those
  buckets is missing.

The threshold is chosen on the selection window only (max hit rate - miss
rate, ties to the higher threshold) and then reported on the test window.
Neither window may overlap the profile's training window or each other,
and scoring the selection window never reads rows from before it.

    uv run --group forecast python scripts/forecast/backtest.py \\
        --data data/backfill --profile data/forecast/profile.csv \\
        --select 2026-05-01..2026-06-01 --test 2026-06-01..2026-09-28 \\
        --out data/forecast/backtest.json

The output JSON is the META file for ``opsconsole forecast-load``.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from collections.abc import Sequence
from datetime import date
from fractions import Fraction
from pathlib import Path

import build_profile
import forecast_sql

from opsconsole.forecast.model import HORIZON_MINUTES

THRESHOLDS = (0.3, 0.4, 0.5, 0.6, 0.7)
# How far before a chunk to read, so events at its start can see the
# previous value and the warnings in the 30 minutes before them.
LOOKBACK_MINUTES = 6 * 60
_COUNTS = ("warnings", "checked", "hits", "events", "missed", "events_unscored")

Window = tuple[date, date]


def _counts_sql(
    files: str | Sequence[str],
    lo: date,
    hi: date,
    lookahead: int,
    lookback: int,
    thresholds: Sequence[float],
) -> str:
    scored = forecast_sql.scoring_sql(
        forecast_sql.predictions_sql(
            forecast_sql.windows_sql(
                forecast_sql.grid_sql(files, str(lo), str(hi), lookback, lookahead)
            ),
            "prof",
        )
    )

    def both(cond: str) -> str:
        return " + ".join(f"count(*) FILTER (WHERE {cond.format(k=k)})" for k in forecast_sql.KINDS)

    event = "elig_{k} AND {k} = 0 AND {k}_prev > 0"
    thr_list = ", ".join(repr(float(t)) for t in thresholds)
    return f"""
WITH s AS (
    SELECT * FROM ({scored})
    WHERE t >= {forecast_sql.local_instant(str(lo))} AND t < {forecast_sql.local_instant(str(hi))}
),
th AS (SELECT unnest(CAST([{thr_list}] AS DOUBLE[])) AS thr)
SELECT thr,
       {both("p_{k} >= thr")} AS warnings,
       {both("p_{k} >= thr AND complete")} AS checked,
       {both("p_{k} >= thr AND complete AND {k}_min30 = 0")} AS hits,
       {both(event + " AND past_complete")} AS events,
       {both(event + " AND past_complete AND coalesce({k}_max_p_before < thr, true)")} AS missed,
       {both(event + " AND NOT past_complete")} AS events_unscored
FROM s, th
GROUP BY thr
"""


def _score(
    con, files, window: Window, thresholds: Sequence[float], log, floor: date | None = None
) -> dict[float, dict]:
    """Counts per threshold over ``window``, accumulated a month at a time.

    Rows before ``floor`` are never read: with ``floor`` = the training end,
    the selection window is strictly separate from the training data, and
    events in its first minutes without a prior value / 30 minutes of
    coverage are simply not seen or are unscored.
    """
    start, end = window
    totals = {thr: dict.fromkeys(_COUNTS, 0) for thr in thresholds}
    for lo, hi in forecast_sql.month_chunks(start, end):
        t0 = time.monotonic()
        # Outcomes never look past the window (selection must not peek at test).
        lookahead = HORIZON_MINUTES if hi < end else 0
        # Chunks start at local midnights, so lo > floor means >= 1 day > lookback.
        lookback = 0 if floor is not None and lo <= floor else LOOKBACK_MINUTES
        for thr, *values in con.execute(
            _counts_sql(files, lo, hi, lookahead, lookback, thresholds)
        ).fetchall():
            for name, v in zip(_COUNTS, values):
                totals[thr][name] += v
        log(f"  {lo}..{hi}: {time.monotonic() - t0:.0f}s")
    return totals


def _rate(num: int, den: int) -> Fraction | None:
    return Fraction(num, den) if den else None


def _rates(c: dict) -> tuple[Fraction | None, Fraction | None]:
    return _rate(c["hits"], c["checked"]), _rate(c["missed"], c["events"])


def _out(x: Fraction | None) -> float | None:
    return None if x is None else round(float(x), 4)


def choose_threshold(per_threshold: dict[float, dict]) -> float:
    """Max hit rate - miss rate (exact fractions); ties go to the higher threshold.

    A threshold with no checked warnings counts as hit rate 0; with no
    events, miss rate 0.
    """

    def score(thr: float) -> tuple[Fraction, float]:
        hit, miss = _rates(per_threshold[thr])
        return (hit or Fraction(0)) - (miss or Fraction(0)), thr

    return max(per_threshold, key=score)


def _check_windows(train: Window, select: Window, test: Window) -> None:
    for name, (a, b) in (("select", select), ("test", test)):
        if a >= b:
            raise ValueError(f"{name} window is empty: {a}..{b}")
    if select[0] < train[1]:
        raise ValueError(f"select window {select} overlaps the training window {train}")
    if test[0] < select[1]:
        raise ValueError(f"test window {test} overlaps the select window {select}")


def run_backtest(
    files: str | Sequence[str], profile_csv: Path, select: Window, test: Window, log=print
) -> dict:
    """Pick the threshold on ``select``, score it on ``test``; returns the summary dict."""
    meta = json.loads(build_profile.meta_path(profile_csv).read_text())
    train = tuple(date.fromisoformat(d) for d in meta["train"])
    _check_windows(train, select, test)

    with forecast_sql.work_connection(profile_csv.parent) as con:
        con.execute(f"CREATE TABLE prof AS {forecast_sql.profile_sql(str(profile_csv))}")
        log(f"selection window {select[0]}..{select[1]}")
        selection = _score(con, files, select, THRESHOLDS, log, floor=train[1])
        threshold = choose_threshold(selection)
        log(f"threshold {threshold}; test window {test[0]}..{test[1]}")
        result = _score(con, files, test, [threshold], log)[threshold]
        unmapped = forecast_sql.unmapped_station_ids(con, files, str(test[0]), str(test[1]))

    hit_rate, miss_rate = _rates(result)
    return {
        "threshold": threshold,
        "method": "change-profile",
        "train": meta["train"],
        "select": [str(d) for d in select],
        "test": [str(d) for d in test],
        "hit_rate": _out(hit_rate),
        "miss_rate": _out(miss_rate),
        "warnings": result["warnings"],
        "checked": result["checked"],
        "hits": result["hits"],
        "unscored": result["warnings"] - result["checked"],
        "events": result["events"],
        "missed": result["missed"],
        "events_unscored": result["events_unscored"],
        "per_threshold": [
            {
                "threshold": thr,
                "hit_rate": _out(_rates(c)[0]),
                "miss_rate": _out(_rates(c)[1]),
                "warnings": c["warnings"],
            }
            for thr, c in selection.items()
        ],
        "unmapped_stations": len(unmapped),
        "profile_built_at": meta["profile_built_at"],
    }


def _window(text: str) -> Window:
    try:
        a, b = text.split("..")
        return date.fromisoformat(a), date.fromisoformat(b)
    except ValueError:
        raise argparse.ArgumentTypeError(f"expected YYYY-MM-DD..YYYY-MM-DD, got {text!r}")


def main(argv: Sequence[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument(
        "--data", type=Path, required=True, help="dir with citi_bike_stations_YYYY.parquet"
    )
    p.add_argument("--profile", type=Path, required=True, help="profile CSV from build_profile.py")
    p.add_argument("--select", type=_window, required=True, help="threshold window START..END")
    p.add_argument("--test", type=_window, required=True, help="test window START..END (exclusive)")
    p.add_argument("--out", type=Path, required=True, help="backtest JSON to write")
    args = p.parse_args(argv)

    meta = build_profile.meta_path(args.profile)
    if not meta.exists():
        p.error(f"{meta} not found: run build_profile.py first")
    t0 = time.monotonic()
    files = forecast_sql.backfill_files(args.data, args.select[0], args.test[1])
    try:
        summary = run_backtest(files, args.profile, args.select, args.test)
    except ValueError as e:
        p.error(str(e))
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(summary, indent=2) + "\n")
    print(
        f"threshold {summary['threshold']}: hit rate {summary['hit_rate']}, "
        f"miss rate {summary['miss_rate']}, {summary['warnings']} warnings "
        f"({summary['unscored']} unscored), {summary['events']} events; "
        f"wrote {args.out}; {time.monotonic() - t0:.0f}s"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
