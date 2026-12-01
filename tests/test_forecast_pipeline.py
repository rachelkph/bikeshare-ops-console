"""Offline forecast pipeline (scripts/forecast): DuckDB grid, profile build, backtest.

Skipped when duckdb isn't installed (CI installs only the default groups);
run with ``uv run --group forecast pytest tests/test_forecast_pipeline.py``.
"""

import csv
import importlib
import json
import random
import sys
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

duckdb = pytest.importorskip("duckdb")

from opsconsole.forecast.model import MAX_K, run_out_probability, slot_of

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "forecast"))
forecast_sql = importlib.import_module("forecast_sql")
build_profile = importlib.import_module("build_profile")
backtest = importlib.import_module("backtest")

NY = ZoneInfo("America/New_York")
COLUMNS = (
    "station_id",
    "current_station_id",
    "num_bikes_available",
    "num_docks_available",
    "is_installed",
    "is_renting",
    "is_returning",
    "fetched_at",
)


def write_parquet(path: Path, rows: list[dict]) -> str:
    """Write history rows (dicts keyed like the backfill parquet) to ``path``."""
    con = duckdb.connect()
    con.execute(
        "CREATE TABLE h (station_id VARCHAR, current_station_id VARCHAR, "
        "num_bikes_available INTEGER, num_docks_available INTEGER, is_installed BOOLEAN, "
        "is_renting BOOLEAN, is_returning BOOLEAN, fetched_at TIMESTAMPTZ)"
    )
    defaults = {"is_installed": True, "is_renting": True, "is_returning": True}
    con.executemany(
        "INSERT INTO h VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        [
            tuple({**defaults, "station_id": r.get("current_station_id"), **r}[c] for c in COLUMNS)
            for r in rows
        ],
    )
    con.execute(f"COPY h TO '{path}' (FORMAT parquet)")
    con.close()
    return str(path)


def obs(sid: str | None, at: datetime, bikes: int, docks: int, **flags) -> dict:
    return {
        "current_station_id": sid,
        "num_bikes_available": bikes,
        "num_docks_available": docks,
        "fetched_at": at,
        **flags,
    }


def local(d: date, hh: int, mm: int, ss: int = 30) -> datetime:
    return datetime(d.year, d.month, d.day, hh, mm, ss, tzinfo=NY)


def pg_array(values) -> str:
    return "{" + ",".join(repr(float(v)) for v in values) + "}"


def parse_array(text: str) -> list[float]:
    return [float(x) for x in text.strip("{}").split(",")]


def test_grid_takes_last_obs_per_5min(tmp_path):
    def at(s):
        return datetime.fromisoformat(s).replace(tzinfo=UTC)

    rows = [
        # out of order on purpose: the bucket keeps the *latest* observation
        obs("A", at("2026-06-01T16:02:30"), 4, 16),
        obs("A", at("2026-06-01T16:04:59"), 3, 17, is_renting=False),
        obs("A", at("2026-06-01T16:00:30"), 5, 15),
        obs("A", at("2026-06-01T16:05:00"), 9, 11),
        # no present-day id -> not in the grid (counted as unmapped instead)
        {**obs(None, at("2026-06-01T16:01:00"), 1, 1), "station_id": "legacy-7"},
    ]
    files = write_parquet(tmp_path / "h.parquet", rows)
    con = duckdb.connect()
    got = con.execute(
        "SELECT station_id, epoch(t)::BIGINT, bikes, docks, is_installed, is_renting, "
        f"is_returning FROM ({forecast_sql.grid_sql(files, '2026-06-01', '2026-06-02')}) ORDER BY t"
    ).fetchall()
    t0 = int(at("2026-06-01T16:00:00").timestamp())
    assert got == [
        ("A", t0, 3, 17, True, False, True),
        ("A", t0 + 300, 9, 11, True, True, True),
    ]
    assert forecast_sql.unmapped_station_ids(con, files, "2026-06-01", "2026-06-02") == {"legacy-7"}


