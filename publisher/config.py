"""One config file, everything tunable, no constants about volume or schedule.

Settings are read from an INI file (default `config/publisher.ini`, override with
PUBLISHER_CONFIG). Secrets are never in the file: they come from the environment.

Change `articles_per_day` and the slots, the queue targets and the report all
follow. Nothing about the workload is hardcoded.
"""

from __future__ import annotations

import configparser
import os
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_CONFIG = Path(os.environ.get("PUBLISHER_CONFIG", "config/publisher.ini"))

FALLBACK = {
    "service": {
        "articles_per_day": "15",
        "queue_ahead": "2",
        "max_awaiting_approval": "5",
        "approval": "all",
        "publish_window_start": "05:30",
        "publish_window_end": "23:59",
        "publish_gap_seconds": "420",
        "tick_seconds": "300",
        "nightly_report": "22:00",
    },
    "rules": {
        "word_min": "380",
        "word_max": "700",
        "headline_max_words": "18",
        "detector_threshold": "20",
        "categories": "Technology, Gaming, AI",
    },
    "model": {"provider": "gemini", "name": "gemini-2.5-flash"},
    "images": {"source": "commons", "min_width": "640", "min_height": "360", "min_bytes": "15000"},
    "admin": {"mode": "mock", "url": "", "site_url": "", "dry_run": "true"},
    "storage": {"data_dir": "var", "db_path": "var/publisher.db", "profile_dir": "var/browser-profile"},
}


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def _clock(value: str) -> tuple[int, int]:
    hour, _, minute = value.partition(":")
    return int(hour or 0), int(minute or 0)


@dataclass(frozen=True)
class Settings:
    # service
    articles_per_day: int = 15
    queue_ahead: int = 2
    max_awaiting_approval: int = 5
    approval: str = "all"  # "all" or "auto"
    window_start: tuple[int, int] = (5, 30)
    window_end: tuple[int, int] = (23, 59)
    publish_gap_seconds: int = 420
    tick_seconds: int = 300
    nightly_report: tuple[int, int] = (22, 0)

    # rules
    word_min: int = 380
    word_max: int = 700
    headline_max_words: int = 18
    detector_threshold: int = 20
    categories: tuple[str, ...] = ("Technology", "Gaming", "AI")

    # model and images
    model_provider: str = "gemini"
    model_name: str = "gemini-2.5-flash"
    image_source: str = "commons"
    image_min_width: int = 640
    image_min_height: int = 360
    image_min_bytes: int = 15000

    # admin and storage
    admin_mode: str = "mock"
    admin_url: str = ""
    site_url: str = ""
    dry_run: bool = True
    data_dir: Path = field(default_factory=lambda: Path("var"))
    db_path: Path = field(default_factory=lambda: Path("var/publisher.db"))
    profile_dir: Path = field(default_factory=lambda: Path("var/browser-profile"))

    # secrets, environment only
    telegram_token: str = ""
    telegram_chat_id: str = ""
    gemini_api_key: str = ""
    openverse_token: str = ""
    detector_url: str = ""

    def ensure_dirs(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.profile_dir.mkdir(parents=True, exist_ok=True)

    def missing_credentials(self) -> list[str]:
        missing = []
        if not self.telegram_token:
            missing.append("TELEGRAM_BOT_TOKEN")
        if not self.gemini_api_key:
            missing.append("GEMINI_API_KEY")
        return missing

    @property
    def interval_minutes(self) -> int:
        """Slot spacing derived from the daily number, never a fixed list."""
        return max(5, 1440 // max(1, self.articles_per_day))


def load(path: Path | str | None = None) -> Settings:
    parser = configparser.ConfigParser()
    for section, values in FALLBACK.items():
        parser[section] = dict(values)
    target = Path(path) if path else DEFAULT_CONFIG
    if target.exists():
        parser.read(target)

    def get(section: str, key: str) -> str:
        return parser.get(section, key, fallback=FALLBACK.get(section, {}).get(key, "")).strip()

    def get_int(section: str, key: str) -> int:
        try:
            return int(get(section, key))
        except ValueError:
            return int(FALLBACK[section][key])

    def get_bool(section: str, key: str) -> bool:
        return get(section, key).lower() in {"1", "true", "yes", "on"}

    return Settings(
        articles_per_day=max(1, get_int("service", "articles_per_day")),
        queue_ahead=max(0, get_int("service", "queue_ahead")),
        max_awaiting_approval=max(1, get_int("service", "max_awaiting_approval")),
        approval=get("service", "approval").lower() or "all",
        window_start=_clock(get("service", "publish_window_start")),
        window_end=_clock(get("service", "publish_window_end")),
        publish_gap_seconds=max(0, get_int("service", "publish_gap_seconds")),
        tick_seconds=max(30, get_int("service", "tick_seconds")),
        nightly_report=_clock(get("service", "nightly_report")),
        word_min=get_int("rules", "word_min"),
        word_max=get_int("rules", "word_max"),
        headline_max_words=get_int("rules", "headline_max_words"),
        detector_threshold=get_int("rules", "detector_threshold"),
        categories=tuple(c.strip() for c in get("rules", "categories").split(",") if c.strip()),
        model_provider=get("model", "provider"),
        model_name=get("model", "name"),
        image_source=get("images", "source"),
        image_min_width=get_int("images", "min_width"),
        image_min_height=get_int("images", "min_height"),
        image_min_bytes=get_int("images", "min_bytes"),
        admin_mode=get("admin", "mode"),
        admin_url=get("admin", "url"),
        site_url=get("admin", "site_url"),
        dry_run=get_bool("admin", "dry_run"),
        data_dir=Path(get("storage", "data_dir")),
        db_path=Path(get("storage", "db_path")),
        profile_dir=Path(get("storage", "profile_dir")),
        telegram_token=_env("TELEGRAM_BOT_TOKEN"),
        telegram_chat_id=_env("TELEGRAM_CHAT_ID"),
        gemini_api_key=_env("GEMINI_API_KEY"),
        openverse_token=_env("OPENVERSE_TOKEN"),
        detector_url=_env("DETECTOR_URL"),
    )
