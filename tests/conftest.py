import json
import os
from datetime import datetime
from pathlib import Path

import pytest

from opsconsole import db as db_module
from opsconsole.feed import StationStatus
from opsconsole.migrate import apply_migrations

FIXTURES_DIR = Path(__file__).parent / "fixtures"


def st(
    sid: str,
    bikes: int = 5,
    docks: int = 5,
    last: datetime | None = None,
    installed: bool = True,
    renting: bool = True,
    returning: bool = True,
) -> StationStatus:
    """Build a StationStatus for tests, with everything but the given fields None."""
    return StationStatus(
        station_id=sid,
        legacy_id=None,
        bikes=bikes,
        ebikes=None,
        docks=docks,
        bikes_disabled=None,
        docks_disabled=None,
        is_installed=installed,
        is_renting=renting,
        is_returning=returning,
        last_reported=last,
    )


@pytest.fixture
def status_payload():
    """A fresh deep copy of the station_status_small.json fixture, per test."""
    with open(FIXTURES_DIR / "station_status_small.json") as f:
        return json.load(f)


@pytest.fixture
def info_payload():
    """A fresh deep copy of the station_information_small.json fixture, per test."""
    with open(FIXTURES_DIR / "station_information_small.json") as f:
        return json.load(f)


@pytest.fixture
def db():
    """A connection to TEST_DATABASE_URL with a fresh schema and migrations applied.

    Skips the test if TEST_DATABASE_URL is unset (CI always sets it).
    """
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        pytest.skip("TEST_DATABASE_URL is not set")

    conn = db_module.connect(url)
    try:
        conn.execute("DROP SCHEMA public CASCADE; CREATE SCHEMA public;")
        conn.commit()
        apply_migrations(conn)
        yield conn
    finally:
        conn.close()
