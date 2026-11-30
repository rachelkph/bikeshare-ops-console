"""Runtime configuration loaded from environment variables.

See docs/data-notes.md for the feed facts (ttl, etc.) that justify the
validation rules below.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass, fields

FEED_TTL_SECONDS = 60


class ConfigError(Exception):
    """Raised when environment configuration is missing or invalid."""


@dataclass(frozen=True)
class Settings:
    database_url: str
    poll_interval_seconds: int = 300
    retention_days: int = 90
    region_id: str | None = None
    status_url: str = "https://gbfs.citibikenyc.com/gbfs/en/station_status.json"
    info_url: str = "https://gbfs.citibikenyc.com/gbfs/en/station_information.json"
    user_agent: str = (
        "bikeshare-ops-console/0.1 (+https://github.com/rachelkph/bikeshare-ops-console)"
    )
    http_timeout_seconds: float = 20.0
    max_retries: int = 3
    info_refresh_hours: int = 24
    stale_after_minutes: int = 15
    heartbeat_url: str | None = None
    empty_after_minutes: int = 10
    full_after_minutes: int = 10
    drain_drop_bikes: int = 5
    drain_window_minutes: int = 30
    station_stale_minutes: int = 60
    close_after_clear_minutes: int = 10
    api_host: str = "127.0.0.1"
    api_port: int = 8000
    cors_origins: str = "http://localhost:5173"
    ws_max_clients: int = 200
    admin_password_hash: str | None = None
    admin_token_secret: str | None = None
    admin_token_hours: int = 12
    rate_limit_per_minute: int = 120
    login_rate_limit_per_minute: int = 10

    @classmethod
    def from_env(cls, env: Mapping[str, str] = os.environ) -> Settings:
        def get(name: str) -> str | None:
            value = env.get(name.upper())
            if value is None or value == "":
                return None
            return value

        database_url = get("database_url")
        if database_url is None:
            raise ConfigError("DATABASE_URL is required but not set")

        int_fields = {
            "poll_interval_seconds",
            "retention_days",
            "max_retries",
            "info_refresh_hours",
            "stale_after_minutes",
            "empty_after_minutes",
            "full_after_minutes",
            "drain_drop_bikes",
            "drain_window_minutes",
            "station_stale_minutes",
            "close_after_clear_minutes",
            "api_port",
            "ws_max_clients",
            "admin_token_hours",
            "rate_limit_per_minute",
            "login_rate_limit_per_minute",
        }
        float_fields = {"http_timeout_seconds"}

        defaults = {f.name: f.default for f in fields(cls)}
        kwargs: dict[str, object] = {"database_url": database_url}

        for name in (
            "poll_interval_seconds",
            "retention_days",
            "region_id",
            "status_url",
            "info_url",
            "user_agent",
            "http_timeout_seconds",
            "max_retries",
            "info_refresh_hours",
            "stale_after_minutes",
            "heartbeat_url",
            "empty_after_minutes",
            "full_after_minutes",
            "drain_drop_bikes",
            "drain_window_minutes",
            "station_stale_minutes",
            "close_after_clear_minutes",
            "api_host",
            "api_port",
            "cors_origins",
            "ws_max_clients",
            "admin_password_hash",
            "admin_token_secret",
            "admin_token_hours",
            "rate_limit_per_minute",
            "login_rate_limit_per_minute",
        ):
            raw = get(name)
            if raw is None:
                kwargs[name] = defaults[name]
                continue
            if name in int_fields:
                try:
                    kwargs[name] = int(raw)
                except ValueError:
                    raise ConfigError(f"{name.upper()} must be an integer, got {raw!r}") from None
            elif name in float_fields:
                try:
                    kwargs[name] = float(raw)
                except ValueError:
                    raise ConfigError(f"{name.upper()} must be a number, got {raw!r}") from None
            else:
                kwargs[name] = raw

        poll_interval = kwargs["poll_interval_seconds"]
        if poll_interval < FEED_TTL_SECONDS:
            raise ConfigError(
                f"POLL_INTERVAL_SECONDS must be at least {FEED_TTL_SECONDS} "
                f"(the feed's ttl); got {poll_interval}"
            )

        # Lower bounds. retention_days >= 3 keeps the retention window
        # wider than maintenance's 48-hour re-roll window plus a day.
        minimums: dict[str, int] = {
            "retention_days": 3,
            "max_retries": 0,
            "stale_after_minutes": 1,
            "info_refresh_hours": 1,
            "empty_after_minutes": 1,
            "full_after_minutes": 1,
            "drain_drop_bikes": 1,
            "drain_window_minutes": 1,
            "station_stale_minutes": 1,
            "close_after_clear_minutes": 1,
            "ws_max_clients": 1,
            "rate_limit_per_minute": 1,
            "login_rate_limit_per_minute": 1,
        }
        for name, minimum in minimums.items():
            value = kwargs[name]
            if value < minimum:  # type: ignore[operator]
                raise ConfigError(f"{name.upper()} must be at least {minimum}; got {value}")

        admin_token_secret = kwargs["admin_token_secret"]
        if admin_token_secret is not None and len(admin_token_secret) < 32:
            raise ConfigError(
                "ADMIN_TOKEN_SECRET must be at least 32 characters; "
                f"got {len(admin_token_secret)}"
            )

        admin_token_hours = kwargs["admin_token_hours"]
        if not 1 <= admin_token_hours <= 168:  # type: ignore[operator]
            raise ConfigError(
                f"ADMIN_TOKEN_HOURS must be between 1 and 168; got {admin_token_hours}"
            )

        timeout = kwargs["http_timeout_seconds"]
        if not timeout > 0:  # type: ignore[operator]  # also rejects NaN
            raise ConfigError(f"HTTP_TIMEOUT_SECONDS must be greater than 0; got {timeout}")

        drain_window_seconds = kwargs["drain_window_minutes"] * 60  # type: ignore[operator]
        if drain_window_seconds < poll_interval:
            raise ConfigError(
                "DRAIN_WINDOW_MINUTES must cover at least one poll interval "
                f"(POLL_INTERVAL_SECONDS={poll_interval}); "
                f"got DRAIN_WINDOW_MINUTES={kwargs['drain_window_minutes']}"
            )

        return cls(**kwargs)  # type: ignore[arg-type]
