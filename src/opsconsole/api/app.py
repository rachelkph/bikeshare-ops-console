"""The FastAPI app: ``create_app`` wires routes to a connection pool.

See "API shapes" in
docs/superpowers/plans/2026-11-28-phase-1a-operator-console.md for the exact
JSON shapes and status codes. ``start_listener`` is accepted and ignored for
now; Task 6 adds the WebSocket hub and its ``LISTEN`` connection.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Literal

import psycopg
from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from psycopg_pool import ConnectionPool
from pydantic import BaseModel, Field

from opsconsole.alerts import AlertClosed, AlertNotFound, acknowledge, open_alerts
from opsconsole.api import queries
from opsconsole.config import Settings


class AckRequest(BaseModel):
    note: str = Field(max_length=500)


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
) -> FastAPI:
    """Build the FastAPI app for the operator console's REST API."""
    if pool is None:
        pool = ConnectionPool(
            settings.database_url, open=True, kwargs={"options": "-c TimeZone=UTC"}
        )

    app = FastAPI(title="opsconsole")
    app.state.pool = pool

    origins = [o.strip() for o in settings.cors_origins.split(",") if o.strip()]
    app.add_middleware(
        CORSMiddleware,
        allow_origins=origins,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.get("/api/stations/live")
    def stations_live() -> dict:
        with pool.connection() as conn:
            return queries.live_stations(conn)

    @app.get("/api/stations/{station_id}/history")
    def station_history(station_id: str, hours: int = Query(6, ge=1, le=6)) -> dict:
        with pool.connection() as conn:
            result = queries.station_history(conn, station_id, hours, now=_now(conn))
        if result is None:
            raise HTTPException(status_code=404, detail=f"unknown station {station_id!r}")
        return result

    @app.get("/api/exceptions")
    def exceptions_list(status: Literal["open"] = Query("open")) -> dict:
        with pool.connection() as conn:
            alerts = open_alerts(
                conn, now=_now(conn), drain_window_minutes=settings.drain_window_minutes
            )
        return {"exceptions": [a.to_json() for a in alerts]}

    @app.post("/api/exceptions/{exception_id}/ack")
    def exceptions_ack(exception_id: int, body: AckRequest) -> dict:
        try:
            with pool.connection() as conn:
                alert = acknowledge(
                    conn,
                    exception_id,
                    body.note,
                    # Wall-clock, not poll-anchored: acknowledged_at records
                    # when the operator actually acted, which can be well
                    # after (or, with a down poller, long after) the last poll.
                    now=datetime.now(UTC),
                    drain_window_minutes=settings.drain_window_minutes,
                )
        except AlertNotFound:
            raise HTTPException(
                status_code=404, detail=f"unknown exception {exception_id}"
            ) from None
        except AlertClosed:
            raise HTTPException(
                status_code=409, detail=f"exception {exception_id} is already closed"
            ) from None
        return alert.to_json()

    return app
