import pytest

from opsconsole.config import ConfigError, Settings

BASE = {"DATABASE_URL": "postgresql://localhost/x"}


def test_defaults():
    s = Settings.from_env(BASE)
    assert s.poll_interval_seconds == 300
    assert s.retention_days == 90
    assert s.region_id is None
    assert s.stale_after_minutes == 15
    assert s.status_url == "https://gbfs.citibikenyc.com/gbfs/en/station_status.json"


def test_missing_database_url_raises():
    with pytest.raises(ConfigError, match="DATABASE_URL"):
        Settings.from_env({})


def test_interval_below_feed_ttl_rejected():
    with pytest.raises(ConfigError, match="60"):
        Settings.from_env({**BASE, "POLL_INTERVAL_SECONDS": "30"})


def test_overrides_and_empty_strings():
    s = Settings.from_env({**BASE, "RETENTION_DAYS": "30", "REGION_ID": "", "POLL_INTERVAL_SECONDS": "60"})
    assert s.retention_days == 30 and s.region_id is None and s.poll_interval_seconds == 60


def test_default_user_agent_has_no_email():
    assert "@" not in Settings.from_env(BASE).user_agent


@pytest.mark.parametrize(
    ("name", "bad", "ok"),
    [
        ("RETENTION_DAYS", "2", "3"),
        ("MAX_RETRIES", "-1", "0"),
        ("STALE_AFTER_MINUTES", "0", "1"),
        ("INFO_REFRESH_HOURS", "0", "1"),
    ],
)
def test_int_lower_bounds(name, bad, ok):
    with pytest.raises(ConfigError, match=name):
        Settings.from_env({**BASE, name: bad})
    assert getattr(Settings.from_env({**BASE, name: ok}), name.lower()) == int(ok)


@pytest.mark.parametrize("bad", ["0", "-1.5", "nan"])
def test_http_timeout_must_be_positive(bad):
    with pytest.raises(ConfigError, match="HTTP_TIMEOUT_SECONDS"):
        Settings.from_env({**BASE, "HTTP_TIMEOUT_SECONDS": bad})


def test_non_numeric_int_rejected():
    with pytest.raises(ConfigError, match="RETENTION_DAYS must be an integer"):
        Settings.from_env({**BASE, "RETENTION_DAYS": "ninety"})


def test_non_numeric_float_rejected():
    with pytest.raises(ConfigError, match="HTTP_TIMEOUT_SECONDS must be a number"):
        Settings.from_env({**BASE, "HTTP_TIMEOUT_SECONDS": "soon"})


def test_float_override():
    s = Settings.from_env({**BASE, "HTTP_TIMEOUT_SECONDS": "2.5"})
    assert s.http_timeout_seconds == 2.5 and isinstance(s.http_timeout_seconds, float)


def test_rule_and_api_defaults():
    s = Settings.from_env(BASE)
    assert s.empty_after_minutes == 10
    assert s.full_after_minutes == 10
    assert s.drain_drop_bikes == 5
    assert s.drain_window_minutes == 30
    assert s.station_stale_minutes == 60
    assert s.close_after_clear_minutes == 10
    assert s.api_host == "127.0.0.1"
    assert s.api_port == 8000
    assert s.cors_origins == "http://localhost:5173"


def test_drain_window_below_poll_interval_rejected():
    with pytest.raises(ConfigError, match="DRAIN_WINDOW_MINUTES"):
        Settings.from_env({**BASE, "DRAIN_WINDOW_MINUTES": "4", "POLL_INTERVAL_SECONDS": "300"})


def test_drain_window_at_poll_interval_boundary_ok():
    s = Settings.from_env({**BASE, "DRAIN_WINDOW_MINUTES": "1", "POLL_INTERVAL_SECONDS": "60"})
    assert s.drain_window_minutes == 1


def test_drain_drop_bikes_must_be_positive():
    with pytest.raises(ConfigError, match="DRAIN_DROP_BIKES"):
        Settings.from_env({**BASE, "DRAIN_DROP_BIKES": "0"})


