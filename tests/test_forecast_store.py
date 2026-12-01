import csv
import json

import psycopg
import pytest

from opsconsole.forecast.store import ProfileLoadError, load_profile

pytestmark = pytest.mark.db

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
