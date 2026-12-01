from datetime import UTC, datetime

import pytest

from opsconsole.forecast.model import (
    eta_minutes,
    reason_text,
    run_out_probability,
    slot_of,
)


def utc(s: str) -> datetime:
    return datetime.fromisoformat(s).replace(tzinfo=UTC)


def test_slot_uses_new_york_local_time():
    # Wed, 17:40 EDT
    assert slot_of(utc("2026-07-15T21:40:00")) == (0, 70)
    # Sat, 10:05 EST
    assert slot_of(utc("2026-01-10T15:05:00")) == (1, 40)
    # Sun (DST spring-forward day), 03:00 EDT after the switch
    assert slot_of(utc("2026-03-08T07:00:00")) == (1, 12)
    # Sun (DST fall-back day), 01:30 EDT, the first (pre-fallback) one
    assert slot_of(utc("2026-11-01T05:30:00")) == (1, 6)


def test_probability_indexes_by_current_count():
    drop_ge = [0.9 - 0.06 * i for i in range(15)]
    assert run_out_probability(1, drop_ge) == drop_ge[0]
    assert run_out_probability(3, drop_ge) == drop_ge[2]
    assert run_out_probability(40, drop_ge) == drop_ge[14]
    assert run_out_probability(0, drop_ge) == 1.0


def test_eta():
    assert eta_minutes(3, -6.0) == 15
    assert eta_minutes(1, -12.0) == 5
    assert eta_minutes(8, -2.0) == 30
    assert eta_minutes(3, 1.0) == 30


def test_reason_text():
    assert reason_text("bikes", 1, 0.58, 0, 52) == (
        "1 bike left. On weekdays around 1:00 pm, this station loses 1 or more bikes "
        "within 30 min 58% of the time."
    )
    assert reason_text("docks", 2, 0.41, 1, 36) == (
        "2 open docks left. On weekends around 9:00 am, this station fills 2 or more docks "
        "within 30 min 41% of the time."
    )
    assert reason_text("bikes", 3, 0.3, 0, 0) == (
        "3 bikes left. On weekdays around 12:00 am, this station loses 3 or more bikes "
        "within 30 min 30% of the time."
    )
    # Half up, like the UI's Math.round: 12.5 -> 13 (Python's round() would give 12).
    assert reason_text("bikes", 2, 0.125, 0, 0).endswith(" 13% of the time.")
    assert reason_text("docks", 1, 0.999, 0, 95).startswith("1 open dock left. ")
    assert reason_text("docks", 1, 0.999, 0, 95).endswith(
        "11:45 pm, this station fills 1 or more docks within 30 min 100% of the time."
    )


def test_reason_text_rejects_bad_input():
    with pytest.raises(ValueError, match="kind"):
        reason_text("scooters", 1, 0.5, 0, 10)
    with pytest.raises(ValueError, match="slot"):
        reason_text("bikes", 1, 0.5, 0, 96)
    with pytest.raises(ValueError, match="slot"):
        reason_text("bikes", 1, 0.5, 0, -1)
    with pytest.raises(ValueError, match="day_type"):
        reason_text("bikes", 1, 0.5, 2, 10)
