from __future__ import annotations

import json

import pytest

from publisher import bot, detectors, pipeline, rules, store
from publisher.publisher import PublishFailed, Verification


GOOD_BODY = "\n\n".join(
    [
        "Nvidia published a driver update at 9:30 PM IST (11:00 AM ET) on 28 December, and it is "
        "rolling out through the company's own updater now.",
        "The release notes list a fix for laptops that failed to wake from sleep, a change to how "
        "external displays are handled, and stability fixes for recent games.",
        "Owners of older cards are not included in this round, and Nvidia says the previous branch "
        "keeps receiving security fixes for now.",
    ]
    * 6
    + ["The bottom line: laptop owners should update when the driver appears."]
)


class FakeModel:
    def __init__(self, headline="Nvidia ships a driver update for laptop GPUs"):
        self.headline = headline

    def complete(self, system_instruction: str, parts: list[str]) -> str:
        return json.dumps(
            {
                "headline": self.headline,
                "body": GOOD_BODY,
                "category": "Technology",
                "tags": ["Nvidia", "Drivers"],
                "image_query": "laptop on a desk",
                "event_time_line": "9:30 PM IST (11:00 AM ET)",
            }
        )


class FakePublisher:
    def __init__(self, fail_with: PublishFailed | None = None, verify_ok: bool = True):
        self.fail_with = fail_with
        self.verify_ok = verify_ok
        self.published: list[str] = []

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def publish(self, article, dry_run=False, wait_for_gap=False):
        if self.fail_with:
            raise self.fail_with
        self.published.append(article.headline)

        class Result:
            url = "https://site.test/p/1"

        return Result()

    def verify(self, url, article):
        return Verification(ok=self.verify_ok, issues=[] if self.verify_ok else ["featured image did not render"])


class FixedDetector:
    def __init__(self, value):
        self.value = value

    def score(self, text):
        return self.value


def fake_image(tmp_path):
    from publisher import images

    png = tmp_path / "cover.png"
    if not png.exists():
        png.write_bytes(
            b"\x89PNG\r\n\x1a\n" + b"\x00" * 8 + (120).to_bytes(4, "big") + (80).to_bytes(4, "big") + b"\x00" * 4000
        )

    def fetcher(query, dest_dir, source=None, slug="cover", **kwargs):
        return images.ImagePick(path=str(png), credit="Test / CC0", width=120, height=80, source_url="")

    return fetcher


def make_pipeline(tmp_path, model=None, publisher=None, detector=None, fetch=None, image_fetcher=None):
    db = store.Store(tmp_path / "p.db")
    p = pipeline.Pipeline(
        store=db,
        model=model or FakeModel(),
        publisher_factory=lambda: publisher or FakePublisher(),
        detector=detector or FixedDetector(12),
        threshold=20,
        fetch=fetch or (lambda url: "Nvidia released a driver update on 28 December."),
        image_fetcher=image_fetcher if image_fetcher is not None else fake_image(tmp_path),
    )
    return p, db


def test_full_run_draft_to_published(tmp_path):
    pub = FakePublisher()
    p, db = make_pipeline(tmp_path, publisher=pub)
    job = db.create_job("https://example.com/n", "Nvidia driver")
    job = p.draft(job.uid)
    assert job.state == store.AWAITING_APPROVAL
    assert job.detector_score == 12
    job = p.approve(job.uid)
    job = p.publish(job.uid)
    assert job.state == store.PUBLISHED
    assert job.published_url == "https://site.test/p/1"
    assert pub.published == ["Nvidia ships a driver update for laptop GPUs"]


def test_high_detector_score_stops_the_article(tmp_path):
    p, db = make_pipeline(tmp_path, detector=FixedDetector(31))
    job = db.create_job("https://example.com/high", "Nvidia driver")
    job = p.draft(job.uid)
    assert job.state == store.REJECTED
    assert job.detector_score == 31


def test_manual_score_path(tmp_path):
    p, db = make_pipeline(tmp_path, detector=detectors.ManualDetector())
    job = db.create_job("https://example.com/manual", "Nvidia driver")
    assert p.draft(job.uid).state == store.AWAITING_DETECTOR
    assert p.set_score(job.uid, 14).state == store.AWAITING_APPROVAL


