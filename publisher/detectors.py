"""The AI-detector gate.

He publishes nothing without a detector pass and keeps the score under 20. Two
modes:

- `HttpDetector`: a configured endpoint that takes the article text and returns
  a percentage. Used when a free detector with an API is available.
- `ManualDetector`: no endpoint configured, so the draft waits in
  `awaiting_detector` and the score is typed in Telegram. This is the default,
  because it never invents a score and never publishes without one.
"""

from __future__ import annotations

import json
import urllib.request

from . import net
from dataclasses import dataclass
from typing import Protocol


class DetectorError(RuntimeError):
    pass


class Detector(Protocol):
    def score(self, text: str) -> int | None: ...


@dataclass
class HttpDetector:
    url: str
    api_key: str = ""
    timeout: int = 60

    def score(self, text: str) -> int:
        payload = json.dumps({"text": text}).encode()
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        req = urllib.request.Request(self.url, data=payload, headers=headers, method="POST")
        try:
            with net.open_request(req, timeout=self.timeout) as resp:
                body = json.loads(resp.read().decode())
        except Exception as exc:  # network, auth, bad payload
            raise DetectorError(str(exc)) from exc
        for key in ("score", "ai_score", "ai_percent", "percent"):
            if key in body:
                try:
                    return int(round(float(body[key])))
                except (TypeError, ValueError):
                    continue
        raise DetectorError(f"no score in detector reply: {list(body)}")


class ManualDetector:
    """No automatic score: a human types it in."""

    def score(self, text: str) -> int | None:
        return None


def passes(score: int | None, threshold: int = 20) -> bool:
    if score is None:
        return False
    return score < threshold
