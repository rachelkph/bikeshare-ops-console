from datetime import UTC, datetime

import pytest

from opsconsole.feed import FeedShapeError, parse_info, parse_status


def test_parse_status_converts_types(status_payload):
    fs = parse_status(status_payload)
    s1 = next(s for s in fs.stations if s.station_id == "s1")
    assert s1.is_installed is True and isinstance(s1.bikes, int)
    assert s1.last_reported == datetime.fromtimestamp(1795466700, UTC)
    assert fs.ttl == 60 and fs.version == "1.1"


def test_epoch_last_reported_becomes_none(status_payload):
    assert next(s for s in parse_status(status_payload).stations if s.station_id == "s2").last_reported is None


def test_missing_required_field_skips_station(status_payload):
    fs = parse_status(status_payload)
    assert fs.skipped == 1 and "s4" not in {s.station_id for s in fs.stations}


def test_duplicate_station_ids_keep_last(status_payload):
    dup = dict(status_payload["data"]["stations"][0], num_bikes_available=9)
    status_payload["data"]["stations"].append(dup)
    fs = parse_status(status_payload)
    assert fs.duplicates == 1
    assert [s.bikes for s in fs.stations if s.station_id == "s1"] == [9]


def test_bad_shape_raises():
    with pytest.raises(FeedShapeError):
        parse_status({"last_updated": 1, "data": {}})


def test_parse_info(info_payload):
    fi = parse_info(info_payload)
    assert {s.station_id: s.region_id for s in fi.stations} == {"s1": "71", "s2": "71", "s3": "70"}


def test_non_dict_station_entries_are_skipped_not_fatal(status_payload):
    good = status_payload["data"]["stations"][0]
    status_payload["data"]["stations"] = [good, None, "not-a-station"]
    fs = parse_status(status_payload)
    assert {s.station_id for s in fs.stations} == {"s1"}
    assert fs.skipped == 2


def test_non_numeric_required_field_skips_station(status_payload):
    stations = status_payload["data"]["stations"]
    stations[3]["num_docks_available"] = 5  # make s4 otherwise valid
    stations[0]["num_bikes_available"] = "abc"
    fs = parse_status(status_payload)
    ids = {s.station_id for s in fs.stations}
    assert "s1" not in ids
    assert {"s2", "s3", "s4"} <= ids
    assert fs.skipped == 1


def test_non_numeric_last_reported_becomes_none(status_payload):
    status_payload["data"]["stations"][0]["last_reported"] = "not-a-number"
    fs = parse_status(status_payload)
    s1 = next(s for s in fs.stations if s.station_id == "s1")
    assert s1.last_reported is None
    assert s1.bikes == 5 and fs.skipped == 1


def test_non_dict_info_station_entry_is_skipped(info_payload):
    info_payload["data"]["stations"].append(42)
    fi = parse_info(info_payload)
    assert fi.skipped == 1
    assert {s.station_id for s in fi.stations} == {"s1", "s2", "s3"}
