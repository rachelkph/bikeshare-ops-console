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
