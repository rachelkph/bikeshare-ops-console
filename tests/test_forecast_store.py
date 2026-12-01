import csv
import json
import logging
import os
from datetime import UTC, datetime, timedelta

import psycopg
import pytest
from psycopg.types.json import Jsonb

from opsconsole import __main__ as cli
from opsconsole.config import Settings
from opsconsole.db import PollRecord, record_poll
from opsconsole.forecast.model import slot_of
from opsconsole.forecast.store import (
    ProfileLoadError,
    backtest_label,
    load_profile,
    predict_and_record,
    purge_forecast,
    refresh_track_record,
    score_due,
    stored_track_record,
    track_record,
)
from opsconsole.maintenance import run_maintenance

pytestmark = pytest.mark.db

# Wed, 17:40 EDT -> day_type 0 (weekday), slot 70.
POLLED_AT = datetime(2026, 7, 15, 21, 40, tzinfo=UTC)
DAY_TYPE, SLOT = slot_of(POLLED_AT)

ARRAY_15 = "{" + ",".join(f"{0.9 - 0.05 * i:.2f}" for i in range(15)) + "}"
ARRAY_14 = "{" + ",".join(f"{0.9 - 0.05 * i:.2f}" for i in range(14)) + "}"

HEADER = ["station_id", "day_type", "slot", "n", "bikes_drop_ge", "docks_drop_ge", "bikes_net_median", "docks_net_median"]


def _row(station_id: str, day_type=0, slot=70, n=25, bikes_arr=ARRAY_15, docks_arr=ARRAY_15, bikes_m=-6.0, docks_m=3.0):
    return [station_id, day_type, slot, n, bikes_arr, docks_arr, bikes_m, docks_m]