def _weekday_history(days: list[date], dip: dict[date, int], empty: set[date]) -> list[dict]:
    """10 bikes 7:00-9:30 local every 5 min; from 8:20 on, ``dip[day]`` fewer.

    On ``empty`` days the station has 0 bikes at 7:30, 7:35 and 7:40 (slot 30).
    """
    rows = []
    for d in days:
        t = local(d, 7, 0)
        while t <= local(d, 9, 30):
            bikes = 10 - (dip[d] if t >= local(d, 8, 20) else 0)
            if d in empty and local(d, 7, 30) <= t <= local(d, 7, 40):
                bikes = 0
            rows.append(obs("A", t, bikes, 20 - bikes))
            t += timedelta(minutes=5)
    return rows


def test_drop_ge_from_known_history(tmp_path):
    # Two working weeks either side of a month boundary (exercises the
    # month-at-a-time chunking). 10 weekdays x 3 rows in slot 32 (8:00-8:15)
    # = 30 samples >= MIN_SAMPLES; each weekday's three rows all see that
    # day's dip at 8:20 inside their 30-minute window.
    days = [date(2025, 5, d) for d in range(26, 31)] + [date(2025, 6, d) for d in range(2, 7)]
    drops = [0, 1, 1, 2, 2, 2, 3, 3, 3, 3]
    history = _weekday_history(days, dict(zip(days, drops)), empty=set(days[:2]))
    files = write_parquet(tmp_path / "h.parquet", history)
    out = tmp_path / "forecast" / "profile.csv"

    stats = build_profile.build_profile(files, date(2025, 5, 26), date(2025, 6, 7), out)

    with open(out, newline="") as f:
        rows = {(r["station_id"], int(r["day_type"]), int(r["slot"])): r for r in csv.DictReader(f)}
    r = rows[("A", 0, 32)]
    assert int(r["n"]) == 30
    bikes = parse_array(r["bikes_drop_ge"])
    assert len(bikes) == MAX_K
    assert bikes[:3] == [0.9, 0.7, 0.4]
    assert bikes[3:] == [0.0] * (MAX_K - 3)
    # docks only rise here, so they never drop
    assert parse_array(r["docks_drop_ge"]) == [0.0] * MAX_K
    # net change at +30 min is -dip for all three rows of a day: median of
    # 3x0, 6x-1, 9x-2, 12x-3 (30 values) is -2; docks mirror it.
    assert float(r["bikes_net_median"]) == -2.0
    assert float(r["docks_net_median"]) == 2.0
    # Rows already at 0 bikes are not part of the bikes profile (it is
    # P(drop >= k | bikes > 0)): slot 30 has 30 docks rows but only 24 bikes
    # rows, and n is the smaller count. Its bikes never drop from 10 there.
    empty_slot = rows[("A", 0, 30)]
    assert int(empty_slot["n"]) == 24
    assert parse_array(empty_slot["bikes_drop_ge"]) == [0.0] * MAX_K
    # weekends have no data, and every written bucket meets MIN_SAMPLES
    assert all(k[1] == 0 for k in rows)
    assert all(int(v["n"]) >= 20 for v in rows.values())
    assert stats["rows"] == len(rows)
    # temp space is cleaned up; the sidecar meta records the window
    assert not (out.parent / "tmp").exists()
    meta = json.loads(build_profile.meta_path(out).read_text())
    assert meta["train"] == ["2025-05-26", "2025-06-07"]
    assert meta["profile_built_at"].endswith("Z")


