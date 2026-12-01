"""The FastAPI app: ``create_app`` wires routes to a connection pool.

See "API shapes" in
docs/superpowers/plans/2026-11-28-phase-1a-operator-console.md for the exact
JSON shapes and status codes. ``WS /api/ws`` and the NOTIFY listener live
in ``opsconsole.api.live``; the listener runs in the app's lifespan when
``start_listener`` is true.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import threading
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime
from typing import Literal

import psycopg
from fastapi import BackgroundTasks, Depends, FastAPI, Header, HTTPException, Query, WebSocket
from fastapi.middleware.cors import CORSMiddleware
from psycopg_pool import ConnectionPool
from pydantic import BaseModel, Field

from opsconsole.alerts import Alert, AlertClosed, AlertNotFound, acknowledge, open_alerts
from opsconsole.api import queries
from opsconsole.api.live import (
    WS_MAX_MESSAGE_BYTES,
    Hub,
    handle_client_message,
    listen_loop,
)
from opsconsole.auth import issue_token, verify_password, verify_token
from opsconsole.config import Settings
from opsconsole.forecast.store import stored_track_record
from opsconsole.ratelimit import RateLimiter, RateLimitMiddleware

logger = logging.getLogger(__name__)

# Bounds concurrent password verifications: each scrypt call takes roughly
# 16 MiB (see auth._SCRYPT_MAXMEM) and uvicorn's threadpool can run ~40
# sync route handlers at once, so an unbounded burst of concurrent logins
# could exhaust a 1 GB VM. A non-blocking acquire means a login that can't
# get a slot fails fast with 429 instead of queuing and adding to the
# memory pressure it's trying to avoid.
_LOGIN_SEMAPHORE = threading.BoundedSemaphore(2)


class AckRequest(BaseModel):
    note: str = Field(max_length=500)


class LoginRequest(BaseModel):
    password: str = Field(max_length=200)


def _now(conn: psycopg.Connection) -> datetime:
    """The latest ok poll's ``polled_at``, else wall-clock UTC now.

    Anchoring "now" to the last poll (when there is one) keeps history and
    the exceptions list's "{m} min" reason text deterministic in tests
    without faking the clock. The ack endpoint deliberately does *not* use
    this: ``acknowledged_at`` must record when the operator actually acted,
    not the last poll time (see ``exceptions_ack``).
    """
    row = conn.execute(
        "SELECT polled_at FROM polls WHERE ok ORDER BY polled_at DESC LIMIT 1"
    ).fetchone()
    return row[0] if row is not None else datetime.now(UTC)


def create_app(
    settings: Settings,
    *,
    pool: ConnectionPool | None = None,
    start_listener: bool = True,
    now: Callable[[], datetime] | None = None,
) -> FastAPI:
    """Build the FastAPI app for the operator console's REST API and WebSocket.

    The lifespan runs the NOTIFY listener (when ``start_listener``), stops
    it on shutdown, and closes the pool only if this function created it.
    ``app.state.listening`` is set once the listener's LISTEN is in effect.

    ``now`` is the clock used for issuing and checking admin tokens
    (defaults to wall-clock UTC); tests inject a fixed clock here.
    """
    owns_pool = pool is None
    clock = now or (lambda: datetime.now(UTC))
    if pool is None:
        pool = ConnectionPool(
            settings.database_url, open=True, kwargs={"options": "-c TimeZone=UTC"}
        )
    hub = Hub()
    listening = threading.Event()

    @contextlib.asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        stop = asyncio.Event()
        task = None
        if start_listener:
            task = asyncio.create_task(
                listen_loop(settings, hub, pool, stop=stop, on_listen=listening.set)
            )
        try:
            yield
        finally:
            stop.set()
            if task is not None:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task
            await hub.aclose()
            if owns_pool:
                await asyncio.to_thread(pool.close)

    app = FastAPI(title="opsconsole", lifespan=lifespan)
    app.state.pool = pool
    app.state.hub = hub
    app.state.listening = listening

    # Added before CORSMiddleware below so CORS ends up outermost (Starlette
    # wraps in reverse add order) and still decorates a 429 response from
    # this middleware with the right Access-Control-* headers.
    app.add_middleware(
        RateLimitMiddleware,
        general=RateLimiter(settings.rate_limit_per_minute),
        login=RateLimiter(settings.login_rate_limit_per_minute),
    )

    origins = [o.strip() for o in settings.cors_origins.split(",") if o.strip()]
    app.add_middleware(
        CORSMiddleware,
        allow_origins=origins,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    def _has_valid_bearer(authorization: str | None) -> bool:
        if not settings.admin_token_secret or not authorization:
            return False
        scheme, _, token = authorization.partition(" ")
        if scheme.lower() != "bearer" or not token:
            return False
        return verify_token(settings.admin_token_secret, token, now=clock())

    async def require_admin(authorization: str | None = Header(default=None)) -> None:
        if not _has_valid_bearer(authorization):
            raise HTTPException(status_code=401, detail="Admin sign-in required")

    @app.post("/api/admin/login")
    def admin_login(body: LoginRequest) -> dict:
        if not settings.admin_password_hash or not settings.admin_token_secret:
            raise HTTPException(status_code=503, detail="Admin login is not configured")
        if not _LOGIN_SEMAPHORE.acquire(blocking=False):
            raise HTTPException(
                status_code=429,
                detail="Too many requests — slow down",
                headers={"Retry-After": "1"},
            )
        try:
            password_ok = verify_password(body.password, settings.admin_password_hash)
        finally:
            _LOGIN_SEMAPHORE.release()
        if not password_ok:
            raise HTTPException(status_code=401, detail="Wrong password")
        token, expires_at = issue_token(
            settings.admin_token_secret, now=clock(), ttl_hours=settings.admin_token_hours
        )
        return {"token": token, "expires_at": expires_at.isoformat()}

    @app.get("/api/admin/check")
    async def admin_check(_admin: None = Depends(require_admin)) -> dict:
        return {"ok": True}

    @app.get("/api/stations/live")
    def stations_live() -> dict:
        with pool.connection() as conn:
            live = queries.live_stations(conn)
        # The client warns "data not updating" once polled_at is older than this.
        return {**live, "stale_after_minutes": settings.stale_after_minutes}

    @app.get("/api/stations/{station_id}/history")
    def station_history(station_id: str, hours: int = Query(6, ge=1, le=6)) -> dict:
        with pool.connection() as conn:
            result = queries.station_history(conn, station_id, hours, now=_now(conn))
        if result is None:
            raise HTTPException(status_code=404, detail=f"unknown station {station_id!r}")
        return result

    @app.get("/api/forecast")
    def forecast() -> dict:
        with pool.connection() as conn:
            return queries.forecast(conn)

    @app.get("/api/forecast/track-record")
    def forecast_track_record() -> dict:
        with pool.connection() as conn:
            return stored_track_record(conn, clock())

    @app.get("/api/exceptions")
    def exceptions_list(status: Literal["open"] = Query("open")) -> dict:
        with pool.connection() as conn:
            alerts = open_alerts(
                conn, now=_now(conn), drain_window_minutes=settings.drain_window_minutes
            )
        return {"exceptions": [a.to_json() for a in alerts]}

    def _acknowledge(exception_id: int, note: str) -> Alert:
        with pool.connection() as conn:
            return acknowledge(
                conn,
                exception_id,
                note,
                # Wall-clock, not poll-anchored: acknowledged_at records
                # when the operator actually acted, which can be well
                # after (or, with a down poller, long after) the last poll.
                now=datetime.now(UTC),
                drain_window_minutes=settings.drain_window_minutes,
            )

    @app.post("/api/exceptions/{exception_id}/ack")
    async def exceptions_ack(
        exception_id: int,
        body: AckRequest,
        background: BackgroundTasks,
        _admin: None = Depends(require_admin),
    ) -> dict:
        # The DB work runs in a thread so the event loop (which also serves
        # the WebSockets and the listener) never blocks on it. ``acknowledge``
        # commits; the broadcast runs as a background task after the
        # response is sent, so a slow client never delays the operator.
        try:
            alert = await asyncio.to_thread(_acknowledge, exception_id, body.note)
        except AlertNotFound:
            raise HTTPException(
                status_code=404, detail=f"unknown exception {exception_id}"
            ) from None
        except AlertClosed:
            raise HTTPException(
                status_code=409, detail=f"exception {exception_id} is already closed"
            ) from None
        alert_json = alert.to_json()
        background.add_task(hub.broadcast, {"type": "ack", "exception": alert_json})
        return alert_json

    @app.websocket("/api/ws")
    async def ws(websocket: WebSocket) -> None:
        # Browsers always send Origin; refuse cross-site pages (before the
        # handshake completes). A missing Origin is a non-browser client.
        origin = websocket.headers.get("origin")
        if origin is not None and origin not in origins:
            await websocket.close(code=1008)
            return
        await websocket.accept()
        # No await between this check and hub.add, so the cap can't be raced.
        if len(hub.clients) >= settings.ws_max_clients:
            await websocket.close(code=1013)  # try again later
            return
        await hub.add(websocket)
        acked: set[datetime] = set()
        try:
            while True:
                message = await websocket.receive()
                if message["type"] == "websocket.disconnect":
                    break
                text, data = message.get("text"), message.get("bytes")
                size = len(text.encode()) if text is not None else len(data or b"")
                if size > WS_MAX_MESSAGE_BYTES:
                    await websocket.close(code=1009)  # message too big
                    break
                try:
                    await handle_client_message(hub, pool, text, acked)
                except Exception:  # a bad message never closes the socket
                    logger.exception("failed to handle websocket message")
        finally:
            hub.remove(websocket)

    return app
