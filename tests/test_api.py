import os
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from conftest import st
from fastapi.testclient import TestClient
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from opsconsole import db as db_module
from opsconsole.alerts import evaluate_alerts
from opsconsole.api.app import _LOGIN_SEMAPHORE, create_app
from opsconsole.auth import hash_password, issue_token
from opsconsole.config import Settings

pytestmark = pytest.mark.db

T = datetime(2026, 11, 28, 12, 0, tzinfo=UTC)

ADMIN_PASSWORD = "correct horse battery staple"  # test fixture, not a real secret
ADMIN_SECRET = "s" * 32


def m(n):
    return timedelta(minutes=n)


def h(n):
    return timedelta(hours=n)


def _poll(conn, settings, t, statuses, feed=None):
    """ensure_stations + write_poll + record_poll(ok) + evaluate_alerts, at time t."""
    feed = t if feed is None else feed
    ids, _ = db_module.ensure_stations(conn, [(s.station_id, None) for s in statuses])
    rows = db_module.write_poll(conn, t, statuses, ids)
    db_module.record_poll(
        conn,
        db_module.PollRecord(
            polled_at=t, ok=True, feed_last_updated=feed,
            stations_seen=len(statuses), rows_inserted=rows,
        ),
    )
    evaluate_alerts(conn, polled_at=t, feed_last_updated=feed, settings=settings)


@pytest.fixture
def settings():
    return Settings.from_env({"DATABASE_URL": os.environ["TEST_DATABASE_URL"]})


@pytest.fixture
def pool(db, settings):
    """A pool on TEST_DATABASE_URL, separate from the `db` fixture's own connection."""
    p = ConnectionPool(settings.database_url, open=True, kwargs={"options": "-c TimeZone=UTC"})
    yield p
    p.close()


@pytest.fixture
def app(settings, pool):
    return create_app(settings, pool=pool, start_listener=False)


@pytest.fixture
def client(app):
    return TestClient(app)


@pytest.fixture
def admin_settings(settings):
    """``settings`` plus admin login configured, via dataclasses.replace."""
    return replace(
        settings,
        admin_password_hash=hash_password(ADMIN_PASSWORD),
        admin_token_secret=ADMIN_SECRET,
    )


@pytest.fixture
def admin_app(admin_settings, pool):
    # A fixed clock (T, the same instant the `seeded` fixture writes its
    # latest poll at) keeps token issue/expiry deterministic in tests.
    return create_app(admin_settings, pool=pool, start_listener=False, now=lambda: T)


@pytest.fixture
def admin_client(admin_app):
    return TestClient(admin_app)


@pytest.fixture
def auth_headers(admin_client):
    """A valid ``Authorization`` header, via a real login against ``admin_client``."""
    token = admin_client.post(
        "/api/admin/login", json={"password": ADMIN_PASSWORD}
    ).json()["token"]
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def seeded(db, settings):
    """a: empty past the hold (alert open); b: uninstalled; c: ok;
    d: present at T - 10m, absent from the latest poll.

    a also has an earlier poll (T - 7h, bikes=5) so the history endpoint has
    an as-of value before a 6-hour window.
    """
    _poll(db, settings, T - h(7), [
        st("a", bikes=5, last=T - h(7)),
        st("b", installed=False, last=T - h(7)),
        st("c", last=T - h(7)),
    ])
    # Unchanged poll at T - 40m: an observed value at the start of the
    # T - 10m poll's drain window, so a's 5 -> 0 drop counts as draining.
    _poll(db, settings, T - m(40), [
        st("a", bikes=5, last=T - m(40)),
        st("b", installed=False, last=T - m(40)),
        st("c", last=T - m(40)),
    ])
    _poll(db, settings, T - m(10), [
        st("a", bikes=0, last=T - m(10)),
        st("b", installed=False, last=T - m(10)),
        st("c", last=T - m(10)),
        st("d", last=T - m(10)),
    ])
    _poll(db, settings, T, [
        st("a", bikes=0, last=T),
        st("b", installed=False, last=T),
        st("c", last=T),
    ])  # d absent from the latest poll
    db.commit()
    return T


