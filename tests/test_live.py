import asyncio
import json
import os
import time
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import anyio
import httpx
import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg_pool import ConnectionPool

from opsconsole.alerts import evaluate_alerts
from opsconsole.api.app import create_app
from opsconsole.api.live import Hub, listen_loop
from opsconsole.auth import issue_token
from opsconsole.config import Settings
from opsconsole.maintenance import collection_report
from opsconsole.poller import PollerState, run_once

T0 = datetime(2026, 11, 28, 12, 0, tzinfo=UTC)
WAIT = 3.0  # upper bound on any single wait in this module
ADMIN_SECRET = "s" * 32  # test fixture, not a real secret


@pytest.fixture
def settings():
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        pytest.skip("TEST_DATABASE_URL is not set")
    # admin_token_secret set so test_ack_is_broadcast can mint a bearer
    # token; the ack endpoint now requires one.
    return replace(
        Settings.from_env({"DATABASE_URL": url}), admin_token_secret=ADMIN_SECRET
    )


@pytest.fixture
def pool(db, settings):
    p = ConnectionPool(settings.database_url, open=True, kwargs={"options": "-c TimeZone=UTC"})
    yield p
    p.close()


@pytest.fixture
def live_client(settings, pool):
    """A TestClient with the lifespan running and the listener LISTENing."""
    app = create_app(settings, pool=pool, start_listener=True)
    with TestClient(app) as client:
        assert app.state.listening.wait(WAIT), "listener never started LISTENing"
        yield client


def feeds(settings, status, info) -> httpx.Client:
    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == settings.status_url:
            return httpx.Response(200, json=status)
        if url == settings.info_url:
            return httpx.Response(200, json=info)
        raise AssertionError(f"unexpected URL requested: {url}")

    return httpx.Client(transport=httpx.MockTransport(handler))


def recv_json(ws, timeout: float = WAIT) -> dict:
    """Receive one JSON message from a TestClient WebSocket, failing after ``timeout``.

    WebSocketTestSession.receive() has no timeout, so wrap its underlying
    stream receive in anyio.fail_after on the session's own portal.
    """

    async def _receive():
        with anyio.fail_after(timeout):
            return await ws._send_rx.receive()

    message = ws.portal.call(_receive)
    assert message["type"] == "websocket.send", message
    return json.loads(message["text"])


def recv_type(ws, kind: str) -> dict:
    """Receive messages until one has ``type == kind`` (bounded by WAIT overall)."""
    loop_deadline = datetime.now(UTC) + timedelta(seconds=WAIT)
    while True:
        remaining = (loop_deadline - datetime.now(UTC)).total_seconds()
        assert remaining > 0, f"no {kind!r} message within {WAIT}s"
        msg = recv_json(ws, remaining)
        if msg.get("type") == kind:
            return msg


def _poll(db, settings, status_payload, info_payload):
    rec = run_once(
        db, feeds(settings, status_payload, info_payload), settings, PollerState(),
        now=lambda: T0,
    )
    assert rec.ok  # run_once commits, which delivers the NOTIFY
    return rec


def _wait_for_row(pool, sql, params=(), timeout=WAIT):
    deadline = datetime.now(UTC) + timedelta(seconds=timeout)
    while datetime.now(UTC) < deadline:
        with pool.connection() as conn:
            row = conn.execute(sql, params).fetchone()
        if row is not None:
            return row
        time.sleep(0.02)
    raise AssertionError(f"no row for {sql!r} within {timeout}s")


# --- end to end through the listener -------------------------------------------


@pytest.mark.db
def test_ws_receives_poll_message(db, settings, pool, live_client, status_payload, info_payload):
    with live_client.websocket_connect("/api/ws") as ws:
        _poll(db, settings, status_payload, info_payload)
        msg = recv_type(ws, "poll")
    assert msg["polled_at"] == T0.isoformat()
    assert {"polled_at", "feed_last_updated", "stations", "exceptions"} <= set(msg)
    assert msg["stale_after_minutes"] == settings.stale_after_minutes
    assert {s["station_id"] for s in msg["stations"]} == {"s1", "s2", "s3"}
    assert isinstance(msg["exceptions"], list)

    row = _wait_for_row(
        pool,
        "SELECT clients, notified_at <= sent_at FROM delivery_metrics WHERE polled_at = %s",
        (T0,),
    )
    assert row == (1, True)


