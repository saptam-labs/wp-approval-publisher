"""The steps a story goes through, as plain functions.

The bot and the scheduler both call these, so there is one implementation of
"draft it", "publish it" and "retry it", and the tests drive the same code the
service runs.
"""

from __future__ import annotations

import re
import urllib.request
from pathlib import Path
from dataclasses import dataclass
from typing import Callable

from . import detectors, drafter, images, rules, sourcing, store
from .publisher import AdminPublisher, Article, PublishFailed

MAX_ATTEMPTS = 3


def fetch_source_text(url: str, timeout: int = 25, limit: int = 12000) -> str:
    """Fetch a story page and reduce it to text. No JavaScript, no cookies."""
    req = urllib.request.Request(url, headers={"User-Agent": "publisher/0.1 (+news sourcing)"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read(2_000_000).decode("utf-8", "replace")
    raw = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", raw)
    text = re.sub(r"(?s)<[^>]+>", " ", raw)
    text = re.sub(r"&nbsp;?", " ", text)
    text = re.sub(r"&amp;", "&", text)
    text = re.sub(r"\s{2,}", " ", text)
    return text.strip()[:limit]


@dataclass
class Pipeline:
    store: store.Store
    model: drafter.ModelClient
    publisher_factory: Callable[[], AdminPublisher]
    detector: detectors.Detector
    threshold: int = 20
    fetch: Callable[[str], str] = fetch_source_text
    image_source: images.ImageSource | None = None
    image_fetcher: Callable[..., images.ImagePick] | None = None
    image_dir: str = "var/images"
    word_min: int = rules.WORD_MIN
    word_max: int = rules.WORD_MAX
    headline_max_words: int = rules.HEADLINE_MAX_WORDS
    allowed_categories: set[str] | None = None
    image_min_width: int = images.MIN_WIDTH
    image_min_height: int = images.MIN_HEIGHT
    image_min_bytes: int = images.MIN_BYTES

    # ---- sourcing -------------------------------------------------------
    def plan(self, limit: int = 3) -> list[store.Job]:
        made = []
        for candidate in sourcing.candidates(db=self.store, limit=limit):
            job = self.store.create_job(
                source_url=candidate.url,
                source_title=candidate.title,
                source_published_at=candidate.published_at.isoformat(),
            )
            made.append(job)
        return made

    # ---- drafting -------------------------------------------------------
    def draft(self, uid: str) -> store.Job:
        job = self.store.get(uid)
        if job.state != store.QUEUED:
            raise store.InvalidTransition(f"cannot draft a job in {job.state}")
        try:
            text = self.fetch(job.source_url or "")
            facts = drafter.SourceFacts(
                title=job.source_title or "",
                url=job.source_url or "",
                publisher="",
                published_at=job.source_published_at or "",
                text=text,
            )
            article = drafter.Drafter(
                self.model,
                word_min=self.word_min,
                word_max=self.word_max,
                headline_max_words=self.headline_max_words,
                allowed_categories=self.allowed_categories,
            ).draft(facts)
        except Exception as exc:
            return self.store.transition(uid, store.FAILED, last_error=f"draft: {exc}")

        job = self.store.transition(
            uid,
            store.DRAFTED,
            headline=article.headline,
            body=article.body,
            category=article.category,
            tags=article.tags,
            image_credit=article.image_query,
        )
        # The image comes before the detector, because a draft without one is
        # not publishable and there is no point scoring it.
        if not job.image_path:
            try:
                fetcher = self.image_fetcher or images.fetch_for_story
                pick = fetcher(
                    article.image_query or article.headline,
                    Path(self.image_dir),
                    source=self.image_source,
                    slug=uid,
                    min_width=self.image_min_width,
                    min_height=self.image_min_height,
                    min_bytes=self.image_min_bytes,
                )
                self.store.update(uid, image_path=pick.path, image_credit=pick.credit)
                self.store.log(uid, "image", f"{pick.width}x{pick.height} {pick.credit}")
            except Exception as exc:
                self.store.log(uid, "image_failed", str(exc))
                return self.store.transition(uid, store.AWAITING_IMAGE, last_error=f"image: {exc}")

        score = None
        try:
            score = self.detector.score(article.body)
        except detectors.DetectorError as exc:
            self.store.log(uid, "detector_error", str(exc))
        if score is None:
            return self.store.transition(uid, store.AWAITING_DETECTOR)
        return self._apply_score(uid, score)

    def set_score(self, uid: str, score: int) -> store.Job:
        job = self.store.get(uid)
        if job.state not in {store.AWAITING_DETECTOR, store.DRAFTED}:
            raise store.InvalidTransition(f"cannot set a score on a job in {job.state}")
        return self._apply_score(uid, score)

    def _apply_score(self, uid: str, score: int) -> store.Job:
        if detectors.passes(score, self.threshold):
            state = store.AWAITING_APPROVAL
        else:
            state = store.REJECTED
        return self.store.transition(uid, state, detector_score=score)

    def attach_image(self, uid: str, path_or_url: str, credit: str = "") -> store.Job:
        """A human supplies the image: the gaming screenshot case, or a retry."""
        job = self.store.get(uid)
        if job.state not in {store.AWAITING_IMAGE, store.DRAFTED}:
            raise store.InvalidTransition(f"cannot attach an image to a job in {job.state}")
        target = Path(path_or_url)
        if path_or_url.startswith("http"):
            target = Path(self.image_dir) / f"{uid}-manual"
            images.download(path_or_url, target)
        data = target.read_bytes()
        width, height = images.validate(data)
        self.store.log(uid, "image_manual", f"{width}x{height}")
        self.store.update(uid, image_path=str(target), image_credit=credit or job.image_credit)
        return self.store.transition(uid, store.AWAITING_APPROVAL)

    # ---- publishing -----------------------------------------------------
    def approve(self, uid: str) -> store.Job:
        return self.store.transition(uid, store.APPROVED)

    def reject(self, uid: str, reason: str = "") -> store.Job:
        self.store.log(uid, "rejected_by_human", reason)
        return self.store.transition(uid, store.REJECTED)

    def publish(self, uid: str) -> store.Job:
        job = self.store.get(uid)
        if job.state != store.APPROVED:
            raise store.InvalidTransition(f"cannot publish a job in {job.state}")
        self.store.transition(uid, store.PUBLISHING)
        article = Article(
            headline=job.headline or "",
            body=job.body or "",
            category=job.category or "",
            tags=job.tags or [],
            image_path=job.image_path,
        )
        try:
            with self.publisher_factory() as pub:
                result = pub.publish(article)
                report = pub.verify(result.url, article)
        except PublishFailed as exc:
            self.store.log(uid, "publish_failed", f"{exc.kind}: {exc.detail}")
            return self.store.transition(uid, store.FAILED, last_error=f"publish:{exc.kind}: {exc.detail}")
        except Exception as exc:  # browser crash, network, anything else
            self.store.log(uid, "publish_error", str(exc))
            return self.store.transition(uid, store.FAILED, last_error=f"publish:error: {exc}")

        if not report.ok:
            self.store.log(uid, "verify_failed", "; ".join(report.issues))
            return self.store.transition(
                uid, store.FAILED, last_error="verify: " + "; ".join(report.issues), published_url=result.url
            )
        return self.store.transition(uid, store.PUBLISHED, published_url=result.url, last_error=None)

    # ---- retries --------------------------------------------------------
    def retry_failed(self, max_attempts: int = MAX_ATTEMPTS) -> list[str]:
        retried = []
        for job in self.store.list([store.FAILED], limit=50):
            if job.attempts >= max_attempts:
                continue
            self.store.log(job.uid, "retry", f"attempt {job.attempts + 1}")
            self.store.transition(job.uid, store.QUEUED)
            retried.append(job.uid)
        return retried

    # ---- reporting ------------------------------------------------------
    def summary(self) -> str:
        counts = self.store.counts()
        parts = [f"{state}: {n}" for state, n in sorted(counts.items())]
        return " | ".join(parts) if parts else "no jobs yet"