STATION_KEYS = {
    "station_id", "name", "lat", "lon", "capacity", "bikes", "ebikes", "docks",
    "is_installed", "is_renting", "is_returning", "last_reported", "state",
}
ALERT_KEYS = {
    "id", "station_id", "name", "kind", "severity", "opened_at",
    "acknowledged_at", "note", "reason",
}


def test_live_empty_database(client):
    r = client.get("/api/stations/live")
    assert r.status_code == 200
    assert r.json() == {
        "polled_at": None, "feed_last_updated": None, "stations": [], "stale_after_minutes": 15,
    }


def test_live_states(client, seeded):
    r = client.get("/api/stations/live")
    assert r.status_code == 200
    body = r.json()
    assert body["polled_at"] == seeded.isoformat()
    assert body["feed_last_updated"] == seeded.isoformat()
    assert body["stale_after_minutes"] == 15

    by_id = {s["station_id"]: s for s in body["stations"]}
    assert set(by_id) == {"a", "b", "c"}
    assert by_id["a"]["state"] == "empty"
    assert by_id["b"]["state"] == "inactive"
    assert by_id["c"]["state"] == "ok"
    assert set(by_id["a"]) == STATION_KEYS


def test_live_excludes_stations_absent_from_latest_poll(client, seeded):
    body = client.get("/api/stations/live").json()
    assert "d" not in {s["station_id"] for s in body["stations"]}


def test_history_limits(client, seeded):
    assert client.get("/api/stations/a/history", params={"hours": 7}).status_code == 422
    assert client.get("/api/stations/unknown/history", params={"hours": 6}).status_code == 404

    r = client.get("/api/stations/a/history", params={"hours": 6})
    assert r.status_code == 200
    body = r.json()
    assert body["station_id"] == "a"
    window_start = seeded - h(6)
    assert body["points"] == [
        {"t": window_start.isoformat(), "bikes": 5, "docks": 5},
        {"t": (seeded - m(10)).isoformat(), "bikes": 0, "docks": 5},
    ]


def test_exceptions_open_sorted(client, seeded):
    assert client.get("/api/exceptions", params={"status": "closed"}).status_code == 422

    r = client.get("/api/exceptions")
    assert r.status_code == 200
    body = r.json()
    # "a" has two open alerts (empty from the hold, draining from the earlier
    # poll's bigger bikes count); severity desc puts empty (3) before
    # draining (2).
    assert [(e["station_id"], e["kind"]) for e in body["exceptions"]] == [
        ("a", "empty"),
        ("a", "draining"),
    ]
    assert set(body["exceptions"][0]) == ALERT_KEYS


def test_ack_flow(admin_client, seeded, auth_headers):
    alert_id = admin_client.get("/api/exceptions").json()["exceptions"][0]["id"]

    before = datetime.now(UTC)
    r = admin_client.post(
        f"/api/exceptions/{alert_id}/ack",
        json={"note": "truck en route"},
        headers=auth_headers,
    )
    after = datetime.now(UTC)
    assert r.status_code == 200
    body = r.json()
    assert body["note"] == "truck en route"
    assert body["acknowledged_at"] is not None
    # acknowledged_at is wall-clock time-of-ack, not the (much earlier)
    # seeded poll time `seeded`.
    acked_at = datetime.fromisoformat(body["acknowledged_at"])
    assert before <= acked_at <= after

    listed = admin_client.get("/api/exceptions").json()["exceptions"][0]
    assert listed["note"] == "truck en route"
    assert listed["acknowledged_at"] == body["acknowledged_at"]

    r2 = admin_client.post(
        f"/api/exceptions/{alert_id}/ack", json={"note": "x" * 501}, headers=auth_headers
    )
    assert r2.status_code == 422


def test_ack_unknown_and_closed(admin_client, seeded, auth_headers):
    r = admin_client.post(
        "/api/exceptions/999999/ack", json={"note": "x"}, headers=auth_headers
    )
    assert r.status_code == 404
    assert "detail" in r.json()

    conn = db_module.connect(os.environ["TEST_DATABASE_URL"])
    try:
        row = conn.execute(
            "INSERT INTO exceptions (station, kind, severity, opened_at, closed_at) "
            "SELECT id, 'full', 3, %s, %s FROM stations WHERE station_id = 'c' "
            "RETURNING id",
            (seeded, seeded),
        ).fetchone()
        conn.commit()
    finally:
        conn.close()

    r2 = admin_client.post(
        f"/api/exceptions/{row[0]}/ack", json={"note": "x"}, headers=auth_headers
    )
    assert r2.status_code == 409
    assert "detail" in r2.json()


