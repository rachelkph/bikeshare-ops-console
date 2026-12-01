"""Command-line entry point: ``python -m opsconsole <command>``.

Subcommands: ``migrate``, ``poll [--once]``, ``maintain``,
``check-staleness``, ``report``, ``api``, ``hash-password``,
``forecast-load PROFILE_CSV META_JSON``. Settings are
read from the environment on every invocation. Each command opens its own
database connection (except ``poll`` without ``--once``, which runs forever
and manages its own connection lifecycle, ``api``, which runs uvicorn and
manages its own connection pool, and ``hash-password``, which touches no
database) and closes it before returning.

``hash-password`` prompts twice (via ``getpass``, so nothing echoes),
refuses an empty or mismatched entry, and prints only the resulting hash to
stdout for pasting into ``ADMIN_PASSWORD_HASH``. It needs no environment
configuration, so it runs before ``Settings.from_env`` below.

When ``check-staleness`` finds the collection fresh it also pings
``HEARTBEAT_URL`` (if set); see ``_send_heartbeat``. Fresh or stale, it then
scores forecast warnings whose window has closed and stores the refreshed
track record (``_score_forecast``); a failure in either is logged and never
changes the exit code.

Exit codes: ``0`` success; ``1`` ``check-staleness`` found the collection
stale, or ``poll --once`` failed; ``2`` invalid/missing configuration
(``ConfigError``), or ``forecast-load``'s files are missing or unreadable,
its meta_json isn't valid JSON, or is missing a required key
(``ProfileLoadError``); ``3`` a database error (failed to connect, or a
query failed once connected, including a malformed profile CSV).
"""

from __future__ import annotations

import argparse
import getpass
import json
import logging
import os
import sys
from datetime import datetime
from pathlib import Path

import psycopg

from opsconsole import db
from opsconsole.auth import hash_password
from opsconsole.config import ConfigError, Settings
from opsconsole.feed import make_client
from opsconsole.forecast.store import (
    ProfileLoadError,
    load_profile,
    refresh_track_record,
    score_due,
)
from opsconsole.maintenance import check_staleness, collection_report, run_maintenance
from opsconsole.migrate import apply_migrations
from opsconsole.poller import PollerState, run_forever, run_once, utcnow

logger = logging.getLogger(__name__)


def _configure_logging() -> None:
    """Configure root logging from LOG_LEVEL (case-insensitive; default INFO).

    Raises ConfigError for an unknown level name, so a typo in the env file
    is reported like any other config error (exit 2) instead of a traceback.
    """
    raw = os.environ.get("LOG_LEVEL") or "INFO"
    level = logging.getLevelNamesMapping().get(raw.strip().upper())
    if level is None:
        raise ConfigError(
            f"LOG_LEVEL must be one of DEBUG, INFO, WARNING, ERROR, CRITICAL; got {raw!r}"
        )
    logging.basicConfig(
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
        level=level,
    )


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="opsconsole",
        description=(
            "Exit codes: 0 ok; 1 check-staleness is stale, or poll --once failed; "
            "2 config error; 3 database error."
        ),
    )
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("migrate")
    poll = sub.add_parser("poll")
    poll.add_argument("--once", action="store_true")
    sub.add_parser("maintain")
    sub.add_parser("check-staleness")
    sub.add_parser("report")
    sub.add_parser("api")
    sub.add_parser("hash-password")
    forecast_load = sub.add_parser("forecast-load")
    forecast_load.add_argument("profile_csv", type=Path)
    forecast_load.add_argument("meta_json", type=Path)
    return parser


def _send_heartbeat(settings: Settings) -> None:
    """GET ``settings.heartbeat_url`` if set. Never raises.

    Called only after ``check-staleness`` finds the collection fresh, so the
    dead-man's-switch service stops hearing from us when the poller dies,
    the database is down, the feed freezes, or the whole VM is gone. A
    failed ping is logged and otherwise ignored: it must not turn a fresh
    staleness check into a failed one.
    """
    if not settings.heartbeat_url:
        return
    try:
        with make_client(settings) as client:
            response = client.get(settings.heartbeat_url)
    except Exception as exc:  # noqa: BLE001 - heartbeat failures are logged, not raised
        logger.warning("heartbeat request failed: %s: %s", type(exc).__name__, exc)
        return
    if not response.is_success:
        logger.warning("heartbeat request failed: HTTP %d", response.status_code)


