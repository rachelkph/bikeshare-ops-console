from datetime import UTC, datetime, timedelta

from opsconsole.auth import hash_password, issue_token, verify_password, verify_token

T0 = datetime(2026, 11, 29, 12, 0, tzinfo=UTC)


def test_hash_and_verify():
    h = hash_password("correct horse")
    assert verify_password("correct horse", h)
    assert not verify_password("wrong", h)


def test_hashes_are_salted():
    assert hash_password("x") != hash_password("x")


def test_verify_rejects_malformed():
    assert not verify_password("x", "garbage")


def test_verify_rejects_wrong_scheme():
    h = hash_password("x")
    bogus = "plain$" + h.split("$", 1)[1]
    assert not verify_password("x", bogus)


def test_verify_rejects_non_numeric_params():
    assert not verify_password("x", "scrypt$n=nope,r=8,p=1$YQ==$YQ==")


def test_token_roundtrip_and_expiry():
    tok, exp = issue_token("s" * 32, now=T0, ttl_hours=12)
    assert exp == T0 + timedelta(hours=12)
    assert verify_token("s" * 32, tok, now=T0 + timedelta(hours=11))
    assert not verify_token("s" * 32, tok, now=T0 + timedelta(hours=13))


def test_token_rejects_tamper_and_wrong_secret():
    tok, _ = issue_token("s" * 32, now=T0, ttl_hours=12)
    expiry, sig = tok.split(".", 1)
    tampered_char = "0" if sig[0] != "0" else "1"
    tampered = f"{expiry}.{tampered_char}{sig[1:]}"
    assert not verify_token("s" * 32, tampered, now=T0 + timedelta(hours=1))
    assert not verify_token("t" * 32, tok, now=T0 + timedelta(hours=1))


def test_verify_token_rejects_malformed():
    assert not verify_token("s" * 32, "garbage", now=T0)
    assert not verify_token("s" * 32, "notanumber.abcd", now=T0)