def test_login_ok_and_ack_with_token(admin_client, seeded):
    alert_id = admin_client.get("/api/exceptions").json()["exceptions"][0]["id"]

    r = admin_client.post("/api/admin/login", json={"password": ADMIN_PASSWORD})
    assert r.status_code == 200
    body = r.json()
    assert set(body) == {"token", "expires_at"}

    r2 = admin_client.post(
        f"/api/exceptions/{alert_id}/ack",
        json={"note": "truck en route"},
        headers={"Authorization": f"Bearer {body['token']}"},
    )
    assert r2.status_code == 200
    assert r2.json()["note"] == "truck en route"


def test_login_wrong_password_401(admin_client):
    r = admin_client.post("/api/admin/login", json={"password": "not it"})
    assert r.status_code == 401
    assert r.json() == {"detail": "Wrong password"}


def test_login_503_when_admin_not_configured(client, seeded):
    # Review Focus 1: a public deployment that never set the admin env vars
    # must not silently accept any password, and ack must still be locked.
    alert_id = client.get("/api/exceptions").json()["exceptions"][0]["id"]

    r = client.post("/api/admin/login", json={"password": "anything"})
    assert r.status_code == 503
    assert r.json() == {"detail": "Admin login is not configured"}

    r2 = client.post(f"/api/exceptions/{alert_id}/ack", json={"note": "x"})
    assert r2.status_code == 401
    assert r2.json() == {"detail": "Admin sign-in required"}


def test_ack_without_or_with_bad_token_401(admin_client, seeded):
    alert_id = admin_client.get("/api/exceptions").json()["exceptions"][0]["id"]

    r_no_header = admin_client.post(f"/api/exceptions/{alert_id}/ack", json={"note": "x"})
    assert r_no_header.status_code == 401
    assert r_no_header.json() == {"detail": "Admin sign-in required"}

    r_junk = admin_client.post(
        f"/api/exceptions/{alert_id}/ack",
        json={"note": "x"},
        headers={"Authorization": "Bearer junk"},
    )
    assert r_junk.status_code == 401

    expired_token, _ = issue_token(ADMIN_SECRET, now=T - timedelta(hours=13), ttl_hours=12)
    r_expired = admin_client.post(
        f"/api/exceptions/{alert_id}/ack",
        json={"note": "x"},
        headers={"Authorization": f"Bearer {expired_token}"},
    )
    assert r_expired.status_code == 401

    # Unauthenticated ack is rejected before any DB work: even a
    # nonexistent exception id comes back 401, not 404.
    r_unknown = admin_client.post("/api/exceptions/999999/ack", json={"note": "x"})
    assert r_unknown.status_code == 401


def test_ack_with_non_ascii_bearer_token_401(admin_client, seeded):
    # Starlette decodes headers as latin-1, so a raw non-ASCII byte (0xe9,
    # "é" in latin-1) in the Authorization header reaches verify_token as a
    # str. Sent as raw bytes here (httpx itself refuses a non-ASCII str
    # header value) to exercise exactly what the ASGI server would deliver.
    # This must be a clean 401, not a 500 from an uncaught encoding error.
    alert_id = admin_client.get("/api/exceptions").json()["exceptions"][0]["id"]
    r = admin_client.post(
        f"/api/exceptions/{alert_id}/ack",
        json={"note": "x"},
        headers={"Authorization": b"Bearer 9999999999.\xe9"},
    )
    assert r.status_code == 401
    assert r.json() == {"detail": "Admin sign-in required"}


def test_admin_check(admin_client):
    r = admin_client.get("/api/admin/check")
    assert r.status_code == 401

    login = admin_client.post("/api/admin/login", json={"password": ADMIN_PASSWORD}).json()
    r2 = admin_client.get(
        "/api/admin/check", headers={"Authorization": f"Bearer {login['token']}"}
    )
    assert r2.status_code == 200
    assert r2.json() == {"ok": True}


def test_cors_header(client):
    r = client.get("/api/stations/live", headers={"Origin": "http://localhost:5173"})
    assert r.headers.get("access-control-allow-origin") == "http://localhost:5173"


