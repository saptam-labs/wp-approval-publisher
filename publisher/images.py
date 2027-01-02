"""The featured image: find a CC0 photo, download it, keep the credit.

He wants a real photograph, CC0 or public domain only, relevant to the story,
credited in plain text with no link. If nothing relevant comes back, the job
waits for a human rather than publishing a guess. Gaming is the one exception,
where a game screenshot from the publisher is allowed, and that is a manual
step by design.
"""

from __future__ import annotations

import io
import re
import struct
import urllib.parse
import urllib.request

from . import net
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

MIN_WIDTH = 640
MIN_HEIGHT = 360
MIN_BYTES = 15_000
RELEVANCE_FLOOR = 2

# Wikimedia asks for a descriptive agent with a contact. A generic one gets throttled.
UA = "wp-approval-publisher/0.1 (https://github.com/saptam-labs/wp-approval-publisher)"


class ImageError(RuntimeError):
    pass


@dataclass
class ImageResult:
    title: str
    creator: str
    licence: str
    url: str
    width: int
    height: int
    source: str
    landing_url: str = ""


@dataclass
class ImagePick:
    path: str
    credit: str
    width: int
    height: int
    source_url: str


class ImageSource(Protocol):
    def search(self, query: str, limit: int = 10) -> list[ImageResult]: ...


class CommonsSource:
    """Wikimedia Commons: no key, and the licence comes with each file.

    Only files whose short licence name says CC0 or public domain are kept.
    Commons search is flaky under load, so a busy reply is retried once and a
    search that comes back thin is retried with the bitmap filter.
    """

    API = "https://commons.wikimedia.org/w/api.php"

    def __init__(self, timeout: int = 30, retry_sleep: float = 1.5):
        self.timeout = timeout
        self.retry_sleep = retry_sleep

    def _query(self, term: str, limit: int) -> list[dict]:
        import json
        import time

        params = {
            "action": "query",
            "format": "json",
            "generator": "search",
            "gsrsearch": term,
            "gsrnamespace": "6",
            "gsrlimit": str(limit),
            "prop": "imageinfo",
            "iiprop": "url|size|mime|extmetadata",
            "iiurlwidth": "1600",
        }
        url = f"{self.API}?{urllib.parse.urlencode(params)}"
        for attempt in range(2):
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with net.open_request(req, timeout=self.timeout) as resp:
                body = json.loads(resp.read().decode())
            if "error" in body:
                if attempt == 0:
                    time.sleep(self.retry_sleep)
                    continue
                return []
            return list(((body.get("query") or {}).get("pages") or {}).values())
        return []

    def _to_results(self, pages: list[dict]) -> list[ImageResult]:
        out: list[ImageResult] = []
        for page in pages:
            info = (page.get("imageinfo") or [{}])[0]
            if (info.get("mime") or "") not in {"image/jpeg", "image/png", "image/webp"}:
                continue
            meta = info.get("extmetadata") or {}
            licence = (meta.get("LicenseShortName", {}).get("value") or "").strip()
            if not re.search(r"cc0|public domain|^pd", licence, re.I):
                continue
            creator = re.sub(r"<[^>]+>", "", meta.get("Artist", {}).get("value") or "").strip() or "Unknown"
            out.append(
                ImageResult(
                    title=page.get("title", "").replace("File:", ""),
                    creator=creator[:60],
                    licence="CC0" if "cc0" in licence.lower() else "PDM",
                    url=info.get("thumburl") or info.get("url", ""),
                    width=int(info.get("width") or 0),
                    height=int(info.get("height") or 0),
                    source="Wikimedia Commons",
                    landing_url=info.get("descriptionurl", ""),
                )
            )
        return out

    def search(self, query: str, limit: int = 10) -> list[ImageResult]:
        terms = _tokens(query)
        short = " ".join(list(terms)[:3]) if terms else query
        attempts = [
            query,
            f"filetype:bitmap {query}",
            f"incategory:CC-Zero {short}",
            f"filetype:bitmap {short}",
        ]
        results: list[ImageResult] = []
        for term in attempts:
            results = self._to_results(self._query(term, limit))
            if len(results) >= 2:
                break
        seen: set[str] = set()
        unique: list[ImageResult] = []
        for item in results:
            if item.url in seen:
                continue
            seen.add(item.url)
            unique.append(item)
        return unique


