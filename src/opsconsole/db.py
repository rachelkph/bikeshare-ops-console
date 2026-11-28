"""Database connection helper."""

from __future__ import annotations

import psycopg


def connect(url: str) -> psycopg.Connection:
    """Open a connection with autocommit off and the session TimeZone set to UTC."""
    return psycopg.connect(url, autocommit=False, options="-c TimeZone=UTC")