def test_login_429_when_concurrency_limit_busy(admin_client):
    # Two scrypt verifications already in flight (each ~16 MiB, on a 1 GB
    # VM) must make a third login attempt back off rather than start a
    # third concurrent verification, so a burst of logins can't exhaust the
    # server's memory.
    _LOGIN_SEMAPHORE.acquire()
    _LOGIN_SEMAPHORE.acquire()
    try:
        r = admin_client.post("/api/admin/login", json={"password": ADMIN_PASSWORD})
        assert r.status_code == 429
        assert r.json() == {"detail": "Too many requests — slow down"}
        assert r.headers["retry-after"] == "1"
    finally:
        _LOGIN_SEMAPHORE.release()
        _LOGIN_SEMAPHORE.release()

    # The semaphore is released again once free: a normal login still works.
    r2 = admin_client.post("/api/admin/login", json={"password": ADMIN_PASSWORD})
    assert r2.status_code == 200


def test_login_rate_limited_after_10(client):
    # Review Focus 4: the login limit (default 10/min) applies on top of
    # the general per-IP limit, and counts every attempt -- even one that
    # 503s because admin login isn't configured on this `client`.
    for _ in range(10):
        r = client.post("/api/admin/login", json={"password": "anything"})
        assert r.status_code == 503

    r = client.post("/api/admin/login", json={"password": "anything"})
    assert r.status_code == 429
    assert r.json() == {"detail": "Too many requests — slow down"}
    assert int(r.headers["retry-after"]) >= 1


def test_general_limit_returns_429_with_retry_after(settings, pool):
    # A low explicit limit keeps this fast and deterministic, rather than
    # firing 120+ requests against the shared default-settings `client`.
    low_settings = replace(settings, rate_limit_per_minute=3)
    low_client = TestClient(create_app(low_settings, pool=pool, start_listener=False))

    for _ in range(3):
        assert low_client.get("/api/stations/live").status_code == 200

    r = low_client.get("/api/stations/live", headers={"Origin": "http://localhost:5173"})
    assert r.status_code == 429
    assert r.json() == {"detail": "Too many requests — slow down"}
    assert int(r.headers["retry-after"]) >= 1
    # CORSMiddleware must still wrap the 429 (added after RateLimitMiddleware
    # in create_app, so it ends up outermost).
    assert r.headers.get("access-control-allow-origin") == "http://localhost:5173"


def _exception_scan_loops(plan: dict) -> list[int]:
    """Actual loop counts of every plan node that scans the exceptions table."""
    loops = []
    if plan.get("Relation Name") == "exceptions":
        loops.append(plan["Actual Loops"])
    for child in plan.get("Plans", []):
        loops.extend(_exception_scan_loops(child))
    return loops


def test_live_state_with_many_closed_exceptions(db, client, seeded):
    # 10k closed alerts on the seeded stations: they must not change any
    # state, and the open-alert lookup must scan exceptions once, not once
    # per station.
    db.execute(
        "INSERT INTO exceptions (station, kind, severity, opened_at, closed_at) "
        "SELECT s.id, 'full', 3, %s - make_interval(mins => g), %s - make_interval(mins => g) "
        "FROM stations s CROSS JOIN generate_series(1, 2500) g",
        (seeded, seeded),
    )
    db.commit()
    assert db.execute("SELECT count(*) FROM exceptions WHERE closed_at IS NOT NULL").fetchone()[0] >= 10000

    by_id = {s["station_id"]: s["state"] for s in client.get("/api/stations/live").json()["stations"]}
    assert by_id == {"a": "empty", "b": "inactive", "c": "ok"}

    from opsconsole.api.queries import _LIVE_SQL

    [[plan]] = db.execute(
        "EXPLAIN (ANALYZE, FORMAT JSON) " + _LIVE_SQL, {"polled_at": seeded}
    ).fetchone()
    loops = _exception_scan_loops(plan["Plan"])
    assert loops and all(n == 1 for n in loops), loops


# --- /api/forecast, /api/forecast/track-record (Task 6) ---------------------

BACKTEST_META = {
    "threshold": 0.5,
    "hit_rate": 0.61,
    "miss_rate": 0.34,
    "checked": 1200,
    "unscored": 40,
    "events": 900,
    "events_unscored": 12,
    "test": ["2026-06-01", "2026-09-28"],
}


