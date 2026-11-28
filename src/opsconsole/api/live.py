"""The live-push path: Postgres NOTIFY -> WebSocket broadcast -> delivery metrics.

The poller sends ``NOTIFY poll_done '{"polled_at": iso}'`` inside its poll
transaction, so it is delivered on commit. ``listen_loop`` holds a dedicated
autocommit ``psycopg.AsyncConnection`` that LISTENs on that channel; for
each notification it builds the ``poll`` message from the sync pool (in a
worker thread, so the event loop never blocks on a query), broadcasts it to
every WebSocket client through the ``Hub``, and writes a ``delivery_metrics``
row. Browsers answer each poll with ``{"type": "rendered", "polled_at"}``,
recorded in ``render_acks`` by ``handle_client_message``.

See "API shapes" and ``migrations/003_delivery_metrics.sql`` in
docs/superpowers/plans/2026-11-28-phase-1a-operator-console.md.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import math
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any, Protocol

import psycopg
from psycopg import sql
from psycopg_pool import ConnectionPool

from opsconsole.alerts import open_alerts
from opsconsole.api import queries
from opsconsole.config import Settings
from opsconsole.poller import POLL_CHANNEL

logger = logging.getLogger(__name__)

SEND_TIMEOUT_SECONDS = 5.0
WS_MAX_MESSAGE_BYTES = 4096  # browsers only send small ``rendered`` acks
_RECENT_POLLS = 64  # notified_at kept in memory for this many recent polls


class Client(Protocol):
    async def send_text(self, data: str) -> None: ...
    async def close(self, code: int = 1000) -> None: ...


def _utcnow() -> datetime:
    return datetime.now(UTC)


class Hub:
    """The set of connected WebSocket clients, and broadcast to all of them.

    Each client has its own lock so a poll broadcast and an ack broadcast
    never write to the same socket at once. A send that raises or takes
    longer than ``send_timeout`` drops that client (and closes it, best
    effort, in the background) without affecting the others.

    ``notified`` maps recent polls' ``polled_at`` to when the API received
    their NOTIFY. It is filled before the broadcast, so a browser's
    ``rendered`` ack can be matched even if it arrives before the
    ``delivery_metrics`` row has been written.
    """

    def __init__(self, *, send_timeout: float = SEND_TIMEOUT_SECONDS) -> None:
        self.send_timeout = send_timeout
        self._clients: dict[Client, asyncio.Lock] = {}
        self._closing: set[asyncio.Task] = set()
        self.notified: OrderedDict[datetime, datetime] = OrderedDict()

    @property
    def clients(self) -> set[Client]:
        return set(self._clients)

    async def add(self, ws: Client) -> None:
        self._clients[ws] = asyncio.Lock()

    def remove(self, ws: Client) -> None:
        self._clients.pop(ws, None)

    def remember_notified(self, polled_at: datetime, notified_at: datetime) -> None:
        self.notified[polled_at] = notified_at
        self.notified.move_to_end(polled_at)
        while len(self.notified) > _RECENT_POLLS:
            self.notified.popitem(last=False)

    async def _send(self, ws: Client, lock: asyncio.Lock, text: str) -> bool:
        try:
            async with asyncio.timeout(self.send_timeout):
                async with lock:
                    await ws.send_text(text)
            return True
        except Exception as exc:  # noqa: BLE001 - any send failure drops the client
            logger.info("dropping websocket client: %s: %s", type(exc).__name__, exc)
            return False

    async def broadcast(self, message: dict) -> int:
        """Send ``message`` to every client concurrently; return how many got it."""
        text = json.dumps(message)
        targets = list(self._clients.items())
        results = await asyncio.gather(*(self._send(ws, lock, text) for ws, lock in targets))
        for (ws, _), ok in zip(targets, results, strict=True):
            if not ok:
                self.remove(ws)
                self._close_later(ws)
        return sum(results)

    def _close_later(self, ws: Client) -> None:
        async def _close() -> None:
            with contextlib.suppress(Exception):
                async with asyncio.timeout(1.0):
                    await ws.close(code=1011)

        task = asyncio.get_running_loop().create_task(_close())
        self._closing.add(task)
        task.add_done_callback(self._closing.discard)

    async def aclose(self) -> None:
        """Wait for (or cancel) any background closes of dropped clients."""
        for task in list(self._closing):
            task.cancel()
        await asyncio.gather(*self._closing, return_exceptions=True)


# --- building the poll message and recording metrics (sync; run in threads) ------


def _percentile(sorted_values: list[float], q: float) -> float | None:
    """Linear interpolation between closest ranks, like Postgres percentile_cont."""
    if not sorted_values:
        return None
    pos = (len(sorted_values) - 1) * q
    lo, hi = math.floor(pos), math.ceil(pos)
    return sorted_values[lo] + (sorted_values[hi] - sorted_values[lo]) * (pos - lo)


def freshness(stations: list[dict], at: datetime) -> tuple[float | None, float | None]:
    """(p50, p95) of seconds since ``last_reported`` over stations that have one."""
    ages = sorted(
        (at - datetime.fromisoformat(s["last_reported"])).total_seconds()
        for s in stations
        if s.get("last_reported")
    )
    return _percentile(ages, 0.5), _percentile(ages, 0.95)


def build_poll_message(
    pool: ConnectionPool, settings: Settings, polled_at: datetime
) -> dict | None:
    """The ``poll`` message for ``polled_at``, or None if it is not the newest ok poll.

    ``live_stations`` always reflects the newest ok poll; if a newer poll
    has already committed, its own notification follows and carries that
    data, so this (older) one is skipped rather than mislabelled.
    """
    with pool.connection() as conn:
        live = queries.live_stations(conn)
        # Compare instants: the ISO string carries the session's TimeZone
        # offset, which need not match the NOTIFY payload's.
        newest = live["polled_at"]
        if newest is None or datetime.fromisoformat(newest) != polled_at:
            return None
        alerts = open_alerts(
            conn, now=polled_at, drain_window_minutes=settings.drain_window_minutes
        )
    return {
        "type": "poll",
        **live,
        "stale_after_minutes": settings.stale_after_minutes,
        "exceptions": [a.to_json() for a in alerts],
    }


def record_delivery(
    pool: ConnectionPool,
    *,
    polled_at: datetime,
    notified_at: datetime,
    sent_at: datetime,
    clients: int,
    freshness_p50_s: float | None,
    freshness_p95_s: float | None,
) -> None:
    with pool.connection() as conn:
        conn.execute(
            "INSERT INTO delivery_metrics (polled_at, notified_at, sent_at, clients, "
            "freshness_p50_s, freshness_p95_s) VALUES (%s, %s, %s, %s, %s, %s) "
            "ON CONFLICT (polled_at) DO NOTHING",
            (polled_at, notified_at, sent_at, clients, freshness_p50_s, freshness_p95_s),
        )
        conn.commit()


def record_render_ack(
    pool: ConnectionPool,
    polled_at: datetime,
    received_at: datetime,
    notified_at: datetime,
) -> None:
    """Insert a ``render_acks`` row for a poll whose NOTIFY this API received."""
    ms = max(0, round((received_at - notified_at).total_seconds() * 1000))
    with pool.connection() as conn:
        conn.execute(
            "INSERT INTO render_acks (polled_at, received_at, poll_to_render_ms) "
            "VALUES (%s, %s, %s) ON CONFLICT DO NOTHING",
            (polled_at, received_at, ms),
        )
        conn.commit()


# --- async glue ----------------------------------------------------------------


async def handle_notification(
    settings: Settings, hub: Hub, pool: ConnectionPool, payload: str, notified_at: datetime
) -> None:
    """Broadcast the poll named by a NOTIFY ``payload`` and record its delivery."""
    polled_at = datetime.fromisoformat(json.loads(payload)["polled_at"])
    if polled_at.tzinfo is None:
        raise ValueError(f"polled_at has no timezone: {payload!r}")
    hub.remember_notified(polled_at, notified_at)

    message = await asyncio.to_thread(build_poll_message, pool, settings, polled_at)
    if message is None:
        logger.debug("skipping superseded poll %s", polled_at.isoformat())
        return
    delivered = await hub.broadcast(message)
    sent_at = _utcnow()
    p50, p95 = freshness(message["stations"], sent_at)
    await asyncio.to_thread(
        record_delivery,
        pool,
        polled_at=polled_at,
        notified_at=notified_at,
        sent_at=sent_at,
        clients=delivered,
        freshness_p50_s=p50,
        freshness_p95_s=p95,
    )


async def handle_client_message(
    hub: Hub, pool: ConnectionPool, text: str | None, acked: set[datetime] | None = None
) -> None:
    """Handle one message from a browser. Anything malformed or unknown is ignored.

    A ``rendered`` ack is recorded only for a poll in ``hub.notified`` (one
    this API broadcast recently; no DB lookup, so a client can't make us
    record acks for arbitrary polls) and, when ``acked`` (the connection's
    own set of already-acked polls) is given, at most once per connection.
    """
    received_at = _utcnow()
    try:
        msg = json.loads(text) if text is not None else None
    except ValueError:
        return
    if not isinstance(msg, dict) or msg.get("type") != "rendered":
        return
    raw = msg.get("polled_at")
    if not isinstance(raw, str):
        return
    try:
        polled_at = datetime.fromisoformat(raw)
    except ValueError:
        return
    if polled_at.tzinfo is None:
        return
    notified_at = hub.notified.get(polled_at)
    if notified_at is None:
        return
    if acked is not None:
        if polled_at in acked:
            return
        acked.add(polled_at)
        # Forget acks for polls that have aged out of hub.notified.
        if len(acked) > _RECENT_POLLS:
            acked.intersection_update(hub.notified)
    await asyncio.to_thread(record_render_ack, pool, polled_at, received_at, notified_at)


Connect = Callable[..., Awaitable[psycopg.AsyncConnection[Any]]]


async def _consume(
    aconn: psycopg.AsyncConnection[Any], settings: Settings, hub: Hub, pool: ConnectionPool
) -> None:
    """Handle notifications on ``aconn`` forever (until it errors or is cancelled)."""
    async with contextlib.aclosing(aconn.notifies()) as notifies:
        async for notify in notifies:
            try:
                await handle_notification(settings, hub, pool, notify.payload, _utcnow())
            except Exception:  # one bad poll must not stop the loop
                logger.exception("failed to broadcast poll %r", notify.payload)


async def listen_loop(
    settings: Settings,
    hub: Hub,
    pool: ConnectionPool,
    *,
    stop: asyncio.Event,
    connect: Connect = psycopg.AsyncConnection.connect,
    retry_seconds: float = 5.0,
    on_listen: Callable[[], None] | None = None,
) -> None:
    """LISTEN on ``POLL_CHANNEL`` until ``stop`` is set, reconnecting on errors.

    Each connection is dedicated and autocommit. Notifications are handled
    one at a time, in order. Setting ``stop`` ends the loop promptly, even
    mid-wait or mid-retry. ``on_listen`` is called each time LISTEN is in
    effect (the app and tests use it as a readiness signal).
    """
    listen = sql.SQL("LISTEN {}").format(sql.Identifier(POLL_CHANNEL))
    while not stop.is_set():
        try:
            # TCP keepalives so a silently dropped connection (NAT, failover)
            # errors out and reconnects instead of waiting forever.
            aconn = await connect(
                settings.database_url,
                autocommit=True,
                keepalives=1,
                keepalives_idle=30,
                keepalives_interval=10,
                keepalives_count=3,
            )
            async with aconn:
                await aconn.execute(listen)
                logger.info("listening on %s", POLL_CHANNEL)
                if on_listen is not None:
                    on_listen()
                consumer = asyncio.create_task(_consume(aconn, settings, hub, pool))
                stopper = asyncio.create_task(stop.wait())
                try:
                    await asyncio.wait({consumer, stopper}, return_when=asyncio.FIRST_COMPLETED)
                finally:
                    for t in (consumer, stopper):
                        t.cancel()
                    await asyncio.gather(consumer, stopper, return_exceptions=True)
                if not consumer.cancelled() and consumer.exception() is not None:
                    raise consumer.exception()
        except Exception as exc:  # any listener failure: log, back off, reconnect
            logger.warning(
                "listener connection error: %s: %s; retrying in %ss",
                type(exc).__name__, exc, retry_seconds,
                exc_info=not isinstance(exc, psycopg.Error),
            )
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(retry_seconds):
                    await stop.wait()
