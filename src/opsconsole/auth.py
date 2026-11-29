"""Admin password hashing and bearer-token signing for the protected API.

Importing this module has no side effects (no I/O, no clock reads), so
``hash_password`` can be imported by a one-off server script, e.g.::

    from opsconsole.auth import hash_password
    print(hash_password(sys.stdin.readline().rstrip("\\n")))

All comparisons here use ``hmac.compare_digest`` so a timing attack can't
narrow down a password or token. Nothing in this module logs its inputs.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import os
import re
from datetime import datetime, timedelta

_SIGNATURE_RE = re.compile(r"^[0-9a-f]{64}$")

_SCRYPT_N = 16384
_SCRYPT_R = 8
_SCRYPT_P = 1
# scrypt's working set is roughly 128 * n * r bytes (~16 MiB here); set
# maxmem well above that so it still works on a 1 GB server.
_SCRYPT_MAXMEM = 64 * 1024 * 1024
_SALT_BYTES = 16
_KEY_BYTES = 32


def hash_password(password: str) -> str:
    """Hash ``password`` with scrypt, returning a self-describing stored form.

    Format: ``"scrypt$n=16384,r=8,p=1$<salt_b64>$<hash_b64>"``. Each call
    uses a fresh random 16-byte salt, so hashing the same password twice
    gives different output.
    """
    salt = os.urandom(_SALT_BYTES)
    key = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=_SCRYPT_N,
        r=_SCRYPT_R,
        p=_SCRYPT_P,
        maxmem=_SCRYPT_MAXMEM,
        dklen=_KEY_BYTES,
    )
    salt_b64 = base64.b64encode(salt).decode("ascii")
    key_b64 = base64.b64encode(key).decode("ascii")
    return f"scrypt$n={_SCRYPT_N},r={_SCRYPT_R},p={_SCRYPT_P}${salt_b64}${key_b64}"


def verify_password(password: str, stored: str) -> bool:
    """Constant-time check of ``password`` against a ``hash_password`` value.

    Returns False (never raises) for a malformed ``stored`` value.
    """
    try:
        scheme, params, salt_b64, key_b64 = stored.split("$")
        if scheme != "scrypt":
            return False
        parts = dict(p.split("=", 1) for p in params.split(","))
        n, r, p = int(parts["n"]), int(parts["r"]), int(parts["p"])
        salt = base64.b64decode(salt_b64, validate=True)
        expected = base64.b64decode(key_b64, validate=True)
    except (ValueError, KeyError, binascii.Error):
        return False

    try:
        candidate = hashlib.scrypt(
            password.encode("utf-8"),
            salt=salt,
            n=n,
            r=r,
            p=p,
            maxmem=_SCRYPT_MAXMEM,
            dklen=len(expected),
        )
    except ValueError:
        return False
    return hmac.compare_digest(candidate, expected)


def issue_token(secret: str, *, now: datetime, ttl_hours: int) -> tuple[str, datetime]:
    """Issue a signed admin token good until ``now + ttl_hours``.

    Token format: ``"<expiry_unix>.<hex_hmac_sha256(secret, expiry_unix)>"``.
    Returns the token and its expiry datetime.
    """
    expires_at = now + timedelta(hours=ttl_hours)
    expiry_unix = str(int(expires_at.timestamp()))
    signature = hmac.new(
        secret.encode("utf-8"), expiry_unix.encode("ascii"), hashlib.sha256
    ).hexdigest()
    return f"{expiry_unix}.{signature}", expires_at


def verify_token(secret: str, token: str, *, now: datetime) -> bool:
    """Constant-time check that ``token`` is unexpired and signed with ``secret``.

    Returns False (never raises) for an expired, malformed, or
    wrong-signature token. Both parts are validated as plain ASCII before
    any encoding or ``hmac`` call: Starlette decodes headers as latin-1, so
    a non-ASCII ``Authorization`` header value (e.g. raw byte 0xe9) must be
    rejected here rather than raising ``UnicodeEncodeError`` (from
    ``.encode("ascii")`` on a non-ASCII expiry) or ``TypeError`` (from
    ``hmac.compare_digest`` on a non-ASCII signature).
    """
    try:
        expiry_unix, signature = token.split(".", 1)
    except ValueError:
        return False
    if not (expiry_unix.isascii() and expiry_unix.isdigit()):
        return False
    if not (signature.isascii() and _SIGNATURE_RE.fullmatch(signature)):
        return False
    expiry_ts = int(expiry_unix)
    expected_signature = hmac.new(
        secret.encode("utf-8"), expiry_unix.encode("ascii"), hashlib.sha256
    ).hexdigest()
    if not hmac.compare_digest(signature, expected_signature):
        return False
    return now.timestamp() < expiry_ts