def _forecast_station(db, station_id, name="Station", lat=1.0, lon=2.0):
    return db.execute(
        "INSERT INTO stations (station_id, name, lat, lon) VALUES (%s, %s, %s, %s) "
        "RETURNING id",
        (station_id, name, lat, lon),
    ).fetchone()[0]


def _forecast_latest(db, station, bikes=5, docks=5):
    db.execute(
        "INSERT INTO station_latest (station, polled_at, bikes, docks, is_installed, "
        "is_renting, is_returning) VALUES (%s, %s, %s, %s, true, true, true)",
        (station, T, bikes, docks),
    )


def _forecast_warning(db, station, made_at, kind="bikes", probability=0.8, eta_minutes=20, current=1):
    db.execute(
        "INSERT INTO forecast_warnings (made_at, station, kind, probability, eta_minutes, current) "
        "VALUES (%s, %s, %s, %s, %s, %s)",
        (made_at, station, kind, probability, eta_minutes, current),
    )


def _set_threshold(db, threshold=0.5):
    db.execute("INSERT INTO forecast_meta (key, value) VALUES ('threshold', %s)", (Jsonb(threshold),))


def _set_predicted_at(db, at):
    """What the poller records once predict_and_record succeeds for the poll at ``at``."""
    db.execute(
        "INSERT INTO forecast_meta (key, value) VALUES ('predicted_at', %s) "
        "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value",
        (Jsonb(at.isoformat()),),
    )


def test_forecast_no_profile(client):
    r = client.get("/api/forecast")
    assert r.status_code == 200
    assert r.json() == {"status": "no_profile", "made_at": None, "threshold": None, "items": []}


def test_forecast_items_from_latest_run(db, client):
    _set_threshold(db, 0.5)
    a = _forecast_station(db, "a", name="A", lat=1.0, lon=1.0)
    b = _forecast_station(db, "b", name="B", lat=2.0, lon=2.0)
    c = _forecast_station(db, "c", name="C", lat=3.0, lon=3.0)
    d = _forecast_station(db, "d", name="D", lat=4.0, lon=4.0)
    e = _forecast_station(db, "e", name="Aardvark", lat=5.0, lon=5.0)
    for s, bikes, docks in ((a, 1, 9), (b, 1, 9), (c, 1, 9), (d, 1, 9), (e, 1, 9)):
        _forecast_latest(db, s, bikes=bikes, docks=docks)

    # An older run: excluded even though it scores higher than anything kept.
    db_module.record_poll(db, db_module.PollRecord(polled_at=T - m(10), ok=True))
    _forecast_warning(db, a, T - m(10), kind="bikes", probability=0.99, eta_minutes=1)

    db_module.record_poll(db, db_module.PollRecord(polled_at=T, ok=True))
    # Docks: sorts after every bikes item, whatever its chance.
    _forecast_warning(db, a, T, kind="docks", probability=0.95, eta_minutes=5, current=9)
    # Bikes by chance, highest first; the soonest eta (d) doesn't move it up.
    _forecast_warning(db, b, T, kind="bikes", probability=0.9, eta_minutes=30)
    _forecast_warning(db, c, T, kind="bikes", probability=0.6666667, eta_minutes=10)
    _forecast_warning(db, d, T, kind="bikes", probability=0.5, eta_minutes=5)
    # Same chance as b: the station name breaks the tie ("Aardvark" < "B").
    _forecast_warning(db, e, T, kind="bikes", probability=0.9, eta_minutes=30)
    _set_predicted_at(db, T)
    db.commit()

    r = client.get("/api/forecast")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ok"
    assert body["made_at"] == T.isoformat()
    assert body["threshold"] == 0.5
    assert [i["station_id"] for i in body["items"]] == ["e", "b", "c", "d", "a"]
    assert [i["kind"] for i in body["items"]] == ["bikes"] * 4 + ["docks"]

    c_item = body["items"][2]
    assert c_item["station_id"] == "c"
    assert c_item["name"] == "C"
    assert c_item["lat"] == 3.0
    assert c_item["lon"] == 3.0
    assert c_item["eta_minutes"] == 10
    # Built at read time from kind, the count stored with the warning, the
    # probability and the warning's slot (T is Sat 7:00 am EST).
    assert c_item["reason"] == (
        "1 bike left. On weekends around 7:00 am, this station loses 1 or more bikes "
        "within 30 min 67% of the time."
    )
    assert body["items"][4]["reason"].startswith("9 open docks left. On weekends around 7:00 am")
    assert c_item["bikes"] == 1
    assert c_item["docks"] == 9
    # probability rounds to 4 places (it's stored as real/float4).
    assert c_item["probability"] == 0.6667


