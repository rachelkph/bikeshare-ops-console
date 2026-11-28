import os
from datetime import UTC, datetime, timedelta

import pytest

from opsconsole import poller
from opsconsole.__main__ import main
from opsconsole.db import PollRecord, record_poll
from opsconsole.maintenance import check_staleness, collection_report
from opsconsole.migrate import apply_migrations

pytestmark = pytest.mark.db
NOW = datetime(2026, 11, 23, 14, 0, tzinfo=UTC)


def test_no_polls_is_stale(db):
    assert not check_staleness(db, NOW, 15).ok


def test_recent_poll_is_fresh(db):
    record_poll(db, PollRecord(NOW - timedelta(minutes=5), True, feed_last_updated=NOW - timedelta(minutes=6)))
    assert check_staleness(db, NOW, 15).ok


def test_old_poll_is_stale(db):
    record_poll(db, PollRecord(NOW - timedelta(minutes=20), True, feed_last_updated=NOW - timedelta(minutes=21)))
    assert not check_staleness(db, NOW, 15).ok


def test_stale_feed_detected_even_when_polls_succeed(db):
    record_poll(db, PollRecord(NOW - timedelta(minutes=1), True, feed_last_updated=NOW - timedelta(minutes=30)))
    r = check_staleness(db, NOW, 15)
    assert not r.ok and "feed" in r.message


def test_report_change_ratio(db):
    record_poll(db, PollRecord(NOW, True, stations_seen=100, rows_inserted=25))
    assert collection_report(db)["change_ratio"] == 0.25


def test_cli_check_staleness_exit_code(db, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", os.environ["TEST_DATABASE_URL"])
    db.commit()
    assert main(["check-staleness"]) == 1


# --- additional coverage beyond the brief's minimum ---


def test_report_empty_database_has_none_ratio_and_counts(db):
    report = collection_report(db)
    assert report["snapshots"] == 0
    assert report["first_polled_at"] is None
    assert report["last_polled_at"] is None
    assert report["polls_ok"] == 0
    assert report["polls_failed"] == 0
    assert report["candidate_rows"] is None
    assert report["change_ratio"] is None


def test_report_counts_ok_and_failed_polls(db):
    record_poll(db, PollRecord(NOW - timedelta(minutes=10), True, stations_seen=10, rows_inserted=2))
    record_poll(db, PollRecord(NOW, False, error="boom"))
    report = collection_report(db)
    assert report["polls_ok"] == 1
    assert report["polls_failed"] == 1
    assert report["first_polled_at"] == NOW - timedelta(minutes=10)
    assert report["last_polled_at"] == NOW


def test_old_poll_message_names_poll_not_feed(db):
    record_poll(db, PollRecord(NOW - timedelta(minutes=20), True, feed_last_updated=NOW - timedelta(minutes=20)))
    r = check_staleness(db, NOW, 15)
    assert not r.ok and "poll" in r.message


def test_cli_check_staleness_exit_code_zero_when_fresh(db, monkeypatch):
    # main() always checks against the real current time (it has no "now"
    # injection point), so record the poll relative to that, not NOW.
    monkeypatch.setenv("DATABASE_URL", os.environ["TEST_DATABASE_URL"])
    monkeypatch.setenv("STALE_AFTER_MINUTES", "15")
    real_now = poller.utcnow()
    record_poll(db, PollRecord(real_now, True, feed_last_updated=real_now))
    db.commit()
    assert main(["check-staleness"]) == 0


def test_cli_migrate_prints_up_to_date(db, monkeypatch, capsys):
    monkeypatch.setenv("DATABASE_URL", os.environ["TEST_DATABASE_URL"])
    db.commit()
    assert main(["migrate"]) == 0
    assert capsys.readouterr().out.strip() == "up to date"


def test_cli_migrate_prints_applied_filenames(monkeypatch, capsys):
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        pytest.skip("TEST_DATABASE_URL is not set")
    monkeypatch.setenv("DATABASE_URL", url)
    from opsconsole import db as db_module

    conn = db_module.connect(url)
    try:
        conn.execute("DROP SCHEMA public CASCADE; CREATE SCHEMA public;")
        conn.commit()
        assert main(["migrate"]) == 0
        out = capsys.readouterr().out.strip().splitlines()
        assert out == ["001_initial.sql"]
        # idempotent: schema already applied via the CLI call above
        assert apply_migrations(conn) == []
    finally:
        conn.close()


def test_cli_report_prints_key_value_lines(db, monkeypatch, capsys):
    monkeypatch.setenv("DATABASE_URL", os.environ["TEST_DATABASE_URL"])
    record_poll(db, PollRecord(NOW, True, stations_seen=4, rows_inserted=4))
    db.commit()
    assert main(["report"]) == 0
    lines = capsys.readouterr().out.strip().splitlines()
    keys = [line.split(":", 1)[0] for line in lines]
    assert keys == [
        "snapshots",
        "first_polled_at",
        "last_polled_at",
        "polls_ok",
        "polls_failed",
        "candidate_rows",
        "change_ratio",
    ]
    assert f"last_polled_at: {NOW.isoformat()}" in lines


def test_cli_config_error_exit_code_2(monkeypatch, capsys):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    assert main(["report"]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "DATABASE_URL" in captured.err


def test_cli_maintain_exit_code_0(db, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", os.environ["TEST_DATABASE_URL"])
    db.commit()
    assert main(["maintain"]) == 0


UNREACHABLE_DATABASE_URL = "postgresql://nouser:nopass@127.0.0.1:1/doesnotexist?connect_timeout=1"


def test_cli_report_database_error_exit_code_3(monkeypatch, capsys):
    monkeypatch.setenv("DATABASE_URL", UNREACHABLE_DATABASE_URL)
    assert main(["report"]) == 3
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "database error" in captured.err


def test_cli_check_staleness_database_error_exit_code_3(monkeypatch, capsys):
    monkeypatch.setenv("DATABASE_URL", UNREACHABLE_DATABASE_URL)
    assert main(["check-staleness"]) == 3
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "database error" in captured.err
