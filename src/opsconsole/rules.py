"""Pure rule functions for station alert evaluation.

No DB access and no I/O: every function here takes plain values and
returns plain values, so they can be tested without a database. See
docs/superpowers/plans/2026-11-28-phase-1a-operator-console.md
("Decisions this plan fixes") for the rule definitions.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from opsconsole.config import Settings

# A station's map state is its highest-severity open alert, else "ok".
SEVERITY: dict[str, int] = {
    "feed_stale": 4,
    "empty": 3,
    "full": 3,
    "draining": 2,
    "stale": 1,
}


@dataclass(frozen=True)
class StationView:
    station: int
    bikes: int
    docks: int
    is_installed: bool | None
    is_renting: bool | None
    is_returning: bool | None
    last_reported: datetime | None
    bikes_then: int | None


def raw_conditions(v: StationView) -> set[str]:
    """Subset of {"empty", "full"} true right now (ignores hold time)."""
    if v.is_installed is False:
        return set()
    conditions: set[str] = set()
    if v.bikes == 0 and v.is_renting:
        conditions.add("empty")
    if v.docks == 0 and v.is_returning:
        conditions.add("full")
    return conditions


def instant_alerts(v: StationView, now: datetime, s: Settings) -> set[str]:
    """Subset of {"draining", "stale"}; these open immediately, no hold."""
    if v.is_installed is False:
        return set()
    alerts: set[str] = set()
    if (
        v.is_renting
        and v.bikes_then is not None
        and v.bikes_then - v.bikes >= s.drain_drop_bikes
    ):
        alerts.add("draining")
    if v.last_reported is None or now - v.last_reported > timedelta(
        minutes=s.station_stale_minutes
    ):
        alerts.add("stale")
    return alerts


def feed_is_stale(feed_last_updated: datetime | None, now: datetime, s: Settings) -> bool:
    """Whether the poll's feed_last_updated is older than stale_after_minutes."""
    if feed_last_updated is None:
        return True
    return now - feed_last_updated > timedelta(minutes=s.stale_after_minutes)
