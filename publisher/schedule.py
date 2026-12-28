"""The schedule, derived from one number.

`articles_per_day` decides the slot spacing (1440 / n minutes, at least 5), the
slots inside the publishing window, and the queue targets. Change the number in
the config and all three follow.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, time, timedelta, timezone

from .config import Settings

IST = timezone(timedelta(hours=5, minutes=30))


@dataclass
class Schedule:
    settings: Settings

    @property
    def per_day(self) -> int:
        return self.settings.articles_per_day

    @property
    def interval_minutes(self) -> int:
        return self.settings.interval_minutes

    def window(self) -> tuple[time, time]:
        return time(*self.settings.window_start), time(*self.settings.window_end)

    def slots(self, now: datetime | None = None) -> list[datetime]:
        """Every slot for the portal day containing `now`.

        Spaced evenly across the whole day: 15 a day is one every 96 minutes,
        5 a day is one every 288. The publishing window only decides whether an
        approved draft may go out automatically, never how many slots exist.
        """
        now = (now or datetime.now(tz=IST)).astimezone(IST)
        start, _ = portal_day(now)
        open_at, _close = self.window()
        first = datetime.combine(start.date(), open_at, tzinfo=IST)
        step = timedelta(minutes=self.interval_minutes)
        return [first + step * i for i in range(self.per_day)]

    def next_slot(self, now: datetime | None = None) -> datetime:
        now = (now or datetime.now(tz=IST)).astimezone(IST)
        for slot in self.slots(now):
            if slot >= now:
                return slot
        start, _ = portal_day(now)
        return self.slots(start + timedelta(days=1))[0]

    def in_window(self, now: datetime | None = None) -> bool:
        now = (now or datetime.now(tz=IST)).astimezone(IST)
        open_at, close_at = self.window()
        return open_at <= now.time() <= close_at

    def targets(self) -> dict[str, int]:
        """How many to keep queued and how many may wait for a human."""
        return {
            "queue_min": self.settings.queue_ahead,
            "queue_max": max(self.settings.queue_ahead, self.settings.queue_ahead * 2),
            "awaiting_max": self.settings.max_awaiting_approval,
            "per_day": self.per_day,
        }

    def describe(self) -> str:
        open_at, close_at = self.window()
        return (
            f"{self.per_day}/day, a slot every {self.interval_minutes} min between "
            f"{open_at.strftime('%H:%M')} and {close_at.strftime('%H:%M')} IST; "
            f"queue {self.settings.queue_ahead}, up to {self.settings.max_awaiting_approval} awaiting approval"
        )


def portal_day(now: datetime, day_start: time = time(5, 30)) -> tuple[datetime, datetime]:
    now = now.astimezone(IST)
    start = datetime.combine(now.date(), day_start, tzinfo=IST)
    if now < start:
        start -= timedelta(days=1)
    return start, start + timedelta(days=1)
