import json
import os
import threading
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock

import httpx
import psycopg
import pytest

from opsconsole import poller
from opsconsole.config import Settings
from opsconsole.db import ensure_stations
from opsconsole.poller import POLL_CHANNEL, PollerState, run_forever, run_once

pytestmark = pytest.mark.db

SETTINGS = Settings.from_env({"DATABASE_URL": "unused"})
T0 = datetime(2026, 11, 23, 12, 0, tzinfo=UTC)


def feeds(status, info) -> httpx.Client:
    """An httpx.Client whose MockTransport serves status/info by URL.

    A payload of None serves HTTP 500 for that URL instead.
    """

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == SETTINGS.status_url:
            return httpx.Response(500) if status is None else httpx.Response(200, json=status)
        if url == SETTINGS.info_url:
            return httpx.Response(500) if info is None else httpx.Response(200, json=info)
        raise AssertionError(f"unexpected URL requested: {url}")

    return httpx.Client(transport=httpx.MockTransport(handler))


def feeds_counting(status, info):
    """Like feeds(), but also returns a hits() callable counting info requests."""
    count = {"info": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == SETTINGS.status_url:
            return httpx.Response(200, json=status)
        if url == SETTINGS.info_url:
            count["info"] += 1
            return httpx.Response(200, json=info)
        raise AssertionError(f"unexpected URL requested: {url}")

    client = httpx.Client(transport=httpx.MockTransport(handler))
    return client, lambda: count["info"]


def test_success_records_ok_poll(db, status_payload, info_payload):
    rec = run_once(db, feeds(status_payload, info_payload), SETTINGS, PollerState(), now=lambda: T0)
    assert rec.ok and rec.stations_seen == 3 and rec.rows_inserted == 3
    assert db.execute("select count(*) from polls where ok").fetchone()[0] == 1


def test_unknown_station_triggers_info_refresh(db, status_payload, info_payload):
    state = PollerState(last_info_refresh=T0)  # not due by time
    client, info_hits = feeds_counting(status_payload, info_payload)
    run_once(db, client, SETTINGS, state, now=lambda: T0)  # s1..s3 are new
    assert info_hits() == 1


def test_info_failure_does_not_drop_poll(db, status_payload):
    rec = run_once(
        db, feeds(status_payload, info=None), SETTINGS, PollerState(), now=lambda: T0,
        sleep=lambda s: None,
    )
    assert rec.ok and db.execute("select count(*) from stations where name is null").fetchone()[0] == 3


def test_bad_payload_records_failed_poll(db):
    rec = run_once(db, feeds({"nope": 1}, {}), SETTINGS, PollerState(), now=lambda: T0)
    assert not rec.ok and "FeedShapeError" in rec.error
    assert db.execute("select ok from polls").fetchone() == (False,)


def test_region_filter(db, status_payload, info_payload):
    s = replace(SETTINGS, region_id="70")
    run_once(db, feeds(status_payload, info_payload), s, PollerState(), now=lambda: T0)
    assert db.execute("select count(*) from station_latest").fetchone()[0] == 1  # only s3


def test_info_refresh_due_after_interval(db, status_payload, info_payload):
    state = PollerState(last_info_refresh=T0 - timedelta(hours=25))
    client, info_hits = feeds_counting(status_payload, info_payload)
    ensure_stations(db, [("s1", None), ("s2", None), ("s3", None)])
    db.commit()
    run_once(db, client, SETTINGS, state, now=lambda: T0)
    assert info_hits() == 1 and state.last_info_refresh == T0


def test_run_forever_survives_cycle_errors():
    stop, calls = threading.Event(), []

    def cycle(*a, **k):
        calls.append(1)
        if len(calls) == 1:
            raise psycopg.OperationalError("db down")
        stop.set()

    run_forever(
        replace(SETTINGS, poll_interval_seconds=60), stop=stop, cycle=cycle,
        connect=lambda url: MagicMock(), _interval_override=0.01,
    )
    assert len(calls) == 2


def test_run_forever_waits_after_cycle_errors():
    """A cycle that always raises must not spin in a tight retry loop."""
    stop, calls = threading.Event(), []

    def cycle(*a, **k):
        calls.append(1)
        raise psycopg.OperationalError("db down")

    timer = threading.Timer(0.5, stop.set)
    timer.start()
    try:
        run_forever(
            SETTINGS, stop=stop, cycle=cycle, connect=lambda url: MagicMock(),
            _interval_override=0.2,
        )
    finally:
        timer.cancel()
    assert len(calls) <= 4


def test_info_refresh_db_error_does_not_abort_poll(
    db, status_payload, info_payload, monkeypatch
):
    def boom(conn, infos):
        conn.execute("select 1/0")  # a real failing statement, to actually abort conn

    monkeypatch.setattr(poller.db, "upsert_station_info", boom)

    rec = run_once(db, feeds(status_payload, info_payload), SETTINGS, PollerState(), now=lambda: T0)

    assert rec.ok
    assert db.execute("select count(*) from station_latest").fetchone()[0] == 3


def test_successful_poll_does_not_ping_heartbeat(db, status_payload, info_payload):
    # The heartbeat moved to check-staleness (so it also covers a frozen feed);
    # the poller must never request HEARTBEAT_URL itself.
    settings = replace(SETTINGS, heartbeat_url="https://hc.example.invalid/ping/abc")
    requested = []

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        requested.append(url)
        if url == SETTINGS.status_url:
            return httpx.Response(200, json=status_payload)
        if url == SETTINGS.info_url:
            return httpx.Response(200, json=info_payload)
        return httpx.Response(200)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    rec = run_once(db, client, settings, PollerState(), now=lambda: T0)
    assert rec.ok
    assert settings.heartbeat_url not in requested


@pytest.fixture
def listener():
    """An autocommit connection LISTENing on poll_done, closed after the test."""
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        pytest.skip("TEST_DATABASE_URL is not set")
    conn = psycopg.connect(url, autocommit=True)
    conn.execute(f"LISTEN {POLL_CHANNEL}")
    try:
        yield conn
    finally:
        conn.close()


def test_poll_sends_notify_on_commit(db, status_payload, info_payload, listener):
    rec = run_once(db, feeds(status_payload, info_payload), SETTINGS, PollerState(), now=lambda: T0)
    assert rec.ok

    notifies = list(listener.notifies(timeout=2, stop_after=1))
    assert len(notifies) == 1
    payload = json.loads(notifies[0].payload)
    assert payload["polled_at"] == T0.isoformat()


def test_failed_poll_sends_no_notify(db, listener):
    rec = run_once(db, feeds({"nope": 1}, {}), SETTINGS, PollerState(), now=lambda: T0)
    assert not rec.ok

    assert list(listener.notifies(timeout=0.5, stop_after=1)) == []


def test_rule_error_does_not_fail_poll(db, status_payload, info_payload, monkeypatch):
    def boom(conn, **kwargs):
        conn.execute("select 1/0")

    monkeypatch.setattr(poller.alerts, "evaluate_alerts", boom)

    rec = run_once(db, feeds(status_payload, info_payload), SETTINGS, PollerState(), now=lambda: T0)

    assert rec.ok
    assert db.execute("select count(*) from station_latest").fetchone()[0] == 3


def test_poll_survives_forecast_error(db, status_payload, info_payload, monkeypatch):
    def boom(conn, polled_at):
        conn.execute("select 1/0")

    monkeypatch.setattr(poller.forecast_store, "predict_and_record", boom)

    rec = run_once(db, feeds(status_payload, info_payload), SETTINGS, PollerState(), now=lambda: T0)

    assert rec.ok
    assert db.execute("select count(*) from station_latest").fetchone()[0] == 3


def test_failed_prediction_never_records_predicted_at(db, status_payload, info_payload, monkeypatch):
    db.execute("INSERT INTO forecast_meta (key, value) VALUES ('threshold', '0.5')")
    db.commit()
    real = poller.forecast_store.predict_and_record

    def fails_after_writing(conn, polled_at):
        real(conn, polled_at)  # writes predicted_at...
        raise RuntimeError("boom")  # ...then fails: the savepoint must undo it

    monkeypatch.setattr(poller.forecast_store, "predict_and_record", fails_after_writing)
    rec = run_once(db, feeds(status_payload, info_payload), SETTINGS, PollerState(), now=lambda: T0)

    assert rec.ok
    assert db.execute(
        "select count(*) from forecast_meta where key = 'predicted_at'"
    ).fetchone()[0] == 0

    # A successful prediction on the next poll records it.
    monkeypatch.setattr(poller.forecast_store, "predict_and_record", real)
    later = T0 + timedelta(minutes=5)
    run_once(db, feeds(status_payload, info_payload), SETTINGS, PollerState(), now=lambda: later)
    assert db.execute(
        "select value from forecast_meta where key = 'predicted_at'"
    ).fetchone()[0] == later.isoformat()
