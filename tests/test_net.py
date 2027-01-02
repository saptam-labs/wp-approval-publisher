"""The HTTP path: the key never rides in the URL, a timeout retries once, and
the failure names the stage instead of saying "urlopen error"."""

import io
import socket

import pytest

from publisher import drafter, net


class Resp:
    def __init__(self, body: bytes = b"{}"):
        self.body = body
        self.headers = {}

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self, *a):
        return self.body


def test_the_api_key_travels_in_a_header_not_the_url(monkeypatch):
    seen = {}

    def fake_request(url, data=None, headers=None, method=None, timeout=None, max_bytes=0):
        seen["url"] = url
        seen["headers"] = headers or {}
        return b'{"candidates":[{"content":{"parts":[{"text":"ok"}]}}]}'

    monkeypatch.setattr(net, "request", fake_request)
    client = drafter.GeminiClient("SECRET-KEY")
    assert client.complete("sys", ["hi"]) == "ok"
    assert "SECRET-KEY" not in seen["url"]
    assert "key=" not in seen["url"]
    assert seen["headers"].get("x-goog-api-key") == "SECRET-KEY"


def test_a_timeout_is_retried_once_then_named(monkeypatch):
    calls = []

    def slow(*a, **k):
        calls.append(1)
        raise socket.timeout("timed out")

    monkeypatch.setattr("urllib.request.urlopen", slow)
    with pytest.raises(net.NetError) as caught:
        net.request("https://example.test/x")
    assert len(calls) == 2
    assert "did not reply within" in str(caught.value)


def test_a_reset_is_retried_once_and_then_succeeds(monkeypatch):
    calls = []

    def flaky(*a, **k):
        calls.append(1)
        if len(calls) == 1:
            raise ConnectionResetError("reset by peer")
        return Resp(b'{"ok":true}')

    monkeypatch.setattr("urllib.request.urlopen", flaky)
    assert net.request("https://example.test/x") == b'{"ok":true}'
    assert len(calls) == 2


def test_an_unresolvable_host_is_named(monkeypatch):
    def nowhere(*a, **k):
        raise socket.gaierror(-2, "Name or service not known")

    monkeypatch.setattr("urllib.request.urlopen", nowhere)
    with pytest.raises(net.NetError) as caught:
        net.request("https://nowhere.invalid/x")
    assert "Could not resolve the host" in str(caught.value)
