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
For comparison, a naive baseline ("warn when the count is <= k", k in 1..3,
chosen on the selection window the same way) is scored on the test window
with the same definitions, and the test window's hit rate is reported per
probability band ([0.3, 0.4) ... [0.9, 1.0]) to show calibration.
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
from dataclasses import dataclass
from datetime import date
from fractions import Fraction
from pathlib import Path

import build_profile
import forecast_sql

from opsconsole.forecast.model import HORIZON_MINUTES

THRESHOLDS = (0.3, 0.4, 0.5, 0.6, 0.7)
# Naive baseline: warn whenever the current count is <= k (k picked like the threshold).
BASELINE_KS = (1, 2, 3)
# Calibration bands [lo, lo + 0.1) on the test window; the top one is [0.9, 1.0].
CALIBRATION_BANDS = tuple(round(0.3 + 0.1 * i, 1) for i in range(7))
# How far before a chunk to read, so events at its start can see the
# previous value and the warnings in the 30 minutes before them.
LOOKBACK_MINUTES = 6 * 60
_COUNTS = ("warnings", "checked", "hits", "events", "missed", "events_unscored")

Window = tuple[date, date]


@dataclass(frozen=True)
class Rule:
    """A warning rule as SQL templates over the scored grid (``{k}`` = bikes / docks).

    ``warn``: a warning fires at this row. ``covered``: a run-out at this row
    had a warning from this rule in the 6 buckets before it.
    """

    warn: str
    covered: str


def _num(x: float) -> str:
    return f"CAST({float(x)!r} AS DOUBLE)"


def model_rule(threshold: float) -> Rule:
    """The change profile: warn when its probability is >= ``threshold``."""
    return Rule(
        warn=f"p_{{k}} >= {_num(threshold)}",
        covered=f"coalesce({{k}}_max_p_before >= {_num(threshold)}, false)",
    )


def baseline_rule(k: int) -> Rule:
    """Naive baseline: warn when an eligible station has 1..``k`` left (no profile needed)."""
    return Rule(
        warn=f"elig_{{k}} AND {{k}} > 0 AND {{k}} <= {int(k)}",
        covered=f"coalesce({{k}}_min_before <= {int(k)}, false)",
    )


def band_rule(lo: float) -> Rule:
    """Rows whose profile probability is in [lo, lo + 0.1), or [0.9, 1.0] for the top band."""
    upper = "" if lo >= CALIBRATION_BANDS[-1] else f" AND p_{{k}} < {_num(round(lo + 0.1, 1))}"
    return Rule(warn=f"p_{{k}} >= {_num(lo)}{upper}", covered="false")


def _counts_sql(
    files: str | Sequence[str],
    lo: date,
    hi: date,
    lookahead: int,
    lookback: int,
    rules: Sequence[Rule],
) -> str:
    """One row: the six counts for every rule, as columns ``r{i}_{count}``, in one pass."""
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
    columns = []
    for i, rule in enumerate(rules):
        conds = {
            "warnings": rule.warn,
            "checked": f"{rule.warn} AND complete",
            "hits": f"{rule.warn} AND complete AND {{k}}_min30 = 0",
            "events": f"{event} AND past_complete",
            "missed": f"{event} AND past_complete AND NOT {rule.covered}",
            "events_unscored": f"{event} AND NOT past_complete",
        }
        columns += [f"{both(conds[name])} AS r{i}_{name}" for name in _COUNTS]
    return f"""
SELECT {", ".join(columns)}
FROM ({scored})
WHERE t >= {forecast_sql.local_instant(str(lo))} AND t < {forecast_sql.local_instant(str(hi))}
"""


def _score(
    con, files, window: Window, rules: dict, log, floor: date | None = None
) -> dict[object, dict]:
    """Counts per rule (``rules``: key -> ``Rule``) over ``window``, a month at a time.

    Rows before ``floor`` are never read: with ``floor`` = the training end,
    the selection window is strictly separate from the training data, and
    events in its first minutes without a prior value / 30 minutes of
    coverage are simply not seen or are unscored.
    """
    start, end = window
    keys = list(rules)
    totals = {key: dict.fromkeys(_COUNTS, 0) for key in keys}
    for lo, hi in forecast_sql.month_chunks(start, end):
        t0 = time.monotonic()
        # Outcomes never look past the window (selection must not peek at test).
        lookahead = HORIZON_MINUTES if hi < end else 0
        # Chunks start at local midnights, so lo > floor means >= 1 day > lookback.
        lookback = 0 if floor is not None and lo <= floor else LOOKBACK_MINUTES
        row = con.execute(
            _counts_sql(files, lo, hi, lookahead, lookback, [rules[k] for k in keys])
        ).fetchone()
        values = iter(row)
        for key in keys:
            for name in _COUNTS:
                totals[key][name] += next(values)
        log(f"  {lo}..{hi}: {time.monotonic() - t0:.0f}s")
    return totals


