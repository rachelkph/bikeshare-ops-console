"""Command-line entry point: ``python -m opsconsole <command>``.

Subcommands: ``migrate``, ``poll [--once]``, ``maintain``,
``check-staleness``, ``report``. Settings are read from the environment on
every invocation. Each command opens its own database connection (except
``poll`` without ``--once``, which runs forever and manages its own
connection lifecycle) and closes it before returning.
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
from datetime import datetime

from opsconsole import db
from opsconsole.config import ConfigError, Settings
from opsconsole.feed import make_client
from opsconsole.maintenance import check_staleness, collection_report, run_maintenance
from opsconsole.migrate import apply_migrations
from opsconsole.poller import PollerState, run_forever, run_once, utcnow

logger = logging.getLogger(__name__)


def _configure_logging() -> None:
    logging.basicConfig(
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
        level=os.environ.get("LOG_LEVEL", "INFO"),
    )


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="opsconsole")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("migrate")
    poll = sub.add_parser("poll")
    poll.add_argument("--once", action="store_true")
    sub.add_parser("maintain")
    sub.add_parser("check-staleness")
    sub.add_parser("report")
    return parser


def _print_report(report: dict) -> None:
    for key, value in report.items():
        if isinstance(value, datetime):
            value = value.isoformat()
        print(f"{key}: {value}")


def main(argv: list[str] | None = None) -> int:
    _configure_logging()
    args = _build_parser().parse_args(argv)

    try:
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

    conn = db.connect(settings.database_url)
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
            if not result.ok:
                print(result.message)
                return 1
            return 0

        if args.command == "report":
            _print_report(collection_report(conn))
            return 0

        raise AssertionError(f"unhandled command: {args.command}")
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main())
