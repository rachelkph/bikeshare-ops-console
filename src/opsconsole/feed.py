"""Parsing for GBFS 1.1 station_status and station_information feed payloads.

Pure functions: no network and no database access. Each parser validates the
common GBFS envelope (top-level ``last_updated`` and ``data.stations``) and
converts each station's fields into a typed dataclass, skipping stations
that are missing required fields and keeping the last occurrence of any
duplicate ``station_id``.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime

import httpx

from opsconsole.config import Settings

# GBFS feeds occasionally report a station's last_reported timestamp as 0 or
# some other epoch-adjacent value when the station has never actually
# reported. Anything before this cutoff is treated as "not reported".
LAST_REPORTED_CUTOFF = datetime(2020, 1, 1, tzinfo=UTC)

logger = logging.getLogger(__name__)


class FeedShapeError(ValueError):
    """Raised when a feed payload is missing a required top-level field."""


@dataclass(frozen=True)
class StationStatus:
    station_id: str
    legacy_id: str | None
    bikes: int
    ebikes: int | None
    docks: int
    bikes_disabled: int | None
    docks_disabled: int | None
    is_installed: bool | None
    is_renting: bool | None
    is_returning: bool | None
    last_reported: datetime | None


@dataclass(frozen=True)
class FeedStatus:
    last_updated: datetime
    ttl: int | None
    version: str | None
    stations: list[StationStatus]
    skipped: int
    duplicates: int


@dataclass(frozen=True)
class StationInfo:
    station_id: str
    legacy_id: str | None
    name: str | None
    short_name: str | None
    lat: float | None
    lon: float | None
    capacity: int | None
    region_id: str | None


@dataclass(frozen=True)
class FeedInfo:
    last_updated: datetime
    stations: list[StationInfo]
    skipped: int


def _epoch_to_datetime(value: object) -> datetime:
    return datetime.fromtimestamp(int(value), UTC)  # type: ignore[arg-type]


def _parse_envelope(payload: Mapping) -> tuple[datetime, list]:
    """Validate the common GBFS envelope, returning (last_updated, raw stations)."""
    last_updated_raw = payload.get("last_updated")
    if last_updated_raw is None:
        raise FeedShapeError("payload is missing 'last_updated'")

    data = payload.get("data")
    if not isinstance(data, Mapping):
        raise FeedShapeError("payload is missing 'data'")

    stations = data.get("stations")
    if not isinstance(stations, list):
        raise FeedShapeError("payload is missing 'data.stations'")

    return _epoch_to_datetime(last_updated_raw), stations


def _to_bool(value: object) -> bool | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    return bool(value)


def _to_optional_int(value: object) -> int | None:
    if value is None:
        return None
    try:
        return int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


def _to_optional_float(value: object) -> float | None:
    if value is None:
        return None
    try:
        return float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


def _parse_last_reported(value: object) -> datetime | None:
    if value is None:
        return None
    try:
        reported = _epoch_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if reported < LAST_REPORTED_CUTOFF:
        return None
    return reported


def parse_status(payload: Mapping) -> FeedStatus:
    last_updated, raw_stations = _parse_envelope(payload)

    ttl_raw = payload.get("ttl")
    ttl = None if ttl_raw is None else int(ttl_raw)
    version = payload.get("version")

    by_id: dict[str, StationStatus] = {}
    skipped = 0
    duplicates = 0

    for raw in raw_stations:
        if not isinstance(raw, Mapping):
            skipped += 1
            continue

        station_id = raw.get("station_id")
        bikes_raw = raw.get("num_bikes_available")
        docks_raw = raw.get("num_docks_available")
        if station_id is None or bikes_raw is None or docks_raw is None:
            skipped += 1
            continue

        try:
            bikes = int(bikes_raw)
            docks = int(docks_raw)
        except (TypeError, ValueError):
            skipped += 1
            continue

        station = StationStatus(
            station_id=station_id,
            legacy_id=raw.get("legacy_id"),
            bikes=bikes,
            ebikes=_to_optional_int(raw.get("num_ebikes_available")),
            docks=docks,
            bikes_disabled=_to_optional_int(raw.get("num_bikes_disabled")),
            docks_disabled=_to_optional_int(raw.get("num_docks_disabled")),
            is_installed=_to_bool(raw.get("is_installed")),
            is_renting=_to_bool(raw.get("is_renting")),
            is_returning=_to_bool(raw.get("is_returning")),
            last_reported=_parse_last_reported(raw.get("last_reported")),
        )

        if station_id in by_id:
            duplicates += 1
        by_id[station_id] = station

    return FeedStatus(
        last_updated=last_updated,
        ttl=ttl,
        version=version,
        stations=list(by_id.values()),
        skipped=skipped,
        duplicates=duplicates,
    )


def parse_info(payload: Mapping) -> FeedInfo:
    last_updated, raw_stations = _parse_envelope(payload)

    by_id: dict[str, StationInfo] = {}
    skipped = 0

    for raw in raw_stations:
        if not isinstance(raw, Mapping):
            skipped += 1
            continue

        station_id = raw.get("station_id")
        if station_id is None:
            skipped += 1
            continue

        by_id[station_id] = StationInfo(
            station_id=station_id,
            legacy_id=raw.get("legacy_id"),
            name=raw.get("name"),
            short_name=raw.get("short_name"),
            lat=_to_optional_float(raw.get("lat")),
            lon=_to_optional_float(raw.get("lon")),
            capacity=_to_optional_int(raw.get("capacity")),
            region_id=raw.get("region_id"),
        )

    return FeedInfo(last_updated=last_updated, stations=list(by_id.values()), skipped=skipped)


class FetchError(Exception):
    """Raised when a feed URL cannot be fetched and parsed as a JSON object."""


def make_client(
    settings: Settings, *, transport: httpx.BaseTransport | None = None
) -> httpx.Client:
    """Build an httpx.Client configured with the poller's User-Agent and timeout.

    ``transport`` is for tests (e.g. ``httpx.MockTransport``); production
    code leaves it as None.
    """
    return httpx.Client(
        headers={"User-Agent": settings.user_agent},
        timeout=settings.http_timeout_seconds,
        transport=transport,
    )


def _is_retryable_status(status_code: int) -> bool:
    return status_code == 429 or status_code >= 500


def fetch_json(
    client: httpx.Client,
    url: str,
    *,
    max_retries: int,
    backoff_base: float = 1.0,
    sleep: Callable[[float], None] = time.sleep,
) -> dict:
    """Fetch ``url`` and return its body parsed as a JSON object.

    Retries on connection errors, timeouts, HTTP 429, and HTTP 5xx responses,
    sleeping ``backoff_base * 2**attempt`` seconds between attempts (so 1, 2,
    4 seconds for the default ``backoff_base`` of 1.0). Other 4xx responses
    and invalid or non-object JSON bodies raise ``FetchError`` immediately,
    without retrying. Total attempts made is ``max_retries + 1``.
    """
    last_exc: Exception | None = None
    last_status: int | None = None

    for attempt in range(max_retries + 1):
        try:
            response = client.get(url)
        except httpx.TransportError as exc:
            last_exc, last_status = exc, None
        else:
            if response.status_code == 200:
                try:
                    data = response.json()
                except ValueError as exc:
                    raise FetchError(f"invalid JSON from {url}: {exc}") from exc
                if not isinstance(data, dict):
                    raise FetchError(
                        f"expected a JSON object from {url}, got {type(data).__name__}"
                    )
                return data

            if not _is_retryable_status(response.status_code):
                raise FetchError(f"{url} returned HTTP {response.status_code}")

            last_exc, last_status = None, response.status_code

        if attempt < max_retries:
            sleep_seconds = backoff_base * 2**attempt
            reason = (
                f"HTTP {last_status}"
                if last_status is not None
                else f"{type(last_exc).__name__}: {last_exc}"
            )
            logger.warning(
                "retry %d/%d for %s: %s; sleeping %.1fs",
                attempt + 1,
                max_retries,
                url,
                reason,
                sleep_seconds,
            )
            sleep(sleep_seconds)

    if last_status is not None:
        raise FetchError(
            f"giving up on {url} after {max_retries + 1} attempts; last status HTTP {last_status}"
        )
    raise FetchError(
        f"giving up on {url} after {max_retries + 1} attempts; "
        f"last error {type(last_exc).__name__}: {last_exc}"
    ) from last_exc
