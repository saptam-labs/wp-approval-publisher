"""Finding a story: Google News RSS, same portal day only, no repeats.

The portal day runs 05:30 to 05:30 IST, which is how the site counts a day. A
story is a candidate only if its own publish time falls inside the current one.
"""

from __future__ import annotations

import re
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime, time, timedelta, timezone

from . import rules, store

IST = timezone(timedelta(hours=5, minutes=30))
DAY_START = time(5, 30)

DEFAULT_FEEDS = [
    "https://news.google.com/rss/search?q=technology+when:1d&hl=en-IN&gl=IN&ceid=IN:en",
    "https://news.google.com/rss/search?q=artificial+intelligence+when:1d&hl=en-IN&gl=IN&ceid=IN:en",
    "https://news.google.com/rss/search?q=gaming+when:1d&hl=en-IN&gl=IN&ceid=IN:en",
    "https://news.google.com/rss/search?q=cybersecurity+when:1d&hl=en-IN&gl=IN&ceid=IN:en",
]

# Listing and lifestyle pages that are not news for this site.
NOISE_PATTERNS = [
    r"\brankings?\b", r"\bresults?\b", r"\badmission\b", r"\bexam\b", r"\bcolleges?\b",
    r"\buniversit(y|ies)\b", r"\bscholarship\b", r"\bvacanc(y|ies)\b", r"\bhoroscope\b",
    r"\bbest\b[^.]{0,24}\b(phones?|laptops?|tvs?|deals?|headphones?|earbuds?)\b", r"\bhow to watch\b", r"\bwhere to (buy|watch)\b",
]

# Brands that do better on the site, from the 30-day portal read.
BRAND_WEIGHTS = {
    "nvidia": 3,
    "tesla": 3,
    "microsoft": 2,
    "google": 2,
    "apple": 2,
    "samsung": 2,
    "meta": 2,
    "openai": 3,
    "anthropic": 2,
    "amd": 2,
    "intel": 2,
    "qualcomm": 1,
    "oneplus": 1,
    "xiaomi": 1,
    "india": 2,
}


@dataclass
class Candidate:
    title: str
    url: str
    publisher: str
    published_at: datetime
    score: int = 0


def portal_day_bounds(now: datetime | None = None) -> tuple[datetime, datetime]:
    now = (now or datetime.now(tz=IST)).astimezone(IST)
    start = datetime.combine(now.date(), DAY_START, tzinfo=IST)
    if now < start:
        start -= timedelta(days=1)
    return start, start + timedelta(days=1)


def fetch_feed(url: str, timeout: int = 20) -> list[Candidate]:
    req = urllib.request.Request(url, headers={"User-Agent": "publisher/0.1 (+news sourcing)"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        payload = resp.read()
    return parse_feed(payload)


def parse_feed(payload: bytes) -> list[Candidate]:
    root = ET.fromstring(payload)
    out: list[Candidate] = []
    for item in root.iter("item"):
        title = (item.findtext("title") or "").strip()
        link = (item.findtext("link") or "").strip()
        pub = (item.findtext("pubDate") or "").strip()
        source_el = item.find("source")
        publisher = (source_el.text if source_el is not None and source_el.text else "").strip()
        if not title or not link:
            continue
        try:
            published = datetime.strptime(pub, "%a, %d %b %Y %H:%M:%S %Z").replace(tzinfo=timezone.utc).astimezone(IST)
        except ValueError:
            continue
        out.append(Candidate(title=title, url=link, publisher=publisher, published_at=published))
    return out


def is_noise(title: str) -> bool:
    return any(re.search(pattern, title, re.I) for pattern in NOISE_PATTERNS)


def _tokens(title: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", title.lower()) if len(w) > 3}


def dedupe(items: list[Candidate], threshold: float = 0.6) -> list[Candidate]:
    """Drop a later item that covers the same story as an earlier one."""
    kept: list[Candidate] = []
    for item in items:
        tokens = _tokens(item.title)
        duplicate = False
        for other in kept:
            other_tokens = _tokens(other.title)
            if not tokens or not other_tokens:
                continue
            overlap = len(tokens & other_tokens) / len(tokens | other_tokens)
            if overlap >= threshold:
                duplicate = True
                break
        if not duplicate:
            kept.append(item)
    return kept


def score(candidate: Candidate) -> int:
    text = candidate.title.lower()
    points = sum(weight for brand, weight in BRAND_WEIGHTS.items() if brand in text)
    if rules.topic_banned(candidate.title):
        points -= 10
    return points


def candidates(
    feeds: list[str] | None = None,
    now: datetime | None = None,
    db: store.Store | None = None,
    limit: int = 10,
) -> list[Candidate]:
    start, end = portal_day_bounds(now)
    found: dict[str, Candidate] = {}
    for url in feeds or DEFAULT_FEEDS:
        try:
            items = fetch_feed(url)
        except Exception:
            continue
        for item in items:
            if not (start <= item.published_at < end):
                continue
            if rules.topic_banned(item.title) or is_noise(item.title):
                continue
            if db is not None and db.find_by_source(item.url):
                continue
            item.score = score(item)
            found.setdefault(item.url, item)
    ranked = sorted(found.values(), key=lambda c: (c.score, c.published_at), reverse=True)
    return dedupe(ranked)[:limit]