@pytest.mark.db
def test_rendered_ack_records_latency(db, settings, pool, live_client, status_payload, info_payload):
    with live_client.websocket_connect("/api/ws") as ws:
        _poll(db, settings, status_payload, info_payload)
        msg = recv_type(ws, "poll")
        ws.send_text("not json")  # malformed: ignored, socket stays open
        ws.send_json({"type": "rendered", "polled_at": "2001-01-01T00:00:00+00:00"})  # unknown poll
        ws.send_json({"type": "rendered", "polled_at": msg["polled_at"]})
        row = _wait_for_row(
            pool, "SELECT poll_to_render_ms FROM render_acks WHERE polled_at = %s", (T0,)
        )
    assert row[0] >= 0
    with pool.connection() as conn:
        assert conn.execute("SELECT count(*) FROM render_acks").fetchone()[0] == 1


@pytest.mark.db
def test_ack_is_broadcast(db, settings, pool, live_client):
    sid = db.execute("INSERT INTO stations (station_id) VALUES ('a') RETURNING id").fetchone()[0]
    alert_id = db.execute(
        "INSERT INTO exceptions (station, kind, severity, opened_at) "
        "VALUES (%s, 'stale', 1, %s) RETURNING id",
        (sid, T0),
    ).fetchone()[0]
    db.commit()

    token, _ = issue_token(settings.admin_token_secret, now=datetime.now(UTC), ttl_hours=1)
    with live_client.websocket_connect("/api/ws") as ws:
        r = live_client.post(
            f"/api/exceptions/{alert_id}/ack",
            json={"note": "on it"},
            headers={"Authorization": f"Bearer {token}"},
        )
        assert r.status_code == 200
        msg = recv_type(ws, "ack")
    assert msg["exception"]["id"] == alert_id
    assert msg["exception"]["note"] == "on it"
    assert msg["exception"]["acknowledged_at"] is not None


@pytest.mark.db
def test_report_includes_latency_keys(db):
    report = collection_report(db)
    assert report["poll_to_render_p95_ms"] is None
    assert report["freshness_p50_s"] is None
    assert report["freshness_p95_s"] is None

    for i, (p50, p95, ms) in enumerate([(10, 20, 100), (30, 40, 300)]):
        t = T0 + timedelta(minutes=i)
        db.execute(
            "INSERT INTO delivery_metrics VALUES (%s, %s, %s, 1, %s, %s)", (t, t, t, p50, p95)
        )
        db.execute("INSERT INTO render_acks VALUES (%s, %s, %s)", (t, t, ms))
    report = collection_report(db)
    assert report["freshness_p50_s"] == pytest.approx(20.0)   # median of 10, 30
    assert report["freshness_p95_s"] == pytest.approx(39.0)   # p95 of 20, 40
    assert report["poll_to_render_p95_ms"] == pytest.approx(290.0)


# --- Hub ------------------------------------------------------------------------


class FakeWS:
    def __init__(self, *, fail=False, delay=0.0):
        self.fail, self.delay, self.sent, self.closed = fail, delay, [], False

    async def send_text(self, text):
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.fail:
            raise RuntimeError("connection reset")
        self.sent.append(json.loads(text))

    async def close(self, code=1000):
        self.closed = True


def test_broadcast_survives_dead_client():
    async def scenario():
        hub = Hub()
        dead, good = FakeWS(fail=True), FakeWS()
        await hub.add(dead)
        await hub.add(good)
        delivered = await hub.broadcast({"type": "poll"})
        assert delivered == 1
        assert good.sent == [{"type": "poll"}]
        assert hub.clients == {good}
        # the next broadcast no longer tries the dead socket
        assert await hub.broadcast({"type": "poll"}) == 1

    asyncio.run(scenario())