def _rate(num: int, den: int) -> Fraction | None:
    return Fraction(num, den) if den else None


def _rates(c: dict) -> tuple[Fraction | None, Fraction | None]:
    return _rate(c["hits"], c["checked"]), _rate(c["missed"], c["events"])


def _out(x: Fraction | None) -> float | None:
    return None if x is None else round(float(x), 4)


def _objective(c: dict) -> Fraction:
    """Hit rate - miss rate (exact). No checked warnings = hit rate 0; no events = miss rate 0."""
    hit, miss = _rates(c)
    return (hit or Fraction(0)) - (miss or Fraction(0))


def choose_threshold(per_threshold: dict[float, dict]) -> float:
    """Max hit rate - miss rate (exact fractions); ties go to the higher threshold."""
    return max(per_threshold, key=lambda thr: (_objective(per_threshold[thr]), thr))


def choose_k(per_k: dict[int, dict]) -> int:
    """The baseline's k by the same objective; ties go to the smaller k (fewer warnings)."""
    return max(per_k, key=lambda k: (_objective(per_k[k]), -k))


def _summary(c: dict) -> dict:
    hit_rate, miss_rate = _rates(c)
    return {
        "hit_rate": _out(hit_rate),
        "miss_rate": _out(miss_rate),
        "warnings": c["warnings"],
        "checked": c["checked"],
        "hits": c["hits"],
        "unscored": c["warnings"] - c["checked"],
        "events": c["events"],
        "missed": c["missed"],
        "events_unscored": c["events_unscored"],
    }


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
        selection = _score(
            con,
            files,
            select,
            {("model", t): model_rule(t) for t in THRESHOLDS}
            | {("baseline", k): baseline_rule(k) for k in BASELINE_KS},
            log,
            floor=train[1],
        )
        per_threshold = {t: selection[("model", t)] for t in THRESHOLDS}
        per_k = {k: selection[("baseline", k)] for k in BASELINE_KS}
        threshold = choose_threshold(per_threshold)
        k = choose_k(per_k)
        log(f"threshold {threshold}, baseline k {k}; test window {test[0]}..{test[1]}")
        tested = _score(
            con,
            files,
            test,
            {"model": model_rule(threshold), "baseline": baseline_rule(k)}
            | {("band", lo): band_rule(lo) for lo in CALIBRATION_BANDS},
            log,
        )
        unmapped = forecast_sql.unmapped_station_ids(con, files, str(test[0]), str(test[1]))

    return {
        "threshold": threshold,
        "method": "change-profile",
        "train": meta["train"],
        "select": [str(d) for d in select],
        "test": [str(d) for d in test],
        **_summary(tested["model"]),
        "per_threshold": [
            {
                "threshold": thr,
                "hit_rate": _out(_rates(c)[0]),
                "miss_rate": _out(_rates(c)[1]),
                "warnings": c["warnings"],
            }
            for thr, c in per_threshold.items()
        ],
        "baseline": {
            "k": k,
            **_summary(tested["baseline"]),
            "per_k": [
                {
                    "k": kk,
                    "hit_rate": _out(_rates(c)[0]),
                    "miss_rate": _out(_rates(c)[1]),
                    "warnings": c["warnings"],
                }
                for kk, c in per_k.items()
            ],
        },
        "calibration": [
            {
                "lo": lo,
                "hi": round(lo + 0.1, 1),
                "checked": tested[("band", lo)]["checked"],
                "hits": tested[("band", lo)]["hits"],
                "hit_rate": _out(_rates(tested[("band", lo)])[0]),
            }
            for lo in CALIBRATION_BANDS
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
        f"baseline k={summary['baseline']['k']}: hit rate {summary['baseline']['hit_rate']}, "
        f"miss rate {summary['baseline']['miss_rate']}; "
        f"wrote {args.out}; {time.monotonic() - t0:.0f}s"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
