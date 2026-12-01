"""Pure forecast functions: NY time slots, run-out probability, ETA, and reason text.

No DB, no I/O. The DuckDB build pipeline (Task 3) computes per-(station,
day_type, slot) ``net_median`` and ``drop_ge`` profiles from poll history;
the server (Task 2) reads those profiles and calls these functions to turn
them into ``Risk`` objects for a station; the API rebuilds each warning's
reason text (``reason_text``) when it serves it. Keeping this module pure means
both callers can import it without pulling in psycopg or duckdb.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Literal
from zoneinfo import ZoneInfo

# Forecast horizon for run-out probability and ETA.
HORIZON_MINUTES = 30
# drop_ge has one entry per starting count 1..MAX_K; counts above MAX_K reuse
# the MAX_K entry (profiles get sparse past this many bikes/docks).
MAX_K = 15
# Below this many historical samples for a (station, day_type, slot), the
# build pipeline should fall back to a coarser profile rather than use it.
MIN_SAMPLES = 20
NY = ZoneInfo("America/New_York")

# Width of a slot, in minutes, within a day's local time.
_SLOT_MINUTES = 15


def slot_of(t: datetime) -> tuple[int, int]:
    """(day_type, slot) for ``t`` in NY local time.

    ``day_type`` is 0 for weekdays, 1 for weekends (Saturday/Sunday).
    ``slot`` is the 15-minute bucket since local midnight (0..95). ``t``
    must be timezone-aware; converting it to NY local time resolves any
    DST transition correctly since the source instant is unambiguous.
    """
    local = t.astimezone(NY)
    day_type = 1 if local.weekday() >= 5 else 0
    slot = (local.hour * 60 + local.minute) // _SLOT_MINUTES
    return day_type, slot


def run_out_probability(current: int, drop_ge: Sequence[float]) -> float:
    """P(station runs out - empties or fills - within the next HORIZON_MINUTES).

    ``drop_ge[k - 1]`` is the historical probability of a drop of at least
    ``k`` units (bikes or docks) within the horizon. A station that is
    already at zero runs out for certain.
    """
    if current <= 0:
        return 1.0
    return drop_ge[min(current, MAX_K) - 1]


def eta_minutes(current: int, net_median: float) -> int:
    """Minutes until ``current`` hits zero at the median rate, clamped to 5-30.

    ``net_median`` is the median change (in bikes or docks) over
    HORIZON_MINUTES; only a net loss (negative) implies a finite ETA. The
    raw estimate is rounded to the nearest 5 minutes, ties rounding up.
    """
    if net_median < 0:
        raw = HORIZON_MINUTES * current / -net_median
        rounded = 5 * int(raw / 5 + 0.5)
        return max(5, min(HORIZON_MINUTES, rounded))
    return HORIZON_MINUTES


_DAY_TYPE_TEXT = {0: "weekdays", 1: "weekends"}
_VERB = {"bikes": "loses", "docks": "fills"}
# (singular, plural) for the current count; the "N or more" part is always plural.
_NOUN = {"bikes": ("bike", "bikes"), "docks": ("open dock", "open docks")}
_MORE_NOUN = {"bikes": "bikes", "docks": "docks"}
_SLOTS_PER_DAY = 24 * 60 // _SLOT_MINUTES


def _slot_clock(slot: int) -> str:
    """The slot's start time, formatted ``h:mm am/pm`` (no leading zero on the hour)."""
    hour24, minute = divmod(slot * _SLOT_MINUTES, 60)
    period = "am" if hour24 < 12 else "pm"
    hour12 = hour24 % 12 or 12
    return f"{hour12}:{minute:02d} {period}"


def reason_text(kind: str, current: int, probability: float, day_type: int, slot: int) -> str:
    """Operator-facing reason, built from the same probability the warning uses.

    E.g. ``"1 bike left. On weekdays around 1:00 pm, this station loses 1 or
    more bikes within 30 min 58% of the time."`` ``kind`` is "bikes" or
    "docks"; the percent is ``probability * 100`` rounded half up, exactly like
    the Planner's ``formatPercent`` (JS ``Math.round``), so the reason and
    the row's "N% chance" always agree. Raises
    ``ValueError`` for an unknown ``kind`` or ``day_type``, or a ``slot``
    outside 0..95.
    """
    if kind not in _VERB:
        raise ValueError(f"kind must be 'bikes' or 'docks', got {kind!r}")
    if day_type not in _DAY_TYPE_TEXT:
        raise ValueError(f"day_type must be 0 (weekday) or 1 (weekend), got {day_type!r}")
    if not 0 <= slot < _SLOTS_PER_DAY:
        raise ValueError(f"slot must be 0..{_SLOTS_PER_DAY - 1}, got {slot!r}")
    singular, plural = _NOUN[kind]
    noun = singular if current == 1 else plural
    return (
        f"{current} {noun} left. On {_DAY_TYPE_TEXT[day_type]} around {_slot_clock(slot)}, "
        f"this station {_VERB[kind]} {current} or more {_MORE_NOUN[kind]} within "
        f"{HORIZON_MINUTES} min {math.floor(probability * 100 + 0.5)}% of the time."
    )


@dataclass(frozen=True)
class Risk:
    station: int
    kind: Literal["bikes", "docks"]
    probability: float
    eta_minutes: int
    current: int