@pytest.mark.parametrize(
    ("name", "bad", "ok"),
    [
        ("EMPTY_AFTER_MINUTES", "0", "1"),
        ("FULL_AFTER_MINUTES", "0", "1"),
        ("STATION_STALE_MINUTES", "0", "1"),
        ("CLOSE_AFTER_CLEAR_MINUTES", "0", "1"),
    ],
)
def test_minute_fields_lower_bound(name, bad, ok):
    with pytest.raises(ConfigError, match=name):
        Settings.from_env({**BASE, name: bad})
    assert getattr(Settings.from_env({**BASE, name: ok}), name.lower()) == int(ok)


def test_cors_origins_is_raw_string():
    s = Settings.from_env({**BASE, "CORS_ORIGINS": "http://a.example,http://b.example"})
    assert s.cors_origins == "http://a.example,http://b.example"


def test_api_host_and_port_overrides():
    s = Settings.from_env({**BASE, "API_HOST": "0.0.0.0", "API_PORT": "9000"})
    assert s.api_host == "0.0.0.0" and s.api_port == 9000


def test_ws_max_clients_default_and_minimum():
    from opsconsole.config import ConfigError, Settings

    assert Settings.from_env({"DATABASE_URL": "x"}).ws_max_clients == 200
    assert Settings.from_env({"DATABASE_URL": "x", "WS_MAX_CLIENTS": "5"}).ws_max_clients == 5
    with pytest.raises(ConfigError, match="WS_MAX_CLIENTS"):
        Settings.from_env({"DATABASE_URL": "x", "WS_MAX_CLIENTS": "0"})


def test_admin_settings_defaults():
    s = Settings.from_env(BASE)
    assert s.admin_password_hash is None
    assert s.admin_token_secret is None
    assert s.admin_token_hours == 12


def test_admin_settings_overrides():
    secret = "s" * 32
    s = Settings.from_env(
        {
            **BASE,
            "ADMIN_PASSWORD_HASH": "scrypt$n=16384,r=8,p=1$YQ==$YQ==",
            "ADMIN_TOKEN_SECRET": secret,
            "ADMIN_TOKEN_HOURS": "6",
        }
    )
    assert s.admin_password_hash == "scrypt$n=16384,r=8,p=1$YQ==$YQ=="
    assert s.admin_token_secret == secret
    assert s.admin_token_hours == 6


def test_admin_token_secret_too_short_rejected():
    with pytest.raises(ConfigError, match="ADMIN_TOKEN_SECRET"):
        Settings.from_env({**BASE, "ADMIN_TOKEN_SECRET": "s" * 31})


def test_admin_token_secret_exactly_32_ok():
    s = Settings.from_env({**BASE, "ADMIN_TOKEN_SECRET": "s" * 32})
    assert s.admin_token_secret == "s" * 32


@pytest.mark.parametrize("bad", ["0", "169"])
def test_admin_token_hours_out_of_range_rejected(bad):
    with pytest.raises(ConfigError, match="ADMIN_TOKEN_HOURS"):
        Settings.from_env({**BASE, "ADMIN_TOKEN_HOURS": bad})


@pytest.mark.parametrize("ok", ["1", "168"])
def test_admin_token_hours_boundary_ok(ok):
    s = Settings.from_env({**BASE, "ADMIN_TOKEN_HOURS": ok})
    assert s.admin_token_hours == int(ok)


def test_rate_limit_defaults():
    s = Settings.from_env(BASE)
    assert s.rate_limit_per_minute == 120
    assert s.login_rate_limit_per_minute == 10


@pytest.mark.parametrize(
    ("name", "ok"),
    [("RATE_LIMIT_PER_MINUTE", "60"), ("LOGIN_RATE_LIMIT_PER_MINUTE", "5")],
)
def test_rate_limit_overrides(name, ok):
    s = Settings.from_env({**BASE, name: ok})
    assert getattr(s, name.lower()) == int(ok)


@pytest.mark.parametrize("name", ["RATE_LIMIT_PER_MINUTE", "LOGIN_RATE_LIMIT_PER_MINUTE"])
def test_rate_limit_lower_bound_rejected(name):
    with pytest.raises(ConfigError, match=name):
        Settings.from_env({**BASE, name: "0"})
