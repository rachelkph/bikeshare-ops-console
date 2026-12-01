import csv
import json
import logging
import os
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from opsconsole import __main__ as cli
from opsconsole import feed, poller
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
        assert out == [
            "001_initial.sql",
            "002_exceptions.sql",
            "003_delivery_metrics.sql",
            "004_forecast.sql",
        ]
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
        "poll_to_render_p95_ms",
        "freshness_p50_s",
        "freshness_p95_s",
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


HEARTBEAT = "https://hc.example.invalid/ping/abc"


@pytest.fixture
def heartbeat(monkeypatch):
    """Route the CLI's heartbeat client through a MockTransport; no real network.

    Returns a dict whose "requests" list collects every request made and
    whose "response" entry is the Response (or exception) to answer with.
    """
    state = {"requests": [], "response": httpx.Response(200)}

    def handler(request: httpx.Request) -> httpx.Response:
        state["requests"].append(request)
        if isinstance(state["response"], Exception):
            raise state["response"]
        return state["response"]

    monkeypatch.setattr(
        cli,
        "make_client",
        lambda settings: feed.make_client(settings, transport=httpx.MockTransport(handler)),
    )
    return state


def _fresh(db, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", os.environ["TEST_DATABASE_URL"])
    monkeypatch.setenv("HEARTBEAT_URL", HEARTBEAT)
    real_now = poller.utcnow()
    record_poll(db, PollRecord(real_now, True, feed_last_updated=real_now))
    db.commit()


def test_cli_check_staleness_pings_heartbeat_when_fresh(db, monkeypatch, heartbeat):
    _fresh(db, monkeypatch)
    assert main(["check-staleness"]) == 0
    assert len(heartbeat["requests"]) == 1
    req = heartbeat["requests"][0]
    assert req.method == "GET" and str(req.url) == HEARTBEAT
    assert req.headers["User-Agent"].startswith("bikeshare-ops-console/")


def test_cli_check_staleness_does_not_ping_heartbeat_when_stale(db, monkeypatch, heartbeat):
    monkeypatch.setenv("DATABASE_URL", os.environ["TEST_DATABASE_URL"])
    monkeypatch.setenv("HEARTBEAT_URL", HEARTBEAT)
    db.commit()  # no polls at all: stale
    assert main(["check-staleness"]) == 1
    assert heartbeat["requests"] == []


def test_cli_check_staleness_no_heartbeat_url_no_request(db, monkeypatch, heartbeat):
    _fresh(db, monkeypatch)
    monkeypatch.delenv("HEARTBEAT_URL")
    assert main(["check-staleness"]) == 0
    assert heartbeat["requests"] == []


def test_cli_heartbeat_non_2xx_logs_warning_keeps_exit_0(db, monkeypatch, heartbeat, caplog):
    _fresh(db, monkeypatch)
    heartbeat["response"] = httpx.Response(503)
    with caplog.at_level(logging.WARNING, logger="opsconsole.__main__"):
        assert main(["check-staleness"]) == 0
    assert any("heartbeat" in r.message and "503" in r.message for r in caplog.records)


def test_cli_heartbeat_network_error_logs_warning_keeps_exit_0(db, monkeypatch, heartbeat, caplog):
    _fresh(db, monkeypatch)
    heartbeat["response"] = httpx.ConnectError("boom")
    with caplog.at_level(logging.WARNING, logger="opsconsole.__main__"):
        assert main(["check-staleness"]) == 0
    assert any("heartbeat" in r.message and "ConnectError" in r.message for r in caplog.records)


def test_cli_invalid_log_level_is_config_error_exit_2(monkeypatch, capsys):
    monkeypatch.setenv("DATABASE_URL", UNREACHABLE_DATABASE_URL)
    monkeypatch.setenv("LOG_LEVEL", "LOUD")
    assert main(["report"]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "LOG_LEVEL" in captured.err and "LOUD" in captured.err


def test_cli_log_level_is_case_insensitive(db, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", os.environ["TEST_DATABASE_URL"])
    monkeypatch.setenv("LOG_LEVEL", "warning")
    db.commit()
    assert main(["report"]) == 0


def test_cli_hash_password_prints_a_hash_verify_password_accepts(monkeypatch, capsys):
    from opsconsole.auth import verify_password

    monkeypatch.setattr(cli.getpass, "getpass", lambda prompt="": "s3cret-pass")
    assert main(["hash-password"]) == 0
    captured = capsys.readouterr()
    out = captured.out.strip()
    assert out and "\n" not in out  # prints the hash only, nothing else
    assert verify_password("s3cret-pass", out)
    assert not verify_password("wrong", out)


def test_cli_hash_password_rejects_mismatch(monkeypatch, capsys):
    answers = iter(["first-password", "second-password"])
    monkeypatch.setattr(cli.getpass, "getpass", lambda prompt="": next(answers))
    assert main(["hash-password"]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "match" in captured.err


def test_cli_hash_password_rejects_empty(monkeypatch, capsys):
    monkeypatch.setattr(cli.getpass, "getpass", lambda prompt="": "")
    assert main(["hash-password"]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""


def test_cli_hash_password_needs_no_database_url(monkeypatch, capsys):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setattr(cli.getpass, "getpass", lambda prompt="": "s3cret-pass")
    assert main(["hash-password"]) == 0


def test_forecast_load_cli(db, monkeypatch, capsys, tmp_path):
    monkeypatch.setenv("DATABASE_URL", os.environ["TEST_DATABASE_URL"])
    db.execute("insert into stations (station_id) values ('uuid-a')")
    db.execute("insert into stations (station_id) values ('uuid-b')")
    db.commit()

    array_15 = "{" + ",".join(f"{0.9 - 0.05 * i:.2f}" for i in range(15)) + "}"
    profile_csv = tmp_path / "profile.csv"
    with open(profile_csv, "w", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(
            ["station_id", "day_type", "slot", "n", "bikes_drop_ge", "docks_drop_ge",
             "bikes_net_median", "docks_net_median"]
        )
        writer.writerow(["uuid-a", 0, 70, 25, array_15, array_15, -6.0, 3.0])
        writer.writerow(["uuid-unknown", 0, 70, 25, array_15, array_15, -6.0, 3.0])

    meta_json = tmp_path / "meta.json"
    meta_json.write_text(
        json.dumps({"threshold": 0.8, "profile_built_at": "2026-11-01T00:00:00+00:00"})
    )

    assert main(["forecast-load", str(profile_csv), str(meta_json)]) == 0
    assert capsys.readouterr().out.strip() == "loaded 1 profile rows (1 unknown stations skipped)"


@pytest.mark.parametrize(
    "case, needle",
    [
        ("missing_meta", "can't read"),
        ("meta_is_a_directory", "can't read"),
        ("malformed_meta", "not valid JSON"),
        ("missing_csv", "can't read"),
    ],
)
def test_forecast_load_cli_bad_files_exit_2(db, monkeypatch, capsys, tmp_path, case, needle):
    monkeypatch.setenv("DATABASE_URL", os.environ["TEST_DATABASE_URL"])
    profile_csv = tmp_path / "profile.csv"
    profile_csv.write_text(
        "station_id,day_type,slot,n,bikes_drop_ge,docks_drop_ge,bikes_net_median,docks_net_median\n"
    )
    meta_json = tmp_path / "meta.json"
    meta_json.write_text(json.dumps({"threshold": 0.3, "profile_built_at": "x"}))
    if case == "missing_meta":
        meta_json = tmp_path / "nope.json"
    elif case == "meta_is_a_directory":
        meta_json = tmp_path
    elif case == "malformed_meta":
        meta_json.write_text("{not json")
    elif case == "missing_csv":
        profile_csv = tmp_path / "nope.csv"

    assert main(["forecast-load", str(profile_csv), str(meta_json)]) == 2
    err = capsys.readouterr().err
    assert needle in err
    assert "Traceback" not in err
