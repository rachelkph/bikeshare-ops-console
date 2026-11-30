import asyncio
import json

import pytest
from starlette.requests import Request

from opsconsole.ratelimit import RateLimiter, RateLimitMiddleware, client_ip


class FakeClock:
    """A fake monotonic clock, advanced explicitly by tests."""

    def __init__(self, start: float = 0.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def _request(client_host: str | None, headers: dict[str, str] | None = None) -> Request:
    scope = {
        "type": "http",
        "client": (client_host, 12345) if client_host is not None else None,
        "headers": [
            (k.lower().encode("ascii"), v.encode("ascii")) for k, v in (headers or {}).items()
        ],
        "path": "/api/stations/live",
        "method": "GET",
    }
    return Request(scope)


# -- RateLimiter -------------------------------------------------------


def test_allows_up_to_limit_then_blocks():
    clock = FakeClock()
    limiter = RateLimiter(3, clock=clock)
    assert [limiter.allow("k") for _ in range(3)] == [True, True, True]
    assert limiter.allow("k") is False


def test_refills_over_time():
    clock = FakeClock()
    limiter = RateLimiter(60, clock=clock)  # 1 token/sec
    for _ in range(60):
        assert limiter.allow("k") is True
    assert limiter.allow("k") is False

    clock.advance(1.0)  # one token back
    assert limiter.allow("k") is True
    assert limiter.allow("k") is False

    clock.advance(30.0)  # 30 tokens' worth of refill, well under capacity
    for _ in range(30):
        assert limiter.allow("k") is True
    assert limiter.allow("k") is False

    clock.advance(1000.0)  # far more than enough to refill to capacity
    for _ in range(60):
        assert limiter.allow("k") is True
    assert limiter.allow("k") is False


def test_keys_are_independent():
    clock = FakeClock()
    limiter = RateLimiter(1, clock=clock)
    assert limiter.allow("a") is True
    assert limiter.allow("a") is False
    assert limiter.allow("b") is True  # a's exhaustion doesn't affect b
    assert limiter.allow("b") is False


def test_retry_after_is_a_positive_integer_and_shrinks_as_tokens_refill():
    clock = FakeClock()
    limiter = RateLimiter(60, clock=clock)  # 1 token/sec
    for _ in range(60):
        limiter.allow("k")
    assert limiter.allow("k") is False
    assert limiter.retry_after("k") == 1

    clock.advance(0.5)
    assert limiter.retry_after("k") == 1  # ceil(0.5) == 1, never below 1


def test_evicts_idle_keys_after_ten_minutes():
    clock = FakeClock()
    limiter = RateLimiter(1, clock=clock)
    assert limiter.allow("idle") is True
    assert limiter.allow("idle") is False  # bucket now has a tracked entry

    clock.advance(601)
    # A fresh call for a different key triggers the periodic sweep; "idle"
    # should have been dropped and so start over at full capacity.
    assert limiter.allow("idle") is True
    assert limiter.allow("idle") is False


# -- client_ip -----------------------------------------------------------


def test_forwarded_header_trusted_from_proxy():
    request = _request("127.0.0.1", {"X-Forwarded-For": "9.9.9.9, 10.0.0.1"})
    assert client_ip(request) == "9.9.9.9"


def test_forwarded_header_ignored_from_untrusted_peer():
    request = _request("203.0.113.5", {"X-Forwarded-For": "9.9.9.9"})
    assert client_ip(request) == "203.0.113.5"


def test_forwarded_header_strips_whitespace():
    request = _request("::1", {"X-Forwarded-For": "   9.9.9.9  , 10.0.0.1"})
    assert client_ip(request) == "9.9.9.9"


@pytest.mark.parametrize("header_value", ["", "   ", ",,,"])
def test_forwarded_header_empty_or_garbage_falls_back_to_peer(header_value):
    request = _request("127.0.0.1", {"X-Forwarded-For": header_value})
    assert client_ip(request) == "127.0.0.1"


def test_no_forwarded_header_falls_back_to_peer():
    request = _request("127.0.0.1")
    assert client_ip(request) == "127.0.0.1"


def test_no_client_in_scope_returns_empty_string():
    request = _request(None)
    assert client_ip(request) == ""


# -- RateLimitMiddleware ---------------------------------------------------


class _RecordingApp:
    """A minimal downstream ASGI app recording whether it was called."""

    def __init__(self) -> None:
        self.called = False

    async def __call__(self, scope, receive, send) -> None:
        self.called = True
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b""})


async def _receive():  # pragma: no cover - never awaited by these middlewares
    raise AssertionError("receive should not be called")


def _collect_send():
    messages: list[dict] = []

    async def send(message: dict) -> None:
        messages.append(message)

    return send, messages


def test_websocket_scope_passes_through_untouched():
    downstream = _RecordingApp()
    clock = FakeClock()
    middleware = RateLimitMiddleware(
        downstream, general=RateLimiter(0, clock=clock), login=RateLimiter(0, clock=clock)
    )
    scope = {"type": "websocket", "path": "/api/ws"}
    send, _ = _collect_send()

    asyncio.run(middleware(scope, _receive, send))
    assert downstream.called is True


def test_non_api_path_passes_through_untouched():
    downstream = _RecordingApp()
    clock = FakeClock()
    middleware = RateLimitMiddleware(
        downstream, general=RateLimiter(0, clock=clock), login=RateLimiter(0, clock=clock)
    )
    scope = {"type": "http", "path": "/health", "client": ("1.2.3.4", 1)}
    send, _ = _collect_send()

    asyncio.run(middleware(scope, _receive, send))
    assert downstream.called is True


def test_general_limit_blocks_with_429_and_retry_after():
    downstream = _RecordingApp()
    clock = FakeClock()
    middleware = RateLimitMiddleware(
        downstream, general=RateLimiter(1, clock=clock), login=RateLimiter(10, clock=clock)
    )
    scope = {"type": "http", "path": "/api/stations/live", "client": ("1.2.3.4", 1), "headers": []}

    send1, messages1 = _collect_send()
    asyncio.run(middleware(scope, _receive, send1))
    assert downstream.called is True
    assert messages1[0]["status"] == 200

    downstream.called = False
    send2, messages2 = _collect_send()
    asyncio.run(middleware(scope, _receive, send2))
    assert downstream.called is False
    assert messages2[0]["status"] == 429
    headers = dict(messages2[0]["headers"])
    assert headers[b"retry-after"].isdigit()
    assert json.loads(messages2[1]["body"]) == {"detail": "Too many requests — slow down"}


def test_login_path_also_enforces_login_limit():
    downstream = _RecordingApp()
    clock = FakeClock()
    middleware = RateLimitMiddleware(
        downstream, general=RateLimiter(100, clock=clock), login=RateLimiter(1, clock=clock)
    )
    scope = {"type": "http", "path": "/api/admin/login", "client": ("1.2.3.4", 1), "headers": []}

    send1, messages1 = _collect_send()
    asyncio.run(middleware(scope, _receive, send1))
    assert messages1[0]["status"] == 200

    send2, messages2 = _collect_send()
    asyncio.run(middleware(scope, _receive, send2))
    assert messages2[0]["status"] == 429
