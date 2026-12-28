from __future__ import annotations

from datetime import datetime

import pytest

from publisher import detectors, rules, sourcing, store


def _rss(items: list[tuple[str, str, str, str]]) -> bytes:
    entries = "".join(
        f"<item><title>{t}</title><link>{l}</link>"
        f"<pubDate>{p}</pubDate><source>{s}</source></item>"
        for t, l, p, s in items
    )
    return f'<?xml version="1.0"?><rss><channel>{entries}</channel></rss>'.encode()


def test_portal_day_runs_0530_to_0530():
    morning = datetime.fromisoformat("2026-12-28T09:00:00+05:30")
    start, end = sourcing.portal_day_bounds(morning)
    assert start.isoformat() == "2026-12-28T05:30:00+05:30"
    assert end.isoformat() == "2026-12-29T05:30:00+05:30"

    early = datetime.fromisoformat("2026-12-28T03:00:00+05:30")
    start, end = sourcing.portal_day_bounds(early)
    assert start.isoformat() == "2026-12-27T05:30:00+05:30"


def test_feed_parsing_and_same_day_filter(tmp_path):
    payload = _rss(
        [
            ("Nvidia ships a driver", "https://n.example/1", "Mon, 28 Dec 2026 16:00:00 GMT", "Example"),
            ("Old Samsung story", "https://n.example/2", "Sun, 27 Dec 2026 16:00:00 GMT", "Example"),
        ]
    )
    items = sourcing.parse_feed(payload)
    assert len(items) == 2
    assert items[0].published_at.hour == 21  # 16:00 UTC is 21:30 IST
    now = datetime.fromisoformat("2026-12-28T23:00:00+05:30")
    start, end = sourcing.portal_day_bounds(now)
    kept = [i for i in items if start <= i.published_at < end]
    assert [i.url for i in kept] == ["https://n.example/1"]


def test_business_stories_are_dropped_and_seen_urls_skipped(tmp_path):
    db = store.Store(tmp_path / "t.db")
    db.create_job("https://n.example/seen", "Seen")
    payload = _rss(
        [
            ("Nvidia shares jump after earnings", "https://n.example/stock", "Mon, 28 Dec 2026 10:00:00 GMT", "E"),
            ("Already published story", "https://n.example/seen", "Mon, 28 Dec 2026 10:00:00 GMT", "E"),
            ("OpenAI ships a new model", "https://n.example/new", "Mon, 28 Dec 2026 10:00:00 GMT", "E"),
        ]
    )
    items = sourcing.parse_feed(payload)
    now = datetime.fromisoformat("2026-12-28T23:00:00+05:30")
    start, end = sourcing.portal_day_bounds(now)
    kept = []
    for item in items:
        if not (start <= item.published_at < end):
            continue
        if rules.topic_banned(item.title):
            continue
        if db.find_by_source(item.url):
            continue
        kept.append(item.url)
    assert kept == ["https://n.example/new"]
    db.close()


def test_brand_scoring_ranks_nvidia_above_generic():
    now = datetime.fromisoformat("2026-12-28T23:00:00+05:30")
    strong = sourcing.Candidate("Nvidia launches a laptop GPU", "https://a", "E", now)
    weak = sourcing.Candidate("A small app gets an update", "https://b", "E", now)
    assert sourcing.score(strong) > sourcing.score(weak)


def test_manual_detector_never_invents_a_score():
    assert detectors.ManualDetector().score("text") is None
    assert not detectors.passes(None)


def test_threshold_is_strictly_under_twenty():
    assert detectors.passes(19)
    assert not detectors.passes(20)
    assert not detectors.passes(21)


def test_http_detector_reads_a_score(monkeypatch):
    class Resp:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return b'{"score": 12}'

    monkeypatch.setattr("urllib.request.urlopen", lambda *a, **k: Resp())
    assert detectors.HttpDetector("https://detector.test").score("body text") == 12


def test_http_detector_raises_when_no_score(monkeypatch):
    class Resp:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return b'{"error": "nope"}'

    monkeypatch.setattr("urllib.request.urlopen", lambda *a, **k: Resp())
    with pytest.raises(detectors.DetectorError):
        detectors.HttpDetector("https://detector.test").score("body text")


def test_listing_pages_are_noise():
    assert sourcing.is_noise("IIRF AI Ranking 2026: IIT Kharagpur tops list")
    assert sourcing.is_noise("Best phones under 20000")
    assert not sourcing.is_noise("Google moves to stop Gemini models breaking encryption")


def test_same_story_from_two_outlets_is_deduped():
    now = datetime.fromisoformat("2026-12-28T23:00:00+05:30")
    a = sourcing.Candidate("L&T arm unveils Nvidia-backed AI computing platform", "https://a", "ET", now)
    b = sourcing.Candidate("L&T arm unveils Nvidia-backed AI computing platform in India", "https://b", "BS", now)
    c = sourcing.Candidate("Apple issues a security warning for iPhones", "https://c", "IE", now)
    kept = sourcing.dedupe([a, b, c])
    assert [k.url for k in kept] == ["https://a", "https://c"]
