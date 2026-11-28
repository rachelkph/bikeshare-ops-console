"""Applies versioned SQL files from migrations/ to a database."""

from __future__ import annotations

from pathlib import Path

import psycopg

DEFAULT_MIGRATIONS_DIR = Path(__file__).resolve().parent.parent.parent / "migrations"

_CREATE_TRACKING_TABLE = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    filename text PRIMARY KEY,
    applied_at timestamptz DEFAULT now()
)
"""


def apply_migrations(
    conn: psycopg.Connection, directory: Path = DEFAULT_MIGRATIONS_DIR
) -> list[str]:
    """Apply any `*.sql` files in `directory` not yet recorded in schema_migrations.

    Files are applied in filename sort order, each in its own transaction.
    Returns the filenames applied during this call (empty if everything was
    already applied).
    """
    conn.execute(_CREATE_TRACKING_TABLE)
    conn.commit()

    already_applied = {
        row[0] for row in conn.execute("SELECT filename FROM schema_migrations").fetchall()
    }

    applied = []
    for path in sorted(directory.glob("*.sql")):
        if path.name in already_applied:
            continue
        try:
            conn.execute(path.read_text())
            conn.execute("INSERT INTO schema_migrations (filename) VALUES (%s)", (path.name,))
        except Exception:
            conn.rollback()
            raise
        conn.commit()
        applied.append(path.name)

    return applied
