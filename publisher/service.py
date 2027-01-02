"""Wiring: scheduler, pipeline, bot. One process.

    python -m publisher.service

Nothing here decides volume or timing. Those come from config/publisher.ini via
`Settings` and `Schedule`; this file only carries them out.
"""

from __future__ import annotations

import json
import logging
import time
import urllib.request

from . import net
from pathlib import Path

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger

from . import bot, config, detectors, drafter, images, pipeline, publisher, schedule, store

log = logging.getLogger("publisher.service")


def gap_remaining(profile_dir: Path, min_gap_seconds: int) -> int:
    try:
        last = float(json.loads((profile_dir / "last_publish.json").read_text())["last_publish_at"])
    except Exception:
        return 0
    return max(0, int(min_gap_seconds - (time.time() - last)))


def notify(token: str, chat_id: str, text: str) -> None:
    if not token or not chat_id:
        return
    payload = json.dumps({"chat_id": chat_id, "text": text[:4000]}).encode()
    req = urllib.request.Request(
        f"https://api.telegram.org/bot{token}/sendMessage",
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        net.request("https://api.telegram.org/bot%s/sendMessage" % token, data=payload, headers={"Content-Type": "application/json"}, method="POST", timeout=20)
    except Exception as exc:
        log.warning("telegram notify failed: %s", exc)


class Service:
    def __init__(self, settings: config.Settings | None = None):
        self.settings = settings or config.load()
        self.settings.ensure_dirs()
        self.schedule = schedule.Schedule(self.settings)
        self.store = store.Store(self.settings.db_path)
        self.pipeline = pipeline.Pipeline(
            store=self.store,
            model=drafter.GeminiClient(self.settings.gemini_api_key, self.settings.model_name),
            publisher_factory=self._publisher,
            detector=self._detector(),
            threshold=self.settings.detector_threshold,
            image_source=self._image_source(),
            word_min=self.settings.word_min,
            word_max=self.settings.word_max,
            headline_max_words=self.settings.headline_max_words,
            allowed_categories=set(self.settings.categories),
            image_min_width=self.settings.image_min_width,
            image_min_height=self.settings.image_min_height,
            image_min_bytes=self.settings.image_min_bytes,
            image_dir=str(self.settings.data_dir / "images"),
        )
        self.commands = bot.Commands(self.pipeline, self.settings.telegram_chat_id)
        self.scheduler = BackgroundScheduler(timezone="Asia/Kolkata")

    def _detector(self):
        if self.settings.detector_url:
            return detectors.HttpDetector(self.settings.detector_url)
        return detectors.ManualDetector()

    def _image_source(self):
        if self.settings.image_source.lower() == "openverse":
            return images.OpenverseSource(token=self.settings.openverse_token)
        return images.CommonsSource()

    def _publisher(self) -> publisher.AdminPublisher:
        return publisher.AdminPublisher(
            admin_url=self.settings.admin_url,
            profile_dir=self.settings.profile_dir,
            mode=self.settings.admin_mode,
            min_gap_seconds=self.settings.publish_gap_seconds,
            state_file=self.settings.profile_dir / "last_publish.json",
        )

    # ---- the tick -------------------------------------------------------
    def tick(self, now=None) -> dict:
        if self.commands.paused:
            return {"paused": True}
        targets = self.schedule.targets()
        counts = self.store.counts()
        out: dict = {"targets": targets}

        out["retried"] = self.pipeline.retry_failed()

        if counts.get(store.QUEUED, 0) < targets["queue_min"]:
            want = targets["queue_min"] - counts.get(store.QUEUED, 0)
            out["queued"] = [j.uid for j in self.pipeline.plan(limit=want)]

        waiting = counts.get(store.AWAITING_APPROVAL, 0) + counts.get(store.AWAITING_DETECTOR, 0)
        if waiting < targets["awaiting_max"]:
            queued = self.store.list([store.QUEUED], limit=1)
            if queued:
                out["drafted"] = self.pipeline.draft(queued[0].uid).state

        if not self.schedule.in_window(now) and self.settings.approval != "auto":
            out["window"] = "closed"
            return out

        remaining = gap_remaining(self.settings.profile_dir, self.settings.publish_gap_seconds)
        if remaining:
            out["gap"] = remaining
            return out

        if self.settings.approval == "auto":
            for job in self.store.list([store.AWAITING_APPROVAL], limit=1):
                self.pipeline.approve(job.uid)

        approved = self.store.list([store.APPROVED], limit=1)
        if approved:
            job = self.pipeline.publish(approved[0].uid)
            out["published"] = (job.uid, job.state, job.published_url)
        return out

    def nightly_report(self) -> None:
        counts = self.store.counts()
        lines = [f"{state}: {n}" for state, n in sorted(counts.items())]
        text = f"Publisher, end of day\nSchedule: {self.schedule.describe()}\n" + "\n".join(lines)
        failed = self.store.list([store.FAILED], limit=10)
        if failed:
            text += "\n\nFailed:\n" + "\n".join(
                f"{j.uid} {j.last_error or ''} (attempts {j.attempts})" for j in failed
            )
        notify(self.settings.telegram_token, self.settings.telegram_chat_id, text)

    # ---- run ------------------------------------------------------------
    def start(self) -> None:
        every = max(1, self.settings.tick_seconds // 60)
        self.scheduler.add_job(self.tick, "interval", minutes=every, id="tick", max_instances=1, coalesce=True)
        hour, minute = self.settings.nightly_report
        self.scheduler.add_job(
            self.nightly_report, CronTrigger(hour=hour, minute=minute, timezone="Asia/Kolkata"), id="report"
        )
        self.scheduler.start()
        log.info("scheduler started: %s", self.schedule.describe())
        bot.run(self.commands, self.settings)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    settings = config.load()
    missing = settings.missing_credentials()
    if missing:
        log.warning("missing credentials: %s", ", ".join(missing))
    Service(settings).start()


if __name__ == "__main__":
    main()