def test_broadcast_drops_slow_client():
    async def scenario():
        hub = Hub(send_timeout=0.05)
        slow, good = FakeWS(delay=1.0), FakeWS()
        await hub.add(slow)
        await hub.add(good)
        assert await hub.broadcast({"type": "poll"}) == 1
        assert hub.clients == {good}
        await hub.aclose()

    asyncio.run(scenario())


def test_hub_remove_unknown_is_noop():
    Hub().remove(FakeWS())


# --- listener -------------------------------------------------------------------


@pytest.mark.db
def test_listener_reconnects_after_connection_error(db, settings, pool):
    attempts = []

    async def scenario():
        stop = asyncio.Event()
        listened = asyncio.Event()

        async def connect(url, **kwargs):
            attempts.append(kwargs)
            if len(attempts) == 1:
                raise psycopg.OperationalError("connection refused")
            return await psycopg.AsyncConnection.connect(url, **kwargs)

        def on_listen():
            listened.set()

        task = asyncio.create_task(
            listen_loop(
                settings, Hub(), pool, stop=stop, connect=connect,
                retry_seconds=0.05, on_listen=on_listen,
            )
        )
        await asyncio.wait_for(listened.wait(), WAIT)
        stop.set()
        await asyncio.wait_for(task, WAIT)  # stop alone ends the loop

    asyncio.run(scenario())
    assert len(attempts) == 2
    assert attempts[1].get("autocommit") is True
    assert {k: attempts[1].get(k) for k in (
        "keepalives", "keepalives_idle", "keepalives_interval", "keepalives_count"
    )} == {"keepalives": 1, "keepalives_idle": 30, "keepalives_interval": 10, "keepalives_count": 3}


@pytest.mark.db
def test_listener_skips_bad_payload_and_keeps_listening(db, settings, pool):
    """A malformed NOTIFY payload is logged and skipped; the next poll still arrives."""

    async def scenario():
        stop, listened = asyncio.Event(), asyncio.Event()
        hub = Hub()
        good = FakeWS()
        await hub.add(good)
        task = asyncio.create_task(
            listen_loop(settings, hub, pool, stop=stop, on_listen=listened.set)
        )
        await asyncio.wait_for(listened.wait(), WAIT)

        def notify_and_poll():
            db.execute("SELECT pg_notify('poll_done', 'garbage')")
            db.commit()
            db.execute("INSERT INTO polls (polled_at, ok) VALUES (%s, true)", (T0,))
            evaluate_alerts(db, polled_at=T0, feed_last_updated=T0, settings=settings)
            db.execute(
                "SELECT pg_notify('poll_done', %s)", (json.dumps({"polled_at": T0.isoformat()}),)
            )
            db.commit()

        await asyncio.to_thread(notify_and_poll)
        async with asyncio.timeout(WAIT):
            while not good.sent:
                await asyncio.sleep(0.02)
        stop.set()
        await asyncio.wait_for(task, WAIT)
        return good.sent

    sent = asyncio.run(scenario())
    assert [m["type"] for m in sent] == ["poll"]
    assert sent[0]["polled_at"] == T0.isoformat()


@pytest.mark.db
def test_build_poll_message_with_non_utc_session(db, settings):
    """The superseded check compares instants, not ISO strings in the session's zone."""
    from opsconsole.api.live import build_poll_message

    db.execute("INSERT INTO polls (polled_at, ok) VALUES (%s, true)", (T0,))
    db.commit()
    p = ConnectionPool(
        settings.database_url, open=True, kwargs={"options": "-c TimeZone=America/New_York"}
    )
    try:
        msg = build_poll_message(p, settings, T0)
        assert msg is not None
        assert datetime.fromisoformat(msg["polled_at"]) == T0
        assert build_poll_message(p, settings, T0 - timedelta(minutes=5)) is None
    finally:
        p.close()


