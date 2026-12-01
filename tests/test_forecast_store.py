import csv
import json
from datetime import UTC, datetime

import psycopg
import pytest
from psycopg.types.json import Jsonb

from opsconsole.forecast.model import slot_of
from opsconsole.forecast.store import ProfileLoadError, load_profile, predict_and_record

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