def test_forecast_successful_zero_warning_poll_is_ok_and_empty(db, client):
    """The latest poll was predicted and nothing crossed the threshold: "nothing at risk"."""
    _set_threshold(db, 0.5)
    a = _forecast_station(db, "a")
    _forecast_latest(db, a)
    db_module.record_poll(db, db_module.PollRecord(polled_at=T - m(10), ok=True))
    _forecast_warning(db, a, T - m(10))  # an older poll's warning is never carried over
    db_module.record_poll(db, db_module.PollRecord(polled_at=T, ok=True))
    _set_predicted_at(db, T)  # predicted fine, with no warnings
    db.commit()

    body = client.get("/api/forecast").json()
    assert body == {"status": "ok", "made_at": T.isoformat(), "threshold": 0.5, "items": []}


def test_forecast_failed_prediction_is_unavailable(db, client):
    """The latest ok poll is newer than the last successful prediction: "unavailable"."""
    _set_threshold(db, 0.5)
    a = _forecast_station(db, "a")
    _forecast_latest(db, a)
    db_module.record_poll(db, db_module.PollRecord(polled_at=T - m(10), ok=True))
    _forecast_warning(db, a, T - m(10))
    _set_predicted_at(db, T - m(10))
    db_module.record_poll(db, db_module.PollRecord(polled_at=T, ok=True))  # its prediction failed
    db.commit()

    body = client.get("/api/forecast").json()
    assert body == {
        "status": "unavailable",
        "made_at": T.isoformat(),
        "threshold": 0.5,
        "items": [],
    }


def test_forecast_never_predicted_is_unavailable(db, client):
    """A profile is loaded but no poll has been predicted yet."""
    _set_threshold(db, 0.5)
    db_module.record_poll(db, db_module.PollRecord(polled_at=T, ok=True))
    db.commit()

    assert client.get("/api/forecast").json()["status"] == "unavailable"


def test_track_record_endpoint_computes_when_nothing_is_stored(db, client):
    """A fresh deploy (no stored track record yet) still gets one, computed on the spot."""
    db.execute(
        "INSERT INTO forecast_meta (key, value) VALUES ('backtest', %s), ('threshold', %s)",
        (Jsonb(BACKTEST_META), Jsonb(BACKTEST_META["threshold"])),
    )
    db.commit()

    r = client.get("/api/forecast/track-record")
    assert r.status_code == 200
    body = r.json()
    assert datetime.fromisoformat(body.pop("computed_at")).tzinfo is not None
    assert body == {
        "source": "backtest",
        "label": "Tested on past data (Jun–Sep 2026)",
        "hit_rate": 0.61,
        "miss_rate": 0.34,
        "checked": 1200,
        "unscored": 40,
        "events_unscored": 12,
        "daily": [],
        "threshold": 0.5,
    }


def test_track_record_endpoint_serves_the_stored_record(db, client):
    """The scoring job stores the track record; the endpoint just reads it back."""
    stored = {
        "source": "live",
        "label": "Last 7 days",
        "hit_rate": 0.5,
        "miss_rate": 0.25,
        "checked": 10,
        "unscored": 1,
        "events_unscored": 0,
        "daily": [{"date": "2026-11-27", "hit_rate": 0.5, "checked": 10}],
        "threshold": 0.3,
        "computed_at": "2026-11-28T11:55:00+00:00",
    }
    # A backtest is loaded too, so a recomputation would return something else.
    db.execute(
        "INSERT INTO forecast_meta (key, value) VALUES "
        "('backtest', %s), ('threshold', %s), ('track_record', %s)",
        (Jsonb(BACKTEST_META), Jsonb(0.3), Jsonb(stored)),
    )
    db.commit()

    assert client.get("/api/forecast/track-record").json() == stored