@pytest.mark.db
def test_build_poll_message_with_no_ok_poll(db, settings, pool):
    from opsconsole.api.live import build_poll_message

    assert build_poll_message(pool, settings, T0) is None


# --- WebSocket hardening ----------------------------------------------------------


def _render_ack_count(pool, polled_at):
    with pool.connection() as conn:
        return conn.execute(
            "SELECT count(*) FROM render_acks WHERE polled_at = %s", (polled_at,)
        ).fetchone()[0]


@pytest.mark.db
def test_rendered_ack_once_per_connection_and_only_for_notified_polls(
    db, settings, pool, live_client, status_payload, info_payload
):
    # A poll the API never received a NOTIFY for (only in delivery_metrics):
    # its ack is ignored, even though the DB knows its notified_at.
    old = T0 - timedelta(hours=1)
    db.execute("INSERT INTO delivery_metrics VALUES (%s, %s, %s, 1, NULL, NULL)", (old, old, old))
    db.commit()

    with live_client.websocket_connect("/api/ws") as ws:
        _poll(db, settings, status_payload, info_payload)
        msg = recv_type(ws, "poll")
        ws.send_json({"type": "rendered", "polled_at": old.isoformat()})
        for _ in range(3):
            ws.send_json({"type": "rendered", "polled_at": msg["polled_at"]})
        _wait_for_row(pool, "SELECT 1 FROM render_acks WHERE polled_at = %s", (T0,))
        time.sleep(0.2)  # let any (wrong) extra acks land
        assert _render_ack_count(pool, T0) == 1

    with live_client.websocket_connect("/api/ws") as ws2:  # another browser
        ws2.send_json({"type": "rendered", "polled_at": msg["polled_at"]})
        deadline = time.monotonic() + WAIT
        while _render_ack_count(pool, T0) < 2 and time.monotonic() < deadline:
            time.sleep(0.02)
    assert _render_ack_count(pool, T0) == 2
    assert _render_ack_count(pool, old) == 0


def _app(settings, pool, **env):
    from dataclasses import replace

    return create_app(replace(settings, **env), pool=pool, start_listener=False)


@pytest.mark.db
def test_ws_rejects_foreign_origin(settings, pool):
    from starlette.websockets import WebSocketDisconnect

    client = TestClient(_app(settings, pool))
    evil = {"Origin": "https://evil.example"}
    with pytest.raises(WebSocketDisconnect) as exc, client.websocket_connect("/api/ws", headers=evil):
        pass
    assert exc.value.code == 1008
    # The configured origin, and no Origin at all (non-browser clients), are allowed.
    with client.websocket_connect("/api/ws", headers={"Origin": "http://localhost:5173"}) as ws:
        ws.send_text("ping")
    with client.websocket_connect("/api/ws") as ws:
        ws.send_text("ping")


@pytest.mark.db
def test_ws_caps_concurrent_clients(settings, pool):
    from starlette.websockets import WebSocketDisconnect

    app = _app(settings, pool, ws_max_clients=1)
    client = TestClient(app)
    with client.websocket_connect("/api/ws") as first:
        first.send_text("ping")
        with pytest.raises(WebSocketDisconnect) as exc, client.websocket_connect("/api/ws") as second:
            second.receive_text()
        assert exc.value.code == 1013
        assert len(app.state.hub.clients) == 1
    # After the first leaves, a new client fits again.
    with client.websocket_connect("/api/ws") as again:
        again.send_text("ping")


@pytest.mark.db
def test_ws_closes_on_oversize_frame(settings, pool):
    from starlette.websockets import WebSocketDisconnect

    client = TestClient(_app(settings, pool))
    with client.websocket_connect("/api/ws") as ws:
        ws.send_text("x" * 5000)
        with pytest.raises(WebSocketDisconnect) as exc:
            ws.receive_text()
    assert exc.value.code == 1009