class OpenverseSource:
    """Openverse aggregates CC0 and public-domain images, and needs no key."""

    BASE = "https://api.openverse.org/v1/images/"

    def __init__(self, timeout: int = 30, token: str = ""):
        self.timeout = timeout
        self.token = token

    def search(self, query: str, limit: int = 10) -> list[ImageResult]:
        params = {
            "q": query,
            "license": "cc0,pdm",
            "page_size": str(limit),
            "mature": "false",
        }
        url = f"{self.BASE}?{urllib.parse.urlencode(params)}"
        headers = {"User-Agent": "publisher/0.1"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        req = urllib.request.Request(url, headers=headers)
        with net.open_request(req, timeout=self.timeout) as resp:
            import json

            body = json.loads(resp.read().decode())
        out = []
        for item in body.get("results", []):
            out.append(
                ImageResult(
                    title=item.get("title") or "",
                    creator=item.get("creator") or "Unknown",
                    licence=(item.get("license") or "").upper(),
                    url=item.get("url") or "",
                    width=int(item.get("width") or 0),
                    height=int(item.get("height") or 0),
                    source=item.get("source") or "Openverse",
                    landing_url=item.get("foreign_landing_url") or "",
                )
            )
        return out


def _tokens(text: str) -> set[str]:
    stop = {"the", "a", "an", "of", "for", "with", "and", "on", "in", "to", "at", "photo", "image"}
    return {w for w in re.findall(r"[a-z0-9]+", text.lower()) if len(w) > 2 and w not in stop}


def relevance(query: str, result: ImageResult) -> int:
    """How many of the story's keywords the image actually mentions."""
    return len(_tokens(query) & _tokens(f"{result.title} {result.creator}"))


def relevance_floor(query: str) -> int:
    """A one-word query cannot match two keywords, so the floor follows it."""
    return 1 if len(_tokens(query)) <= 2 else RELEVANCE_FLOOR


def choose(query: str, results: list[ImageResult], min_width: int = MIN_WIDTH, min_height: int = MIN_HEIGHT) -> ImageResult | None:
    best = None
    best_score = 0
    floor = relevance_floor(query)
    for result in results:
        if result.width and result.width < min_width:
            continue
        if result.height and result.height < min_height:
            continue
        score = relevance(query, result)
        if result.width and result.height and result.width > result.height:
            score += 1  # a featured image wants landscape
        if score > best_score:
            best, best_score = result, score
    return best if best_score >= floor else None


def image_size(data: bytes) -> tuple[int, int]:
    """Width and height for PNG, JPEG, GIF and WebP without a decoder library."""
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        width, height = struct.unpack(">II", data[16:24])
        return int(width), int(height)
    if data[:3] == b"GIF":
        width, height = struct.unpack("<HH", data[6:10])
        return int(width), int(height)
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        if data[12:16] == b"VP8X":
            width = int.from_bytes(data[24:27], "little") + 1
            height = int.from_bytes(data[27:30], "little") + 1
            return width, height
        return 0, 0
    if data[:2] == b"\xff\xd8":
        i = 2
        while i < len(data) - 9:
            if data[i] != 0xFF:
                i += 1
                continue
            marker = data[i + 1]
            if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB):
                height, width = struct.unpack(">HH", data[i + 5 : i + 9])
                return int(width), int(height)
            length = struct.unpack(">H", data[i + 2 : i + 4])[0]
            i += 2 + length
    return 0, 0


def validate(data: bytes, min_width: int = MIN_WIDTH, min_height: int = MIN_HEIGHT, min_bytes: int = MIN_BYTES) -> tuple[int, int]:
    if len(data) < min_bytes:
        raise ImageError(f"image is only {len(data)} bytes, below the {min_bytes} floor")
    width, height = image_size(data)
    if width < min_width or height < min_height:
        raise ImageError(f"image is {width}x{height}, below {min_width}x{min_height}")
    return width, height


def credit_line(result: ImageResult) -> str:
    """Plain text, no link, as he asked."""
    licence = {"CC0": "CC0", "PDM": "public domain"}.get(result.licence, result.licence or "CC0")
    return f"{result.creator} / {result.source} ({licence})"


def download(url: str, dest: Path, timeout: int = 45, min_bytes: int = MIN_BYTES, min_width: int = MIN_WIDTH, min_height: int = MIN_HEIGHT) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with net.open_request(req, timeout=timeout) as resp:
        ctype = resp.headers.get("Content-Type", "")
        if not ctype.startswith("image/"):
            raise ImageError(f"not an image: {ctype}")
        data = resp.read(15_000_000)
    validate(data, min_width=min_width, min_height=min_height, min_bytes=min_bytes)
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(data)
    return data


def fetch_for_story(
    query: str,
    dest_dir: Path,
    source: ImageSource | None = None,
    slug: str = "cover",
    min_width: int = MIN_WIDTH,
    min_height: int = MIN_HEIGHT,
    min_bytes: int = MIN_BYTES,
) -> ImagePick:
    """Search, pick, download, validate. Raises rather than guessing."""
    source = source or CommonsSource()
    results = source.search(query)
    pick = choose(query, results, min_width=min_width, min_height=min_height)
    if pick is None:
        raise ImageError(f"no relevant CC0 image for {query!r}")
    dest = dest_dir / f"{slug}{Path(urllib.parse.urlparse(pick.url).path).suffix or '.jpg'}"
    data = download(pick.url, dest, min_bytes=min_bytes, min_width=min_width, min_height=min_height)
    width, height = image_size(data)
    return ImagePick(
        path=str(dest),
        credit=credit_line(pick),
        width=width,
        height=height,
        source_url=pick.landing_url or pick.url,
    )