def write_csv(path, rows):
    # The array fields contain commas, so they must go through csv.writer's
    # quoting rather than being joined/written as a raw string.
    with open(path, "w", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(HEADER)
        writer.writerows(rows)


def write_meta(path, threshold=0.8, profile_built_at="2026-11-01T00:00:00+00:00", **extra):
    path.write_text(json.dumps({"threshold": threshold, "profile_built_at": profile_built_at, **extra}))


def tables(conn):
    rows = conn.execute("select tablename from pg_tables where schemaname='public'").fetchall()
    return {r[0] for r in rows}


def test_migration_creates_forecast_tables(db):
    assert {"forecast_profile", "forecast_meta", "forecast_warnings", "forecast_events"} <= tables(db)


def _indexes(conn, table):
    return [
        r[0]
        for r in conn.execute(
            "select indexdef from pg_indexes where tablename = %s", (table,)
        ).fetchall()
    ]


def test_forecast_warnings_storage_is_slim(db):
    columns = [
        r[0]
        for r in db.execute(
            "select column_name from information_schema.columns "
            "where table_name = 'forecast_warnings' order by ordinal_position"
        ).fetchall()
    ]
    assert "id" not in columns
    assert "reason" not in columns
    assert "current" in columns
    pk = db.execute(
        "select a.attname from pg_index i "
        "join pg_attribute a on a.attrelid = i.indrelid and a.attnum = any(i.indkey) "
        "where i.indrelid = 'forecast_warnings'::regclass and i.indisprimary "
        "order by array_position(i.indkey::int2[], a.attnum)"
    ).fetchall()
    assert [r[0] for r in pk] == ["station", "kind", "made_at"]
    # The primary key plus one BRIN on made_at, nothing else.
    others = [d for d in _indexes(db, "forecast_warnings") if "_pkey" not in d]
    assert len(others) == 1 and "USING brin (made_at)" in others[0]
    options = db.execute(
        "select reloptions from pg_class where relname = 'forecast_warnings'"
    ).fetchone()[0]
    assert "fillfactor=85" in options
    assert any("(occurred_at)" in d for d in _indexes(db, "forecast_events"))


def test_load_profile_replaces_and_maps_ids(db, tmp_path):
    sid_a = db.execute("insert into stations (station_id) values ('uuid-a') returning id").fetchone()[0]
    sid_b = db.execute("insert into stations (station_id) values ('uuid-b') returning id").fetchone()[0]
    db.commit()

    profile1 = tmp_path / "profile1.csv"
    meta1 = tmp_path / "meta1.json"
    write_csv(profile1, [_row("uuid-a"), _row("uuid-unknown")])
    write_meta(meta1, threshold=0.8, profile_built_at="2026-11-01T00:00:00+00:00")

    result = load_profile(db, profile1, meta1)
    assert result.rows == 1
    assert result.unknown_stations == 1

    rows = db.execute("select station, day_type, slot, n from forecast_profile").fetchall()
    assert rows == [(sid_a, 0, 70, 25)]

    meta_rows = dict(db.execute("select key, value from forecast_meta").fetchall())
    assert meta_rows["threshold"] == 0.8
    assert meta_rows["profile_built_at"] == "2026-11-01T00:00:00+00:00"
    assert meta_rows["backtest"]["threshold"] == 0.8

    # Second load, different CSV: only this one remains.
    profile2 = tmp_path / "profile2.csv"
    meta2 = tmp_path / "meta2.json"
    write_csv(profile2, [_row("uuid-b", slot=50, n=30)])
    write_meta(meta2, threshold=0.9, profile_built_at="2026-12-01T00:00:00+00:00")

    result2 = load_profile(db, profile2, meta2)
    assert result2.rows == 1
    assert result2.unknown_stations == 0

    rows2 = db.execute("select station, slot, n from forecast_profile").fetchall()
    assert rows2 == [(sid_b, 50, 30)]

    meta_rows2 = dict(db.execute("select key, value from forecast_meta").fetchall())
    assert meta_rows2["threshold"] == 0.9
    assert meta_rows2["profile_built_at"] == "2026-12-01T00:00:00+00:00"


def test_load_profile_stores_rows_slot_by_slot(db, tmp_path):
    """Rows are inserted ordered by (day_type, slot, station), so one slot's rows sit together."""
    ids = {
        sid: db.execute(
            "insert into stations (station_id) values (%s) returning id", (sid,)
        ).fetchone()[0]
        for sid in ("uuid-a", "uuid-b", "uuid-c")
    }
    db.commit()
    rows = [
        _row(sid, day_type=dt, slot=slot)
        for sid in ("uuid-c", "uuid-a", "uuid-b")
        for dt, slot in ((1, 3), (0, 70), (0, 2))
    ]
    profile = tmp_path / "profile.csv"
    meta = tmp_path / "meta.json"
    write_csv(profile, rows)
    write_meta(meta)

    load_profile(db, profile, meta)

    physical = db.execute(
        "select day_type, slot, station from forecast_profile order by ctid"
    ).fetchall()
    assert len(physical) == 9
    assert physical == sorted(physical)
    assert {r[2] for r in physical} == set(ids.values())


def test_load_profile_rejects_bad_array_length(db, tmp_path):
    db.execute("insert into stations (station_id) values ('uuid-a')")
    db.commit()

    good_profile = tmp_path / "good.csv"
    good_meta = tmp_path / "good_meta.json"
    write_csv(good_profile, [_row("uuid-a")])
    write_meta(good_meta)
    assert load_profile(db, good_profile, good_meta).rows == 1

    bad_profile = tmp_path / "bad.csv"
    bad_meta = tmp_path / "bad_meta.json"
    write_csv(bad_profile, [_row("uuid-a", bikes_arr=ARRAY_14)])
    write_meta(bad_meta, threshold=0.5, profile_built_at="2026-12-15T00:00:00+00:00")

    with pytest.raises(psycopg.Error):
        load_profile(db, bad_profile, bad_meta)

    # The whole load rolled back: the previous (good) profile and meta are untouched.
    rows = db.execute("select n from forecast_profile").fetchall()
    assert rows == [(25,)]
    meta_rows = dict(db.execute("select key, value from forecast_meta").fetchall())
    assert meta_rows["threshold"] == 0.8


def test_load_profile_missing_required_meta_key_raises_and_loads_nothing(db, tmp_path):
    db.execute("insert into stations (station_id) values ('uuid-a')")
    db.commit()

    profile = tmp_path / "profile.csv"
    meta = tmp_path / "meta.json"
    write_csv(profile, [_row("uuid-a")])
    meta.write_text(json.dumps({"threshold": 0.8}))  # missing profile_built_at

    with pytest.raises(ProfileLoadError):
        load_profile(db, profile, meta)

    assert db.execute("select count(*) from forecast_profile").fetchone()[0] == 0
    assert db.execute("select count(*) from forecast_meta").fetchone()[0] == 0


# --- predict_and_record -----------------------------------------------------


def _station(db, station_id):
    return db.execute(
        "INSERT INTO stations (station_id) VALUES (%s) RETURNING id", (station_id,)
    ).fetchone()[0]


def _latest(
    db,
    station,
    bikes=5,
    docks=5,
    is_installed=True,
    is_renting=True,
    is_returning=True,
    polled_at=POLLED_AT,
):
    db.execute(
        "INSERT INTO station_latest "
        "(station, polled_at, bikes, docks, is_installed, is_renting, is_returning) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s)",
        (station, polled_at, bikes, docks, is_installed, is_renting, is_returning),
    )


def _profile(
    db,
    station,
    day_type=DAY_TYPE,
    slot=SLOT,
    n=25,
    bikes_drop_ge=None,
    docks_drop_ge=None,
    bikes_net_median=-6.0,
    docks_net_median=3.0,
):
    db.execute(
        "INSERT INTO forecast_profile "
        "(station, day_type, slot, n, bikes_drop_ge, docks_drop_ge, "
        "bikes_net_median, docks_net_median) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
        (
            station,
            day_type,
            slot,
            n,
            bikes_drop_ge or [0.9] * 15,
            docks_drop_ge or [0.1] * 15,
            bikes_net_median,
            docks_net_median,
        ),
    )


def _set_threshold(db, threshold):
    db.execute("INSERT INTO forecast_meta (key, value) VALUES ('threshold', %s)", (Jsonb(threshold),))


def test_predict_without_profile_is_noop(db):
    station = _station(db, "uuid-a")
    _latest(db, station)
    # No forecast_meta row at all (profile never loaded).
    db.commit()

    result = predict_and_record(db, POLLED_AT)

    assert result.status == "no_profile"
    assert result.warnings == 0
    assert result.eligible == 0
    assert result.no_bucket == 0
    assert db.execute("select count(*) from forecast_warnings").fetchone()[0] == 0


def test_predicts_bikes_and_docks_with_eligibility(db):
    both = _station(db, "uuid-both")
    _latest(db, both, bikes=3, docks=2, is_renting=True, is_returning=True)
    _profile(db, both, docks_drop_ge=[0.9] * 15)  # both kinds have a high enough drop_ge to warn

    not_renting = _station(db, "uuid-not-renting")
    _latest(db, not_renting, bikes=3, docks=2, is_renting=False, is_returning=True)
    _profile(db, not_renting, docks_drop_ge=[0.9] * 15)

    not_returning = _station(db, "uuid-not-returning")
    _latest(db, not_returning, bikes=3, docks=2, is_renting=True, is_returning=False)
    _profile(db, not_returning)

    already_zero = _station(db, "uuid-already-zero")
    _latest(db, already_zero, bikes=0, docks=5, is_renting=True, is_returning=True)
    # docks_drop_ge stays low (0.1) so the open-dock side never crosses the threshold.
    _profile(db, already_zero)

    _set_threshold(db, 0.5)
    db.commit()

    result = predict_and_record(db, POLLED_AT)

    assert result.status == "ok"
    assert result.eligible == 6  # 2 kinds x 4 stations, minus the 2 ineligible kinds
    assert result.warnings == 4

    rows = {
        (station, kind)
        for station, kind in db.execute("select station, kind from forecast_warnings").fetchall()
    }
    assert (both, "bikes") in rows
    assert (both, "docks") in rows
    assert (not_renting, "bikes") not in rows  # is_renting=False
    assert (not_renting, "docks") in rows
    assert (not_returning, "docks") not in rows  # is_returning=False
    assert (not_returning, "bikes") in rows
    assert (already_zero, "bikes") not in rows  # already 0, never forecast
    assert (already_zero, "docks") not in rows  # docks_drop_ge too low


def test_predict_records_current_count(db):
    station = _station(db, "uuid-a")
    _latest(db, station, bikes=3, docks=2)
    _profile(db, station, bikes_drop_ge=[0.9] * 15, docks_drop_ge=[0.1] * 15)
    _set_threshold(db, 0.5)
    db.commit()

    predict_and_record(db, POLLED_AT)

    assert db.execute(
        "select station, kind, made_at, current, eta_minutes from forecast_warnings"
    ).fetchall() == [(station, "bikes", POLLED_AT, 3, 15)]


def test_not_installed_station_is_never_forecast(db):
    station = _station(db, "uuid-removed")
    _latest(db, station, bikes=3, docks=2, is_installed=False)
    _profile(db, station, bikes_drop_ge=[0.9] * 15, docks_drop_ge=[0.9] * 15)
    _set_threshold(db, 0.5)
    db.commit()

    result = predict_and_record(db, POLLED_AT)

    assert (result.eligible, result.warnings) == (0, 0)
    assert db.execute("select count(*) from forecast_warnings").fetchone()[0] == 0


def test_predict_twice_for_one_poll_is_idempotent(db):
    station = _station(db, "uuid-a")
    _latest(db, station, bikes=3, docks=2)
    _profile(db, station, docks_drop_ge=[0.9] * 15)
    _set_threshold(db, 0.5)
    db.commit()

    first = predict_and_record(db, POLLED_AT)
    second = predict_and_record(db, POLLED_AT)

    assert first.warnings == second.warnings == 2
    assert db.execute("select count(*) from forecast_warnings").fetchone()[0] == 2


def _predicted_at(db):
    row = db.execute("select value from forecast_meta where key = 'predicted_at'").fetchone()
    return None if row is None else row[0]


def test_successful_prediction_records_predicted_at_even_with_no_warnings(db):
    station = _station(db, "uuid-a")
    _latest(db, station, bikes=3, docks=5)
    _profile(db, station, bikes_drop_ge=[0.1] * 15)  # nothing crosses the threshold
    _set_threshold(db, 0.5)
    db.commit()

    result = predict_and_record(db, POLLED_AT)

    assert (result.status, result.warnings) == ("ok", 0)
    assert _predicted_at(db) == POLLED_AT.isoformat()


def test_no_profile_does_not_record_predicted_at(db):
    _latest(db, _station(db, "uuid-a"))
    db.commit()

    assert predict_and_record(db, POLLED_AT).status == "no_profile"
    assert _predicted_at(db) is None


def test_station_without_bucket_skipped(db):
    station = _station(db, "uuid-a")
    _latest(db, station)
    # No forecast_profile row for this station/slot at all.
    _set_threshold(db, 0.5)
    db.commit()

    result = predict_and_record(db, POLLED_AT)

    assert result.status == "ok"
    assert result.no_bucket == 1
    assert result.eligible == 0
    assert result.warnings == 0


def test_threshold_from_meta(db):
    station = _station(db, "uuid-a")
    _latest(db, station, bikes=3, docks=5)
    _profile(db, station, bikes_drop_ge=[0.6] * 15)
    _set_threshold(db, 0.9)
    db.commit()

    below = predict_and_record(db, POLLED_AT)
    assert below.status == "ok"
    assert below.warnings == 0  # 0.6 < 0.9

    db.execute("UPDATE forecast_meta SET value = %s WHERE key = 'threshold'", (Jsonb(0.5),))
    db.commit()

    above = predict_and_record(db, POLLED_AT)
    assert above.warnings == 1  # 0.6 >= 0.5


def test_threshold_exact_match_produces_warning(db):
    """A stored share exactly equal to the threshold must still warn.

    Profile arrays are Postgres real (float4); comparing with a plain ``>=``
    on a value recomputed at double precision risks a stored share like 0.7
    landing a hair below the threshold. ``round(p, 4) >= threshold`` is the
    guard against that, and this pins the exact-match case either way.
    """
    station = _station(db, "uuid-a")
    _latest(db, station, bikes=3, docks=5)
    drop_ge = [0.9, 0.8, 0.7] + [0.1] * 12  # index 2 (k=3) == 0.7
    _profile(db, station, bikes_drop_ge=drop_ge, docks_drop_ge=[0.1] * 15)
    _set_threshold(db, 0.7)
    db.commit()

    result = predict_and_record(db, POLLED_AT)

    assert result.warnings == 1
    row = db.execute(
        "select probability from forecast_warnings where station = %s and kind = 'bikes'",
        (station,),
    ).fetchone()
    assert row is not None


# --- score_due, track_record, purge_forecast (Task 5) -------------------------

T0 = datetime(2026, 7, 15, 21, 0, tzinfo=UTC)  # 17:00 EDT
MIN = timedelta(minutes=1)


def _polls(db, start, end, skip=()):
    """An ok poll every 5 minutes in [start, end], except at the times in ``skip``."""
    t = start
    while t <= end:
        if t not in skip:
            record_poll(db, PollRecord(t, True))
        t += 5 * MIN


def _snap(db, station, at, bikes=5, docks=5, last_reported=None, is_renting=True, is_returning=True):
    db.execute(
        "INSERT INTO station_snapshots (station, polled_at, last_reported, bikes, docks, "
        "is_installed, is_renting, is_returning) VALUES (%s, %s, %s, %s, %s, true, %s, %s)",
        (station, at, last_reported or at, bikes, docks, is_renting, is_returning),
    )


def _warn(db, station, made_at, kind="bikes", outcome=None):
    """Insert a warning; returns its key (station, kind, made_at)."""
    db.execute(
        "INSERT INTO forecast_warnings (made_at, station, kind, probability, eta_minutes, current, "
        "outcome, scored_at) VALUES (%s, %s, %s, 0.8, 20, 3, %s, %s)",
        (made_at, station, kind, outcome, made_at if outcome else None),
    )
    return station, kind, made_at


_BY_KEY = "where station = %s and kind = %s and made_at = %s"


def _outcome(db, key):
    return db.execute(f"select outcome from forecast_warnings {_BY_KEY}", key).fetchone()[0]


def _event(db, station, occurred_at, kind="bikes", warned=False, outcome="scored"):
    db.execute(
        "INSERT INTO forecast_events (station, kind, occurred_at, warned, outcome) "
        "VALUES (%s, %s, %s, %s, %s)",
        (station, kind, occurred_at, warned, outcome),
    )


def test_hit_and_false_alarm(db):
    hit = _station(db, "uuid-hit")
    miss = _station(db, "uuid-false")
    _polls(db, T0 - 60 * MIN, T0 + 60 * MIN)
    _snap(db, hit, T0 - 60 * MIN, bikes=3)
    _snap(db, hit, T0 + 15 * MIN, bikes=0)
    _snap(db, miss, T0 - 60 * MIN, bikes=3)
    _snap(db, miss, T0 + 10 * MIN, bikes=1)
    _snap(db, miss, T0 + 35 * MIN, bikes=0)  # after the window: does not count
    _latest(db, hit, bikes=0, polled_at=T0 + 30 * MIN)
    _latest(db, miss, bikes=1, polled_at=T0 + 30 * MIN)
    db.execute("UPDATE station_latest SET last_reported = polled_at")
    w_hit = _warn(db, hit, T0)
    w_false = _warn(db, miss, T0)
    w_later = _warn(db, miss, T0 + 5 * MIN)  # window ends T0+35: not due at now=T0+35

    result = score_due(db, T0 + 35 * MIN)

    assert (result.hits, result.false_alarms, result.unscored) == (1, 1, 0)
    assert _outcome(db, w_hit) == "hit"
    assert _outcome(db, w_false) == "false_alarm"
    assert _outcome(db, w_later) is None
    scored_at = db.execute(f"select scored_at from forecast_warnings {_BY_KEY}", w_hit).fetchone()[0]
    assert scored_at == T0 + 35 * MIN

    # Idempotent: a rerun at the same time changes nothing.
    again = score_due(db, T0 + 35 * MIN)
    assert (again.hits, again.false_alarms, again.unscored, again.events) == (0, 0, 0, 0)

    # Five minutes later the T0+5 warning is due; its window (T0+5, T0+35] holds the 0.
    later = score_due(db, T0 + 40 * MIN)
    assert (later.hits, later.false_alarms, later.unscored) == (1, 0, 0)
    assert _outcome(db, w_later) == "hit"


def test_zero_carried_into_window_is_hit(db):
    station = _station(db, "uuid-a")
    _polls(db, T0 - 60 * MIN, T0 + 30 * MIN)
    _snap(db, station, T0 - 60 * MIN, bikes=3)
    _snap(db, station, T0 - 10 * MIN, bikes=0)  # still 0 through the window: no new row
    _latest(db, station, bikes=0, polled_at=T0 + 30 * MIN)
    db.execute("UPDATE station_latest SET last_reported = polled_at")
    w = _warn(db, station, T0)

    result = score_due(db, T0 + 35 * MIN)

    assert result.hits == 1
    assert _outcome(db, w) == "hit"


def test_gap_in_window_is_unscored(db):
    gap = _station(db, "uuid-gap")
    stale = _station(db, "uuid-stale")
    fresh = _station(db, "uuid-fresh")
    for s in (gap, stale, fresh):
        _snap(db, s, T0 - 60 * MIN, bikes=3)
        _snap(db, s, T0 + 25 * MIN, bikes=0)  # a run-out, so "hit" is the only alternative
        _latest(db, s, bikes=0, polled_at=T0 + 35 * MIN)
    db.execute("UPDATE station_latest SET last_reported = polled_at")

    # Two missing polls in (T0, T0+30]: 4 ok polls, fewer than 5.
    _polls(db, T0 - 60 * MIN, T0 + 35 * MIN, skip={T0 + 10 * MIN, T0 + 20 * MIN})
    w_gap = _warn(db, gap, T0)
    result = score_due(db, T0 + 35 * MIN, station_stale_minutes=60)
    assert _outcome(db, w_gap) == "unscored"
    assert (result.hits, result.false_alarms, result.unscored) == (0, 0, 1)

    # Full coverage, but the station's last report is 61 min older than the
    # window end (station_stale_minutes=60): unscored. The fresh one is a hit.
    _polls(db, T0 + 40 * MIN, T0 + 95 * MIN)
    w_stale = _warn(db, stale, T0 + 60 * MIN)
    w_fresh = _warn(db, fresh, T0 + 60 * MIN)
    window_end = T0 + 90 * MIN
    db.execute("UPDATE station_latest SET last_reported = %s", (window_end,))
    db.execute(
        "UPDATE station_latest SET last_reported = %s WHERE station = %s",
        (window_end - 61 * MIN, stale),
    )
    result = score_due(db, T0 + 95 * MIN, station_stale_minutes=60)
    assert _outcome(db, w_stale) == "unscored"
    assert _outcome(db, w_fresh) == "hit"
    assert (result.hits, result.false_alarms, result.unscored) == (1, 0, 1)


def test_event_warned_vs_missed(db):
    warned = _station(db, "uuid-warned")
    edge = _station(db, "uuid-edge")  # warning exactly 30 min before: warned
    early = _station(db, "uuid-early")  # warning 35 min before: missed
    missed = _station(db, "uuid-missed")
    not_returning = _station(db, "uuid-not-returning")
    gap = _station(db, "uuid-gap")
    occ = T0 + 20 * MIN
    gap_occ = T0 + 120 * MIN
    _polls(db, T0 - 60 * MIN, T0 + 160 * MIN, skip={T0 + 100 * MIN, T0 + 105 * MIN})
    for s in (warned, edge, early, missed, not_returning, gap):
        _snap(db, s, T0 - 60 * MIN, bikes=3, docks=3)
    _snap(db, warned, occ, bikes=0, docks=3)
    _snap(db, edge, occ, bikes=0, docks=3)
    _snap(db, early, occ, bikes=0, docks=3)
    _snap(db, missed, occ, bikes=3, docks=0)
    _snap(db, not_returning, occ, bikes=3, docks=0, is_returning=False)  # ineligible
    _snap(db, gap, gap_occ, bikes=0, docks=3)
    _snap(db, warned, occ + 10 * MIN, bikes=0, docks=2)  # still 0: not a new event
    _warn(db, warned, occ - 10 * MIN)
    _warn(db, edge, occ - 30 * MIN)
    _warn(db, early, occ - 35 * MIN)
    _warn(db, missed, occ - 10 * MIN, kind="bikes")  # wrong kind: does not cover docks
    for s in (warned, edge, early, missed, not_returning, gap):
        _latest(db, s, polled_at=T0 + 160 * MIN)
    db.execute("UPDATE station_latest SET last_reported = polled_at")

    result = score_due(db, T0 + 165 * MIN)

    rows = {
        (station, kind): (occurred_at, was_warned, outcome)
        for station, kind, occurred_at, was_warned, outcome in db.execute(
            "select station, kind, occurred_at, warned, outcome from forecast_events"
        ).fetchall()
    }
    assert rows == {
        (warned, "bikes"): (occ, True, "scored"),
        (edge, "bikes"): (occ, True, "scored"),
        (early, "bikes"): (occ, False, "scored"),
        (missed, "docks"): (occ, False, "scored"),
        (gap, "bikes"): (gap_occ, False, "unscored"),
    }
    assert result.events == 5

    # Idempotent and incremental: nothing new on a rerun.
    assert score_due(db, T0 + 165 * MIN).events == 0
    assert db.execute("select count(*) from forecast_events").fetchone()[0] == 5


BACKTEST_META = {
    "threshold": 0.5,
    "hit_rate": 0.61,
    "miss_rate": 0.34,
    "checked": 1200,
    "unscored": 40,
    "events": 900,
    "events_unscored": 12,
    "test": ["2025-12-01", "2026-02-01"],  # end exclusive: the last day tested is Jan 31
}


def _set_backtest(db, meta=BACKTEST_META):
    db.execute(
        "INSERT INTO forecast_meta (key, value) VALUES ('backtest', %s), ('threshold', %s)",
        (Jsonb(meta), Jsonb(meta["threshold"])),
    )


def test_backtest_label_names_the_test_window():
    assert backtest_label({"test": ["2026-06-01", "2026-09-28"]}) == (
        "Tested on past data (Jun–Sep 2026)"
    )
    assert backtest_label({"test": ["2026-06-01", "2026-07-01"]}) == "Tested on past data (Jun 2026)"
    assert backtest_label({"test": ["2025-12-01", "2026-02-01"]}) == (
        "Tested on past data (Dec 2025–Jan 2026)"
    )
    # No (or an unreadable) window: no dates, rather than wrong ones.
    assert backtest_label({}) == "Tested on past data"
    assert backtest_label({"test": ["nonsense"]}) == "Tested on past data"


def test_track_record_backtest_until_7_days(db):
    station = _station(db, "uuid-a")
    now = T0 + timedelta(days=10)

    assert track_record(db, now) == {
        "source": "none",
        "label": "No track record yet",
        "hit_rate": None,
        "miss_rate": None,
        "checked": None,
        "unscored": None,
        "events_unscored": None,
        "daily": [],
        "threshold": None,
    }

    _set_backtest(db)
    _warn(db, station, now - timedelta(days=6, hours=23), outcome="hit")
    _warn(db, station, now - timedelta(days=8), outcome="unscored")  # unscored doesn't start the clock

    record = track_record(db, now)
    assert record == {
        "source": "backtest",
        "label": "Tested on past data (Dec 2025–Jan 2026)",
        "hit_rate": 0.61,
        "miss_rate": 0.34,
        "checked": 1200,
        "unscored": 40,
        "events_unscored": 12,
        "daily": [],
        "threshold": 0.5,
    }

    _warn(db, station, now - timedelta(days=7), outcome="false_alarm")
    assert track_record(db, now)["source"] == "live"


def test_track_record_live_rates(db):
    a = _station(db, "uuid-a")
    b = _station(db, "uuid-b")
    now = datetime(2026, 7, 20, 16, 0, tzinfo=UTC)  # 12:00 EDT, Jul 20
    _set_backtest(db)
    _warn(db, a, now - timedelta(days=9), outcome="hit")  # starts the clock; outside the 7 days
    # Jul 18 (local): 1 hit, 1 false alarm. Jul 19: 1 hit, 1 unscored. Plus one pending.
    _warn(db, a, datetime(2026, 7, 18, 14, 0, tzinfo=UTC), outcome="hit")
    _warn(db, b, datetime(2026, 7, 18, 15, 0, tzinfo=UTC), outcome="false_alarm")
    _warn(db, a, datetime(2026, 7, 19, 14, 0, tzinfo=UTC), outcome="hit")
    _warn(db, b, datetime(2026, 7, 19, 15, 0, tzinfo=UTC), outcome="unscored")
    _warn(db, b, now - 10 * MIN)  # not scored yet: not counted anywhere
    # Events: 2 scored (1 warned, 1 missed), 1 unscored; 1 old missed one outside the window.
    _event(db, a, datetime(2026, 7, 18, 14, 20, tzinfo=UTC), warned=True)
    _event(db, b, datetime(2026, 7, 19, 15, 20, tzinfo=UTC), kind="docks", warned=False)
    _event(db, b, datetime(2026, 7, 19, 18, 0, tzinfo=UTC), warned=False, outcome="unscored")
    _event(db, a, now - timedelta(days=8), warned=False)

    record = track_record(db, now)

    assert record == {
        "source": "live",
        "label": "Last 7 days",
        "hit_rate": 0.6667,  # 2 hits / 3 scored warnings
        "miss_rate": 0.5,  # 1 missed / 2 scored events
        "checked": 3,
        "unscored": 1,
        "events_unscored": 1,
        "daily": [
            {"date": "2026-07-18", "hit_rate": 0.5, "checked": 2},
            {"date": "2026-07-19", "hit_rate": 1.0, "checked": 1},
        ],
        "threshold": 0.5,
    }


def _stored(db):
    row = db.execute("select value from forecast_meta where key = 'track_record'").fetchone()
    return None if row is None else row[0]


def test_refresh_track_record_stores_it_with_computed_at(db):
    station = _station(db, "uuid-a")
    now = T0 + timedelta(days=10)
    _set_backtest(db)

    record = refresh_track_record(db, now)

    assert record == {**track_record(db, now), "computed_at": now.isoformat()}
    assert _stored(db) == record
    assert stored_track_record(db, now + timedelta(days=30)) == record  # read back, not recomputed

    # A second refresh replaces it.
    _warn(db, station, now - timedelta(days=8), outcome="hit")
    later = now + 5 * MIN
    assert refresh_track_record(db, later)["source"] == "live"
    assert _stored(db)["computed_at"] == later.isoformat()


def test_stored_track_record_falls_back_to_computing(db):
    now = T0 + timedelta(days=10)
    _set_backtest(db)

    record = stored_track_record(db, now)

    assert record == {**track_record(db, now), "computed_at": now.isoformat()}
    assert _stored(db) is None  # a read never writes


def test_load_profile_refreshes_the_stored_track_record(db, tmp_path):
    db.execute("insert into stations (station_id) values ('uuid-a')")
    db.execute(
        "INSERT INTO forecast_meta (key, value) VALUES ('track_record', %s)",
        (Jsonb({"source": "none", "label": "No track record yet"}),),
    )
    db.commit()
    profile = tmp_path / "profile.csv"
    meta = tmp_path / "meta.json"
    write_csv(profile, [_row("uuid-a")])
    write_meta(meta, threshold=0.3, hit_rate=0.47, miss_rate=0.26, test=["2026-06-01", "2026-09-28"])

    load_profile(db, profile, meta)

    stored = _stored(db)
    assert stored["source"] == "backtest"
    assert (stored["hit_rate"], stored["miss_rate"], stored["threshold"]) == (0.47, 0.26, 0.3)


def test_purge_forecast(db):
    station = _station(db, "uuid-a")
    now = T0 + timedelta(days=100)
    cutoff = now - timedelta(days=30)
    _warn(db, station, cutoff - MIN, outcome="hit")
    _warn(db, station, cutoff, outcome="hit")
    _event(db, station, cutoff - MIN)
    _event(db, station, cutoff + MIN)

    assert purge_forecast(db, cutoff) == 2
    assert db.execute("select made_at from forecast_warnings").fetchall() == [(cutoff,)]
    assert db.execute("select occurred_at from forecast_events").fetchall() == [(cutoff + MIN,)]

    # run_maintenance purges anything older than 30 days.
    _warn(db, station, now - timedelta(days=31), outcome="hit")
    _event(db, station, now - timedelta(days=31))
    run_maintenance(db, Settings.from_env({"DATABASE_URL": "unused"}), now)
    assert db.execute("select count(*) from forecast_warnings where made_at < %s", (cutoff,)).fetchone()[0] == 0
    assert db.execute("select count(*) from forecast_events where occurred_at < %s", (cutoff,)).fetchone()[0] == 0


def test_staleness_check_scores_and_survives_error(db, monkeypatch, caplog):
    monkeypatch.setenv("DATABASE_URL", os.environ["TEST_DATABASE_URL"])
    monkeypatch.delenv("HEARTBEAT_URL", raising=False)
    now = T0 + 35 * MIN
    monkeypatch.setattr(cli, "utcnow", lambda: now)
    station = _station(db, "uuid-a")
    _polls(db, T0 - 30 * MIN, now)
    db.execute("UPDATE polls SET feed_last_updated = polled_at")
    _snap(db, station, T0 - 30 * MIN, bikes=3)
    _snap(db, station, T0 + 10 * MIN, bikes=0)
    _latest(db, station, bikes=0, polled_at=now)
    db.execute("UPDATE station_latest SET last_reported = polled_at")
    w = _warn(db, station, T0)
    db.commit()

    assert cli.main(["check-staleness"]) == 0
    assert _outcome(db, w) == "hit"  # committed by the CLI, visible here
    # The scoring run also stores the track record, computed once for the API.
    assert _stored(db) == {**track_record(db, now), "computed_at": now.isoformat()}

    def boom(*args, **kwargs):
        raise RuntimeError("scoring exploded")

    monkeypatch.setattr(cli, "score_due", boom)
    with caplog.at_level(logging.WARNING, logger="opsconsole.__main__"):
        assert cli.main(["check-staleness"]) == 0
    assert any("scoring" in r.message and "RuntimeError" in r.message for r in caplog.records)

    # A stale collection still exits 1, and scoring still runs (and can still fail safely).
    monkeypatch.setattr(cli, "utcnow", lambda: now + timedelta(hours=2))
    assert cli.main(["check-staleness"]) == 1


def test_staleness_check_keeps_scores_when_the_track_record_fails(db, monkeypatch, caplog):
    monkeypatch.setenv("DATABASE_URL", os.environ["TEST_DATABASE_URL"])
    monkeypatch.delenv("HEARTBEAT_URL", raising=False)
    now = T0 + 35 * MIN
    monkeypatch.setattr(cli, "utcnow", lambda: now)
    station = _station(db, "uuid-a")
    _polls(db, T0 - 30 * MIN, now)
    db.execute("UPDATE polls SET feed_last_updated = polled_at")
    _snap(db, station, T0 - 30 * MIN, bikes=3)
    _snap(db, station, T0 + 10 * MIN, bikes=0)
    _latest(db, station, bikes=0, polled_at=now)
    db.execute("UPDATE station_latest SET last_reported = polled_at")
    w = _warn(db, station, T0)
    db.commit()

    def boom(*args, **kwargs):
        raise RuntimeError("track record exploded")

    monkeypatch.setattr(cli, "refresh_track_record", boom)
    with caplog.at_level(logging.WARNING, logger="opsconsole.__main__"):
        assert cli.main(["check-staleness"]) == 0
    assert _outcome(db, w) == "hit"  # the scores were committed first
    assert _stored(db) is None
    assert any("track record" in r.message and "RuntimeError" in r.message for r in caplog.records)
