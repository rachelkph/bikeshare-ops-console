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