def _rollback_after(conn: psycopg.Connection, what: str, exc: Exception) -> None:
    logger.warning("%s failed: %s: %s", what, type(exc).__name__, exc)
    try:
        conn.rollback()
    except Exception:
        logger.exception("rollback after failed %s also failed", what)


def _score_forecast(conn: psycopg.Connection, settings: Settings) -> None:
    """Run ``score_due`` and commit, then store the track record and commit. Never raises.

    Runs after the staleness/heartbeat logic, in its own try/excepts, so a
    scoring bug or a failed query can never block the heartbeat or change
    ``check-staleness``'s exit code. The scores are committed before the
    track record is computed, so a track-record failure never loses them.
    """
    now = utcnow()
    try:
        result = score_due(conn, now, settings.station_stale_minutes)
        conn.commit()
    except Exception as exc:  # noqa: BLE001 - scoring failures are logged, not raised
        _rollback_after(conn, "forecast scoring", exc)
        return
    logger.info(
        "forecast scoring: hits=%d false_alarms=%d unscored=%d events=%d",
        result.hits,
        result.false_alarms,
        result.unscored,
        result.events,
    )
    try:
        refresh_track_record(conn, now)
        conn.commit()
    except Exception as exc:  # noqa: BLE001 - logged, not raised, like scoring
        _rollback_after(conn, "forecast track record", exc)


def _print_report(report: dict) -> None:
    for key, value in report.items():
        if isinstance(value, datetime):
            value = value.isoformat()
        print(f"{key}: {value}")


def _hash_password_command() -> int:
    """Prompt twice via ``getpass`` and print the hash of the entered password.

    Never echoes or logs the password itself. Returns 2 (the config-error
    exit code) on an empty or mismatched entry.
    """
    password = getpass.getpass("Password: ")
    confirm = getpass.getpass("Confirm password: ")
    if not password or password != confirm:
        print("passwords did not match or were empty", file=sys.stderr)
        return 2
    print(hash_password(password))
    return 0


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)

    if args.command == "hash-password":
        return _hash_password_command()

    try:
        _configure_logging()
        settings = Settings.from_env(os.environ)
    except ConfigError as exc:
        print(str(exc), file=sys.stderr)
        return 2

    if args.command == "poll" and not args.once:
        try:
            run_forever(settings)
        except KeyboardInterrupt:
            pass
        return 0

    if args.command == "api":
        import uvicorn

        from opsconsole.api.app import create_app
        from opsconsole.api.live import WS_MAX_MESSAGE_BYTES

        uvicorn.run(
            create_app(settings),
            host=settings.api_host,
            port=settings.api_port,
            ws_max_size=WS_MAX_MESSAGE_BYTES,
        )
        return 0

    try:
        conn = db.connect(settings.database_url)
    except psycopg.Error as exc:
        print(f"database error: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 3

    try:
        if args.command == "migrate":
            applied = apply_migrations(conn)
            if applied:
                for name in applied:
                    print(name)
            else:
                print("up to date")
            return 0

        if args.command == "poll":  # --once
            client = make_client(settings)
            rec = run_once(conn, client, settings, PollerState())
            return 0 if rec.ok else 1

        if args.command == "maintain":
            run_maintenance(conn, settings, utcnow())
            return 0

        if args.command == "check-staleness":
            result = check_staleness(conn, utcnow(), settings.stale_after_minutes)
            if result.ok:
                _send_heartbeat(settings)
            else:
                print(result.message)
            _score_forecast(conn, settings)
            return 0 if result.ok else 1

        if args.command == "report":
            _print_report(collection_report(conn))
            return 0

        if args.command == "forecast-load":
            try:
                result = load_profile(conn, args.profile_csv, args.meta_json)
            except ProfileLoadError as exc:
                print(str(exc), file=sys.stderr)
                return 2
            except json.JSONDecodeError as exc:
                print(f"forecast-load: {args.meta_json} is not valid JSON: {exc}", file=sys.stderr)
                return 2
            except OSError as exc:
                what = exc.filename or "an input file"
                print(f"forecast-load: can't read {what}: {exc.strerror or exc}", file=sys.stderr)
                return 2
            print(f"loaded {result.rows} profile rows ({result.unknown_stations} unknown stations skipped)")
            return 0

        raise AssertionError(f"unhandled command: {args.command}")
    except psycopg.Error as exc:
        print(f"database error: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 3
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main())
