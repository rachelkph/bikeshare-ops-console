from datetime import UTC, datetime, timedelta

import pytest
from conftest import st

from opsconsole.db import (
    PollRecord,
    ensure_stations,
    record_poll,
    region_station_ids,
    upsert_station_info,
    write_poll,
)
from opsconsole.feed import StationInfo

pytestmark = pytest.mark.db

T0 = datetime(2026, 11, 23, 12, 0, tzinfo=UTC)
T1 = T0 + timedelta(minutes=5)


def test_ensure_stations_reports_new_once(db):
    ids, new = ensure_stations(db, [("a", None), ("b", "42")])
    assert set(ids) == {"a", "b"} and new == {"a", "b"}
    assert ensure_stations(db, [("a", None)])[1] == set()


def test_first_poll_inserts_every_station(db):
    ids, _ = ensure_stations(db, [("a", None), ("b", None)])
    assert write_poll(db, T0, [st("a"), st("b")], ids) == 2


def test_unchanged_values_insert_nothing_but_update_latest(db):
    ids, _ = ensure_stations(db, [("a", None)])
    write_poll(db, T0, [st("a")], ids)
    assert write_poll(db, T1, [st("a", last=T1)], ids) == 0
    assert db.execute("select polled_at from station_latest").fetchone()[0] == T1


def test_changed_count_inserts_one_row(db):
    ids, _ = ensure_stations(db, [("a", None), ("b", None)])
    write_poll(db, T0, [st("a"), st("b")], ids)
    assert write_poll(db, T1, [st("a", bikes=0), st("b")], ids) == 1


def test_info_fills_placeholder(db):
    ensure_stations(db, [("a", None)])
    upsert_station_info(db, [StationInfo("a", None, "Main St", None, 40.7, -74.0, 20, "71")])
    assert db.execute("select name, region_id from stations where station_id='a'").fetchone() == (
        "Main St",
        "71",
    )


def test_record_poll_roundtrip(db):
    record_poll(db, PollRecord(polled_at=T0, ok=False, error="boom"))
    assert db.execute("select ok, error from polls").fetchone() == (False, "boom")


def test_write_poll_raises_keyerror_for_unknown_station(db):
    ids, _ = ensure_stations(db, [("a", None)])
    with pytest.raises(KeyError, match="b"):
        write_poll(db, T0, [st("a"), st("b")], ids)


def test_region_station_ids_filters_by_region(db):
    ensure_stations(db, [("a", None), ("b", None)])
    upsert_station_info(
        db,
        [
            StationInfo("a", None, "Main St", None, 40.7, -74.0, 20, "71"),
            StationInfo("b", None, "Elm St", None, 40.8, -74.1, 10, "72"),
        ],
    )
    assert region_station_ids(db, "71") == {"a"}


def test_repeated_ensure_stations_does_not_burn_identity_values(db):
    stations = [("a", None), ("b", "42"), ("c", None)]
    ensure_stations(db, stations)
    max_before = db.execute("select max(id) from stations").fetchone()[0]
    for _ in range(5):
        ensure_stations(db, stations)
    # A genuinely new station gets the very next identity value: nothing was
    # consumed by the repeated calls above.
    ids, new = ensure_stations(db, [*stations, ("d", None)])
    assert new == {"d"}
    assert db.execute("select max(id) from stations").fetchone()[0] == max_before + 1
    assert ids["d"] == max_before + 1
