import logging

import httpx
import pytest

from opsconsole.config import Settings
from opsconsole.feed import FetchError, fetch_json, make_client


def test_retries_then_succeeds():
    calls, sleeps = [], []

    def handler(req):
        calls.append(req)
        return httpx.Response(503) if len(calls) == 1 else httpx.Response(200, json={"ok": 1})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    assert fetch_json(client, "https://x/f.json", max_retries=3, sleep=sleeps.append) == {"ok": 1}
    assert len(calls) == 2 and sleeps == [1.0]


def test_gives_up_after_max_retries():
    client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(500)))
    with pytest.raises(FetchError):
        fetch_json(client, "https://x", max_retries=2, sleep=lambda s: None)


def test_no_retry_on_404():
    calls = []
    client = httpx.Client(transport=httpx.MockTransport(lambda r: calls.append(r) or httpx.Response(404)))
    with pytest.raises(FetchError):
        fetch_json(client, "https://x", max_retries=3, sleep=lambda s: None)
    assert len(calls) == 1


def test_invalid_json_raises():
    client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, text="<html>")))
    with pytest.raises(FetchError):
        fetch_json(client, "https://x", max_retries=0)


def test_client_sends_user_agent():
    s = Settings.from_env({"DATABASE_URL": "postgresql://x"})
    assert make_client(s).headers["User-Agent"] == s.user_agent


def test_backoff_sleep_sequence_is_1_2_4():
    sleeps = []
    client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(500)))
    with pytest.raises(FetchError):
        fetch_json(client, "https://x", max_retries=3, sleep=sleeps.append)
    assert sleeps == [1.0, 2.0, 4.0]


def test_retries_on_connection_error_then_succeeds():
    calls = []

    def handler(req):
        calls.append(req)
        if len(calls) == 1:
            raise httpx.ConnectError("boom")
        return httpx.Response(200, json={"ok": 1})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    assert fetch_json(client, "https://x", max_retries=1, sleep=lambda s: None) == {"ok": 1}
    assert len(calls) == 2


def test_retries_on_timeout_then_succeeds():
    calls = []

    def handler(req):
        calls.append(req)
        if len(calls) == 1:
            raise httpx.ReadTimeout("boom")
        return httpx.Response(200, json={"ok": 1})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    assert fetch_json(client, "https://x", max_retries=1, sleep=lambda s: None) == {"ok": 1}
    assert len(calls) == 2


def test_retries_on_429():
    calls = []

    def handler(req):
        calls.append(req)
        return httpx.Response(429) if len(calls) == 1 else httpx.Response(200, json={"ok": 1})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    assert fetch_json(client, "https://x", max_retries=1, sleep=lambda s: None) == {"ok": 1}
    assert len(calls) == 2


def test_non_dict_json_raises_fetch_error():
    client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, json=[1, 2, 3])))
    with pytest.raises(FetchError):
        fetch_json(client, "https://x", max_retries=0)


def test_fetch_error_message_includes_url_and_status():
    client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(404)))
    with pytest.raises(FetchError, match="https://x/thing.json") as exc_info:
        fetch_json(client, "https://x/thing.json", max_retries=0)
    assert "404" in str(exc_info.value)


def test_fetch_error_chains_original_exception():
    client = httpx.Client(
        transport=httpx.MockTransport(lambda r: (_ for _ in ()).throw(httpx.ConnectError("boom")))
    )
    with pytest.raises(FetchError) as exc_info:
        fetch_json(client, "https://x", max_retries=0, sleep=lambda s: None)
    assert isinstance(exc_info.value.__cause__, httpx.ConnectError)


def test_logs_warning_on_retry(caplog):
    client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(503)))
    with caplog.at_level(logging.WARNING, logger="opsconsole.feed"), pytest.raises(FetchError):
        fetch_json(client, "https://x/f.json", max_retries=1, sleep=lambda s: None)
    assert any("https://x/f.json" in record.message for record in caplog.records)
    assert all(record.levelno == logging.WARNING for record in caplog.records)