def test_publish_failure_is_recorded_and_retryable(tmp_path):
    pub = FakePublisher(fail_with=PublishFailed("silent", "no navigation"))
    p, db = make_pipeline(tmp_path, publisher=pub)
    job = db.create_job("https://example.com/fail", "Nvidia driver")
    job = p.draft(job.uid)
    job = p.approve(job.uid)
    job = p.publish(job.uid)
    assert job.state == store.FAILED
    assert "silent" in (job.last_error or "")
    assert job.attempts == 1
    assert p.retry_failed() == [job.uid]
    assert db.get(job.uid).state == store.QUEUED


def test_retry_stops_at_max_attempts(tmp_path):
    pub = FakePublisher(fail_with=PublishFailed("gap", "too soon", retry_after=120))
    p, db = make_pipeline(tmp_path, publisher=pub)
    job = db.create_job("https://example.com/gap", "Nvidia driver")
    job = p.draft(job.uid)
    job = p.approve(job.uid)
    job = p.publish(job.uid)
    db.update(job.uid, attempts=pipeline.MAX_ATTEMPTS)
    assert p.retry_failed() == []


def test_failed_verification_is_not_a_success(tmp_path):
    pub = FakePublisher(verify_ok=False)
    p, db = make_pipeline(tmp_path, publisher=pub)
    job = db.create_job("https://example.com/verify", "Nvidia driver")
    job = p.draft(job.uid)
    job = p.approve(job.uid)
    job = p.publish(job.uid)
    assert job.state == store.FAILED
    assert "featured image" in (job.last_error or "")


def test_draft_failure_does_not_crash(tmp_path):
    def boom(url):
        raise OSError("network down")

    p, db = make_pipeline(tmp_path, fetch=boom)
    job = db.create_job("https://example.com/x", "Nvidia driver")
    job = p.draft(job.uid)
    assert job.state == store.FAILED
    assert "network down" in (job.last_error or "")


def test_commands_reject_a_foreign_chat(tmp_path):
    p, db = make_pipeline(tmp_path)
    cmds = bot.Commands(p, allowed_chat="111")
    assert cmds.handle("/stats", "999") == ""
    assert "queued" in cmds.handle("/stats", "111") or cmds.handle("/stats", "111") == "no jobs yet"


def test_command_flow_through_telegram_text(tmp_path):
    pub = FakePublisher()
    p, db = make_pipeline(tmp_path, publisher=pub)
    cmds = bot.Commands(p, allowed_chat="111")
    job = db.create_job("https://example.com/tg", "Nvidia driver")
    assert "awaiting_approval" in cmds.handle(f"/draft {job.uid}", "111")
    assert "approved" in cmds.handle(f"/approve {job.uid}", "111")
    assert "published" in cmds.handle(f"/publish {job.uid}", "111")
    assert db.get(job.uid).state == store.PUBLISHED


def test_score_command_and_rejection(tmp_path):
    p, db = make_pipeline(tmp_path, detector=detectors.ManualDetector())
    cmds = bot.Commands(p, allowed_chat="111")
    job = db.create_job("https://example.com/sc", "Nvidia driver")
    cmds.handle(f"/draft {job.uid}", "111")
    assert "awaiting_approval" in cmds.handle(f"/score {job.uid} 9", "111")
    other = db.create_job("https://example.com/rj", "Nvidia driver two")
    cmds.handle(f"/draft {other.uid}", "111")
    assert "rejected" in cmds.handle(f"/reject {other.uid} weak story", "111")


def test_pending_and_show(tmp_path):
    p, db = make_pipeline(tmp_path)
    cmds = bot.Commands(p, allowed_chat="111")
    job = db.create_job("https://example.com/pend", "Nvidia driver")
    cmds.handle(f"/draft {job.uid}", "111")
    assert job.uid in cmds.handle("/pending", "111")
    assert "The bottom line" in cmds.handle(f"/show {job.uid}", "111")
