from datetime import UTC, datetime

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
    assert reason_text("bikes", 3, -6.2, 0, 70) == (
        "3 bikes now, usually loses ~6 in the next 30 min on weekdays around 5:30 pm"
    )
    assert reason_text("docks", 2, -5.0, 1, 36) == (
        "2 open docks now, usually fills ~5 in the next 30 min on weekends around 9:00 am"
    )
