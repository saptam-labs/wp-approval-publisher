"""One HTTP path for the whole bot.

Mobile-sized limits, one retry, and an error that says which stage failed
instead of a bare "urlopen error". Credentials go in a header, never in the
URL, so they cannot end up in a log line or an exception message.
"""

from __future__ import annotations

import socket
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request

CONNECT_SECONDS = 15
READ_SECONDS = 30
TOTAL_SECONDS = 45
RETRY_DELAY = 0.4


class NetError(RuntimeError):
    """A failed request, with the stage that failed named in the message."""


def _stage(exc: BaseException) -> str:
    reason = getattr(exc, "reason", exc)
    if isinstance(exc, urllib.error.HTTPError):
        return "status"
    if isinstance(reason, socket.gaierror):
        return "name resolution"
    if isinstance(reason, ssl.SSLError):
        return "TLS"
    if isinstance(reason, ConnectionRefusedError):
        return "connect"
    if isinstance(reason, (ConnectionResetError, BrokenPipeError)):
        return "connection reset"
    if isinstance(reason, (socket.timeout, TimeoutError)):
        return "waiting for the reply"
    return "request"


def _message(stage: str, url: str, exc: BaseException) -> str:
    host = urllib.parse.urlsplit(url).netloc if hasattr(urllib, "parse") else url
    if stage == "name resolution":
        return "Could not resolve the host in %s. Check the address and the connection." % host
    if stage == "connect":
        return "The connection to %s was refused: nothing is listening there." % host
    if stage == "TLS":
        return "The secure connection to %s failed (%s)." % (host, exc)
    if stage == "connection reset":
        return "The connection to %s was reset before the reply arrived, twice." % host
    if stage == "waiting for the reply":
        return "%s accepted the connection and then did not reply within %d seconds, twice." % (host, TOTAL_SECONDS)
    return "The request to %s failed: %s" % (host, exc)


def open_request(req: urllib.request.Request, timeout: int = TOTAL_SECONDS,
                 retries: int = 1):
    """urlopen with one retry on a timeout or a reset, and a staged error."""
    url = req.full_url
    last: BaseException | None = None
    for attempt in range(retries + 1):
        try:
            return urllib.request.urlopen(req, timeout=min(timeout, READ_SECONDS))
        except urllib.error.HTTPError as exc:
            detail = ""
            try:
                detail = exc.read()[:300].decode("utf-8", "replace")
            except Exception:
                detail = ""
            raise NetError("HTTP %d from %s: %s" % (
                exc.code, urllib.parse.urlsplit(url).netloc, detail or exc.reason)) from exc
        except Exception as exc:
            last = exc
            stage = _stage(exc)
            if attempt < retries and stage in ("waiting for the reply", "connection reset", "connect"):
                time.sleep(RETRY_DELAY)
                continue
            raise NetError(_message(stage, url, exc)) from exc
    raise NetError(_message(_stage(last), url, last))  # pragma: no cover


def request(url: str, data: bytes | None = None, headers: dict | None = None,
            method: str | None = None, timeout: int = TOTAL_SECONDS,
            retries: int = 1, max_bytes: int = 0) -> bytes:
    """Open a URL and return the body."""
    req = urllib.request.Request(url, data=data, headers=headers or {}, method=method)
    with open_request(req, timeout=timeout, retries=retries) as resp:
        return resp.read(max_bytes) if max_bytes else resp.read()
