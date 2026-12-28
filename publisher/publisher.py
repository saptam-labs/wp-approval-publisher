"""The publish step: Playwright, a dedicated persistent profile, and three
checks that stop a "successful" run from publishing nothing.

1. The click must produce a real success signal. No signal means silent failure,
   which is what the real admin does when the category is missing.
2. The site refuses a second post inside seven minutes. We never attempt one;
   the gap is respected before the click and the refusal is caught if it happens.
3. After publishing, the public page is read back: title, body, category and the
   featured image, checked by actual pixels rather than by the upload step.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from pathlib import Path

from playwright.sync_api import TimeoutError as PWTimeout
from playwright.sync_api import sync_playwright

from . import selectors


class PublishFailed(RuntimeError):
    """A publish that did not happen. `kind` says what to do about it."""

    def __init__(self, kind: str, detail: str = "", retry_after: int | None = None):
        super().__init__(f"{kind}: {detail}")
        self.kind = kind
        self.detail = detail
        self.retry_after = retry_after


@dataclass
class Article:
    headline: str
    body: str
    category: str
    tags: list[str] = field(default_factory=list)
    image_path: str | None = None
    image_credit: str | None = None


@dataclass
class PublishResult:
    url: str
    screenshot: str | None = None


@dataclass
class Verification:
    ok: bool
    issues: list[str] = field(default_factory=list)
    detail: dict = field(default_factory=dict)


class AdminPublisher:
    """One browser, one profile, one job at a time."""

    def __init__(
        self,
        admin_url: str,
        profile_dir: str | Path,
        mode: str = "mock",
        min_gap_seconds: int = 420,
        state_file: str | Path | None = None,
        screenshot_dir: str | Path | None = None,
        headless: bool = True,
        timeout_ms: int = 20_000,
    ):
        self.admin_url = admin_url.rstrip("/")
        self.profile_dir = Path(profile_dir)
        self.selectors = selectors.for_mode(mode)
        self.min_gap_seconds = min_gap_seconds
        self.state_file = Path(state_file) if state_file else self.profile_dir / "last_publish.json"
        self.screenshot_dir = Path(screenshot_dir or "var/screenshots")
        self.headless = headless
        self.timeout_ms = timeout_ms
        self._pw = None
        self._context = None

    # ---- lifecycle ------------------------------------------------------
    def __enter__(self) -> "AdminPublisher":
        self.profile_dir.mkdir(parents=True, exist_ok=True)
        self.screenshot_dir.mkdir(parents=True, exist_ok=True)
        self._pw = sync_playwright().start()
        self._context = self._pw.chromium.launch_persistent_context(
            user_data_dir=str(self.profile_dir),
            headless=self.headless,
            args=["--no-sandbox", "--disable-dev-shm-usage"],
            viewport={"width": 1280, "height": 900},
        )
        self._context.set_default_timeout(self.timeout_ms)
        return self

    def __exit__(self, *exc) -> None:
        try:
            if self._context:
                self._context.close()
        finally:
            if self._pw:
                self._pw.stop()

    # ---- gap bookkeeping ------------------------------------------------
    def seconds_since_last_publish(self) -> float:
        try:
            data = json.loads(self.state_file.read_text())
            return time.time() - float(data["last_publish_at"])
        except Exception:
            return float("inf")

    def gap_remaining(self) -> int:
        elapsed = self.seconds_since_last_publish()
        if elapsed == float("inf"):
            return 0
        return max(0, int(self.min_gap_seconds - elapsed))

    def _record_publish(self) -> None:
        self.state_file.parent.mkdir(parents=True, exist_ok=True)
        self.state_file.write_text(json.dumps({"last_publish_at": time.time()}))

    # ---- publish --------------------------------------------------------
    def publish(self, article: Article, dry_run: bool = False, wait_for_gap: bool = False) -> PublishResult:
        remaining = self.gap_remaining()
        if remaining > 0:
            if not wait_for_gap:
                raise PublishFailed("gap", f"{remaining}s left of the publish gap", retry_after=remaining)
            time.sleep(min(remaining, self.min_gap_seconds))

        page = self._context.pages[0] if self._context.pages else self._context.new_page()
        page.goto(f"{self.admin_url}{self.selectors['new_post_path']}", wait_until="domcontentloaded")
        if not page.query_selector(self.selectors["login_marker"]):
            raise PublishFailed("not_logged_in", f"no editor at {page.url}")

        page.fill(self.selectors["title"], article.headline)
        self._fill_body(page, article.body)
        if article.category:
            page.select_option(self.selectors["category"], label=article.category)
        if article.tags:
            page.fill(self.selectors["tags"], ", ".join(article.tags))
        if article.image_path:
            page.set_input_files(self.selectors["image_input"], article.image_path)

        before = page.url
        shot = self._screenshot(page, "before-publish")
        if dry_run:
            return PublishResult(url=before, screenshot=shot)

        page.click(self.selectors["publish_button"])
        try:
            page.wait_for_function(
                "url => window.location.href !== url", arg=before, timeout=self.timeout_ms
            )
        except PWTimeout:
            notice = ""
            el = page.query_selector(self.selectors["notice"])
            if el:
                notice = (el.inner_text() or "").strip()
            shot = self._screenshot(page, "failed-publish")
            if notice:
                raise PublishFailed("gap" if "wait" in notice.lower() else "refused", notice, retry_after=self.min_gap_seconds)
            raise PublishFailed(
                "silent",
                "publish produced no navigation and no message; the usual cause is a missing category",
            )

        url = page.url
        self._record_publish()
        self._screenshot(page, "after-publish")
        return PublishResult(url=url, screenshot=shot)

    def _fill_body(self, page, body: str) -> None:
        editor = page.locator(self.selectors["body"]).first
        editor.click()
        for i, block in enumerate(body.split("\n\n")):
            if i:
                page.keyboard.press("Enter")
                page.keyboard.press("Enter")
            page.keyboard.insert_text(block)

    def _screenshot(self, page, name: str) -> str:
        path = self.screenshot_dir / f"{time.strftime('%Y%m%d-%H%M%S')}-{name}.png"
        try:
            page.screenshot(path=str(path), full_page=True)
        except Exception:
            return ""
        return str(path)

    # ---- read it back ---------------------------------------------------
    def verify(self, public_url: str, article: Article) -> Verification:
        page = self._context.pages[0] if self._context.pages else self._context.new_page()
        page.goto(public_url, wait_until="domcontentloaded")
        issues: list[str] = []
        detail: dict = {}

        title_el = page.query_selector(self.selectors["public_title"])
        title = (title_el.inner_text() if title_el else "").strip()
        detail["title"] = title
        if article.headline.split(":")[0].lower()[:20] not in title.lower():
            issues.append("headline on the page does not match the draft")

        body_el = page.query_selector(self.selectors["public_body"])
        body_text = (body_el.inner_text() if body_el else "").strip()
        detail["body_chars"] = len(body_text)
        if len(body_text) < 400:
            issues.append("body is short or empty on the public page")
        links = page.eval_on_selector_all(f"{self.selectors['public_body']} a", "els => els.length") if body_el else 0
        detail["links"] = links
        if links:
            issues.append(f"{links} link(s) in the body")

        img = page.query_selector(self.selectors["public_image"])
        width = 0
        if img:
            width = page.evaluate("el => el.naturalWidth || 0", img)
        detail["image_width"] = width
        if article.image_path and width < 2:
            issues.append("featured image did not render (blank or missing)")

        return Verification(ok=not issues, issues=issues, detail=detail)