def test_sql_and_python_agree(tmp_path):
    rng = random.Random(7)
    starts = (
        datetime(2026, 3, 6, 20, 0, tzinfo=UTC),  # Fri evening -> Sun spring-forward
        datetime(2026, 10, 30, 20, 0, tzinfo=UTC),  # Fri evening -> Sun fall-back (1 am twice)
    )
    rows = []
    for sid, start in [(sid, start) for sid in ("S1", "S2", "S3") for start in starts]:
        for i in range(44 * 12):
            rows.append(
                obs(
                    sid,
                    start + timedelta(minutes=5 * i, seconds=rng.randint(0, 299)),
                    rng.choice([0, 0, 1, 2, 3, 5, 9, 15, 16, 30]),
                    rng.choice([0, 1, 2, 4, 8, 15, 22]),
                    is_installed=rng.choice([True, True, True, False, None]),
                    is_renting=rng.choice([True, True, True, False, None]),
                    is_returning=rng.choice([True, True, True, False]),
                )
            )
    files = write_parquet(tmp_path / "h.parquet", rows)

    values = [0.0, 0.3, 0.4, 0.5, 0.6, 0.7, 1.0, 0.2999, 0.6501]
    profile = {}
    for sid in ("S1", "S2", "S3"):
        for day_type in (0, 1):
            for slot in range(96):
                if rng.random() < 0.15:
                    continue  # no bucket for this slot
                profile[(sid, day_type, slot)] = (
                    [rng.choice(values) for _ in range(MAX_K)],
                    [rng.choice(values) for _ in range(MAX_K)],
                )
    csv_path = tmp_path / "profile.csv"
    with open(csv_path, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(build_profile.CSV_COLUMNS)
        for (sid, day_type, slot), (b, d) in profile.items():
            w.writerow([sid, day_type, slot, 25, pg_array(b), pg_array(d), -1.0, 1.0])

    con = duckdb.connect()
    con.execute(f"CREATE TABLE prof AS {forecast_sql.profile_sql(str(csv_path))}")
    preds = forecast_sql.predictions_sql(
        forecast_sql.windows_sql(forecast_sql.grid_sql(files, "2026-03-06", "2026-11-03")), "prof"
    )
    warn_cols = ", ".join(
        f"{forecast_sql.warn_sql('p_bikes', thr)}, {forecast_sql.warn_sql('p_docks', thr)}"
        for thr in backtest.THRESHOLDS
    )
    got = con.execute(
        "SELECT station_id, epoch(t), day_type, slot, bikes, docks, is_installed, is_renting, "
        f"is_returning, p_bikes, p_docks, {warn_cols} FROM ({preds})"
    ).fetchall()

    assert len(got) > 3000
    # both 1:00-1:59 am hours of the fall-back day are in the grid
    repeated = [
        e
        for _, e, *_ in got
        if datetime.fromtimestamp(e, NY).date() == date(2026, 11, 1)
        and datetime.fromtimestamp(e, NY).hour == 1
    ]
    assert len({datetime.fromtimestamp(e, NY).utcoffset() for e in repeated}) == 2
    forecast = 0
    for (
        station,
        epoch,
        day_type,
        slot,
        bikes,
        docks,
        inst,
        renting,
        returning,
        pb,
        pd,
        *warns,
    ) in got:
        t = datetime.fromtimestamp(epoch, UTC)
        assert (day_type, slot) == slot_of(t)
        bucket = profile.get((station, day_type, slot))
        expected = {}
        for kind, current, open_ in (("bikes", bikes, renting), ("docks", docks, returning)):
            eligible = inst is not False and bool(open_) and current > 0
            if eligible and bucket is not None:
                arr = bucket[0] if kind == "bikes" else bucket[1]
                expected[kind] = run_out_probability(current, arr)
            else:
                expected[kind] = None
        assert (pb, pd) == (expected["bikes"], expected["docks"])
        for i, thr in enumerate(backtest.THRESHOLDS):
            for j, kind in enumerate(("bikes", "docks")):
                p = expected[kind]
                assert warns[2 * i + j] == (p is not None and p >= thr)
        forecast += pb is not None
    assert forecast > 100


def _scenario_day(d: date, gap: datetime | None = None) -> list[dict]:
    """Station A 9:00-12:00 local, 5 bikes / 10 docks, minus an optional gap."""
    rows = []
    t = local(d, 9, 0)
    while t <= local(d, 12, 0):
        if gap is None or t != gap:
            rows.append(obs("A", t, 5, 10))
        t += timedelta(minutes=5)
    return rows


def _set(rows: list[dict], at: datetime, **fields) -> None:
    for r in rows:
        if r["fetched_at"] == at:
            r.update(fields)


def _day_with_hit_and_miss(d: date) -> list[dict]:
    rows = _scenario_day(d)
    _set(rows, local(d, 10, 25), num_bikes_available=0)  # warned by 10:00-10:10
    _set(rows, local(d, 11, 0), num_bikes_available=0)  # nobody warned
    _set(rows, local(d, 11, 30), num_bikes_available=0, is_renting=False)  # ineligible
    return rows


def test_backtest_counts_miss_and_unscored(tmp_path):
    # Profile: only weekday slot 40 (10:00-10:15) at station A has a bikes
    # risk (0.65), so warnings fire at 10:00, 10:05, 10:10 local each weekday
    # for thresholds <= 0.6 and never at 0.7.
    csv_path = tmp_path / "forecast" / "profile.csv"
    csv_path.parent.mkdir()
    with open(csv_path, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(build_profile.CSV_COLUMNS)
        w.writerow(["A", 0, 40, 30, pg_array([0.65] * MAX_K), pg_array([0.0] * MAX_K), -1, 1])
    build_profile.meta_path(csv_path).write_text(
        json.dumps(
            {"train": ["2025-06-01", "2026-05-01"], "profile_built_at": "2026-12-01T00:00:00Z"}
        )
    )

    select_day = date(2026, 5, 6)  # Wed
    day1, day2 = date(2026, 6, 3), date(2026, 6, 4)  # Wed, Thu
    day3, day4 = date(2026, 6, 5), date(2026, 6, 8)  # Fri, Mon
    rows = _day_with_hit_and_miss(select_day) + _day_with_hit_and_miss(day1)
    # Day 2: missing poll at 10:35 -> 10:00 is checkable (false alarm), 10:05
    # and 10:10 are unscored; the 10:50 run-out has a gap before it -> unscored.
    day2_rows = _scenario_day(day2, gap=local(day2, 10, 35))
    _set(day2_rows, local(day2, 10, 50), num_bikes_available=0)
    rows += day2_rows
    # Day 3: the only run-out is at 10:40 = exactly 30 min after the 10:10
    # warning: a hit for 10:10 (zero at t+30), and warned (10:10 is b-6);
    # 10:00 and 10:05 are false alarms.
    day3_rows = _scenario_day(day3)
    _set(day3_rows, local(day3, 10, 40), num_bikes_available=0)
    # Day 4: run-out at 10:45; the nearest warning (10:10) is b-7 -> missed,
    # and all three warnings are false alarms.
    day4_rows = _scenario_day(day4)
    _set(day4_rows, local(day4, 10, 45), num_bikes_available=0)
    rows += day3_rows + day4_rows
    # Training data just before the selection window: 5 bikes until 23:55,
    # then 0 at 00:00 on May 1. Selection scoring must not read training
    # rows, so this is not a (missed) run-out event in the selection window.
    t = local(date(2026, 4, 30), 23, 30)
    while t <= local(date(2026, 5, 1), 0, 30):
        rows.append(obs("A", t, 0 if t == local(date(2026, 5, 1), 0, 0) else 5, 10))
        t += timedelta(minutes=5)
    rows.append({**obs(None, local(day1, 9, 0), 3, 3), "station_id": "legacy-1"})
    files = write_parquet(tmp_path / "h.parquet", rows)

    result = backtest.run_backtest(
        files,
        csv_path,
        select=(date(2026, 5, 1), date(2026, 6, 1)),
        test=(date(2026, 6, 1), date(2026, 6, 9)),
    )

    # Selection: 0.3-0.6 tie at hit 1.0 - miss 0.5; 0.7 never warns -> the
    # tie goes to the higher threshold.
    assert result["threshold"] == 0.6
    per = {p["threshold"]: p for p in result["per_threshold"]}
    assert list(per) == list(backtest.THRESHOLDS)
    assert per[0.6] == {"threshold": 0.6, "hit_rate": 1.0, "miss_rate": 0.5, "warnings": 3}
    assert per[0.7] == {"threshold": 0.7, "hit_rate": None, "miss_rate": 1.0, "warnings": 0}

    # Test window at 0.6: 12 warnings = 3 hits (day 1) + 1 false alarm + 2
    # unscored (day 2) + 1 hit + 2 false alarms (day 3) + 3 false alarms
    # (day 4); events = warned + missed (day 1), unscored (day 2), warned
    # (day 3), missed (day 4).
    assert result["warnings"] == 12
    assert result["checked"] == 10
    assert result["hits"] == 4
    assert result["unscored"] == 2
    assert result["hit_rate"] == 0.4
    assert result["events"] == 4
    assert result["missed"] == 2
    assert result["events_unscored"] == 1
    assert result["miss_rate"] == 0.5
    assert result["unmapped_stations"] == 1
    assert result["method"] == "change-profile"
    assert result["train"] == ["2025-06-01", "2026-05-01"]
    assert result["select"] == ["2026-05-01", "2026-06-01"]
    assert result["test"] == ["2026-06-01", "2026-06-09"]
    assert result["profile_built_at"] == "2026-12-01T00:00:00Z"
    assert not (csv_path.parent / "tmp").exists()


def _baseline_day(d: date, run_out: bool) -> list[dict]:
    """Station B 9:00-12:00 local at 5 bikes, except 3, 2, 1 at 10:00, 10:05, 10:10.

    With ``run_out``: 0 at 10:15 (warned by every rule), 2 at 11:00 (a false
    alarm for k >= 2), and 0 at 11:40 with 5 in all six buckets before it
    (missed by every rule). Without: it recovers to 5 at 10:15, nothing else.
    """
    values = {(10, 0): 3, (10, 5): 2, (10, 10): 1}
    if run_out:
        values.update({(10, 15): 0, (11, 0): 2, (11, 40): 0})
    rows = []
    t = local(d, 9, 0)
    while t <= local(d, 12, 0):
        bikes = values.get((t.hour, t.minute), 5)
        rows.append(obs("B", t, bikes, 20 - bikes))
        t += timedelta(minutes=5)
    return rows


def test_backtest_reports_baseline_and_calibration(tmp_path):
    # Weekday slot 40 (10:00-10:15) is the only profile bucket: from 3, 2, 1
    # bikes the chance of running out is 0.45, 0.85, 0.95.
    csv_path = tmp_path / "forecast" / "profile.csv"
    csv_path.parent.mkdir()
    drop_ge = [0.95, 0.85, 0.45] + [0.2] * (MAX_K - 3)
    with open(csv_path, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(build_profile.CSV_COLUMNS)
        w.writerow(["B", 0, 40, 30, pg_array(drop_ge), pg_array([0.0] * MAX_K), -1, 1])
    build_profile.meta_path(csv_path).write_text(
        json.dumps(
            {"train": ["2025-06-01", "2026-05-01"], "profile_built_at": "2026-12-01T00:00:00Z"}
        )
    )
    rows = (
        _baseline_day(date(2026, 5, 6), run_out=True)  # selection (Wed)
        + _baseline_day(date(2026, 6, 3), run_out=True)  # test (Wed)
        + _baseline_day(date(2026, 6, 4), run_out=False)  # test (Thu)
    )
    files = write_parquet(tmp_path / "h.parquet", rows)

    result = backtest.run_backtest(
        files,
        csv_path,
        select=(date(2026, 5, 1), date(2026, 6, 1)),
        test=(date(2026, 6, 1), date(2026, 6, 9)),
    )

    # Baseline "warn when bikes <= k", k picked on May by hit rate - miss rate:
    # k=1 warns at 10:10 only (1 hit; 11:40 missed): 1.0 - 0.5. k=2 adds 10:05
    # and the 11:00 false alarm: 0.6667 - 0.5. k=3 adds 10:00: 0.75 - 0.5.
    baseline = result["baseline"]
    assert baseline["per_k"] == [
        {"k": 1, "hit_rate": 1.0, "miss_rate": 0.5, "warnings": 1},
        {"k": 2, "hit_rate": 0.6667, "miss_rate": 0.5, "warnings": 3},
        {"k": 3, "hit_rate": 0.75, "miss_rate": 0.5, "warnings": 4},
    ]
    # Scored on the test days with k=1: 10:10 on Jun 3 (hit) and Jun 4 (false
    # alarm); run-outs at 10:15 (warned) and 11:40 (missed) on Jun 3.
    assert {key: v for key, v in baseline.items() if key != "per_k"} == {
        "k": 1,
        "hit_rate": 0.5,
        "miss_rate": 0.5,
        "warnings": 2,
        "checked": 2,
        "hits": 1,
        "unscored": 0,
        "events": 2,
        "missed": 1,
        "events_unscored": 0,
    }

    # Calibration on the test days: each probability is seen once a day, and
    # comes true on Jun 3 only. 0.95 falls in the closed top band.
    assert result["calibration"] == [
        {"lo": 0.3, "hi": 0.4, "checked": 0, "hits": 0, "hit_rate": None},
        {"lo": 0.4, "hi": 0.5, "checked": 2, "hits": 1, "hit_rate": 0.5},
        {"lo": 0.5, "hi": 0.6, "checked": 0, "hits": 0, "hit_rate": None},
        {"lo": 0.6, "hi": 0.7, "checked": 0, "hits": 0, "hit_rate": None},
        {"lo": 0.7, "hi": 0.8, "checked": 0, "hits": 0, "hit_rate": None},
        {"lo": 0.8, "hi": 0.9, "checked": 2, "hits": 1, "hit_rate": 0.5},
        {"lo": 0.9, "hi": 1.0, "checked": 2, "hits": 1, "hit_rate": 0.5},
    ]


def test_backtest_refuses_overlapping_windows(tmp_path):
    csv_path = tmp_path / "profile.csv"
    csv_path.write_text(",".join(build_profile.CSV_COLUMNS) + "\n")
    build_profile.meta_path(csv_path).write_text(
        json.dumps({"train": ["2025-06-01", "2026-05-01"], "profile_built_at": "x"})
    )
    with pytest.raises(ValueError, match="overlap"):
        backtest.run_backtest(
            "unused",
            csv_path,
            (date(2026, 4, 1), date(2026, 6, 1)),
            (date(2026, 6, 1), date(2026, 7, 1)),
        )
    with pytest.raises(ValueError, match="overlap"):
        backtest.run_backtest(
            "unused",
            csv_path,
            (date(2026, 5, 1), date(2026, 6, 2)),
            (date(2026, 6, 1), date(2026, 7, 1)),
        )


def test_backtest_cli_needs_profile_meta(tmp_path, capsys):
    csv_path = tmp_path / "profile.csv"
    csv_path.write_text(",".join(build_profile.CSV_COLUMNS) + "\n")
    with pytest.raises(SystemExit) as exc:
        backtest.main(
            [
                "--data",
                str(tmp_path),
                "--profile",
                str(csv_path),
                "--select",
                "2026-05-01..2026-06-01",
                "--test",
                "2026-06-01..2026-09-28",
                "--out",
                str(tmp_path / "b.json"),
            ]
        )
    assert exc.value.code == 2
    assert "run build_profile.py first" in capsys.readouterr().err
