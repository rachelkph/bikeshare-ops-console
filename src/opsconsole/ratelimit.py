"""Per-IP token-bucket rate limiting for the public API.

``RateLimiter`` is a plain in-memory token bucket keyed by client IP. It
takes its own lock: uvicorn runs sync route handlers in a worker-thread
pool, so ``allow`` can be called concurrently with itself even though the
ASGI middleware that calls it runs on the event loop thread.

``client_ip`` picks the key. In production, uvicorn itself (started with
its default ``proxy_headers=True``, ``forwarded_allow_ips="127.0.0.1"`` --
see ``opsconsole.__main__``'s ``uvicorn.run`` call) already rewrites
``scope["client"]`` from ``X-Forwarded-For`` before this middleware ever
sees the request, because Caddy's reverse proxy connects from
127.0.0.1. So by the time ``client_ip`` runs, ``request.client.host`` is
already the real client address, not Caddy's -- the ``trusted_proxies``
check below never actually matches in that deployment, and this
function's own ``X-Forwarded-For`` handling is dead code there. It's kept
(a) so unit tests can exercise the trust decision directly without
spinning up uvicorn, and (b) as the correct behavior if this app is ever
run behind a proxy without uvicorn's own header handling enabled. Either
way, the header is trusted only from a peer in ``trusted_proxies`` --
anyone else could forge it to dodge the limit or frame another IP.

``RateLimitMiddleware`` is a plain ASGI middleware (not Starlette's
``BaseHTTPMiddleware``, which buffers the whole response body and
complicates background tasks) that applies a general per-IP limit to
every ``/api/*`` HTTP request, plus a stricter limit on top of that for
``/api/admin/login``. WebSocket scopes pass straight through -- the
WebSocket endpoint already enforces its own client cap.
"""

from __future__ import annotations

import json
import math
import threading
import time
from collections.abc import Awaitable, Callable
from typing import Any

from starlette.requests import Request

#: How long a key may sit idle before its bucket is dropped, bounding
#: memory use under a stream of distinct (or spoofed) source IPs.
_IDLE_EVICT_SECONDS = 600
#: How often ``allow`` sweeps for idle buckets. A fixed cadence (rather
#: than every call) keeps the sweep's cost off the common path.
_SWEEP_INTERVAL_SECONDS = 60

DEFAULT_TRUSTED_PROXIES: tuple[str, ...] = ("127.0.0.1", "::1")

Scope = dict[str, Any]
Receive = Callable[[], Awaitable[dict[str, Any]]]
Send = Callable[[dict[str, Any]], Awaitable[None]]
ASGIApp = Callable[[Scope, Receive, Send], Awaitable[None]]


class RateLimiter:
    """A token bucket per key: capacity ``per_minute``, refilling at
    ``per_minute / 60`` tokens/second.

    ``clock`` defaults to ``time.monotonic`` (immune to wall-clock
    jumps); tests inject a fake clock to exercise refill deterministically.
    """

    def __init__(self, per_minute: int, *, clock: Callable[[], float] = time.monotonic) -> None:
        self._capacity = float(per_minute)
        self._rate = per_minute / 60.0  # tokens per second
        self._clock = clock
        self._lock = threading.Lock()
        self._buckets: dict[str, tuple[float, float]] = {}  # key -> (tokens, last_update)
        self._last_sweep = clock()

    def allow(self, key: str) -> bool:
        """Consume one token for ``key`` and return True, if one is available."""
        with self._lock:
            now = self._clock()
            self._evict_idle(now)
            tokens = self._tokens_now(key, now)
            if tokens < 1.0:
                self._buckets[key] = (tokens, now)
                return False
            self._buckets[key] = (tokens - 1.0, now)
            return True

    def retry_after(self, key: str) -> int:
        """Whole seconds until ``key`` next has a token available (at least 1).

        Read-only: does not consume a token or otherwise change state.
        Meant to be called right after ``allow`` returned False for ``key``.
        """
        with self._lock:
            now = self._clock()
            tokens = self._tokens_now(key, now)
            missing = max(0.0, 1.0 - tokens)
            return max(1, math.ceil(missing / self._rate))

    def _tokens_now(self, key: str, now: float) -> float:
        tokens, last_update = self._buckets.get(key, (self._capacity, now))
        elapsed = max(0.0, now - last_update)
        return min(self._capacity, tokens + elapsed * self._rate)

    def _evict_idle(self, now: float) -> None:
        if now - self._last_sweep < _SWEEP_INTERVAL_SECONDS:
            return
        self._last_sweep = now
        cutoff = now - _IDLE_EVICT_SECONDS
        idle = [key for key, (_, last_update) in self._buckets.items() if last_update < cutoff]
        for key in idle:
            del self._buckets[key]


def client_ip(
    request: Request, trusted_proxies: tuple[str, ...] = DEFAULT_TRUSTED_PROXIES
) -> str:
    """The request's real client IP.

    Trusts ``X-Forwarded-For``'s first hop only when the direct peer is
    in ``trusted_proxies``. Otherwise -- or if the header is missing, or
    empty/garbage once stripped -- falls back to the direct peer address.
    """
    peer = request.client.host if request.client is not None else ""
    if peer in trusted_proxies:
        forwarded = request.headers.get("x-forwarded-for", "")
        first_hop = forwarded.split(",", 1)[0].strip()
        if first_hop:
            return first_hop
    return peer


class RateLimitMiddleware:
    """Enforces ``general`` on every ``/api/*`` HTTP request, and ``login``
    additionally on ``login_path``. Non-HTTP scopes (WebSocket) pass through.
    """

    def __init__(
        self,
        app: ASGIApp,
        *,
        general: RateLimiter,
        login: RateLimiter,
        login_path: str = "/api/admin/login",
        trusted_proxies: tuple[str, ...] = DEFAULT_TRUSTED_PROXIES,
    ) -> None:
        self.app = app
        self.general = general
        self.login = login
        self.login_path = login_path
        self.trusted_proxies = trusted_proxies

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not scope["path"].startswith("/api/"):
            await self.app(scope, receive, send)
            return

        ip = client_ip(Request(scope), self.trusted_proxies)

        limited_by: RateLimiter | None = None
        if not self.general.allow(ip):
            limited_by = self.general
        elif scope["path"] == self.login_path and not self.login.allow(ip):
            limited_by = self.login

        if limited_by is not None:
            await _send_too_many_requests(send, limited_by.retry_after(ip))
            return

        await self.app(scope, receive, send)


async def _send_too_many_requests(send: Send, retry_after: int) -> None:
    body = json.dumps({"detail": "Too many requests — slow down"}).encode("utf-8")
    headers = [
        (b"content-type", b"application/json"),
        (b"content-length", str(len(body)).encode("ascii")),
        (b"retry-after", str(retry_after).encode("ascii")),
    ]
    await send({"type": "http.response.start", "status": 429, "headers": headers})
    await send({"type": "http.response.body", "body": body})
