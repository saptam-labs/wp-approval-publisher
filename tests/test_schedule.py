from __future__ import annotations

from datetime import datetime

import pytest

from publisher import config, schedule


def settings_from(tmp_path, **service):
    values = {
        "articles_per_day": "15",
        "queue_ahead": "2",
        "max_awaiting_approval": "5",
        "approval": "all",
        "publish_window_start": "05:30",
        "publish_window_end": "23:30",
        "publish_gap_seconds": "420",
        "tick_seconds": "300",
    }
    values.update({k: str(v) for k, v in service.items()})
    body = "[service]\n" + "\n".join(f"{k} = {v}" for k, v in values.items())
    body += "\n\n[rules]\nword_min = 300\nword_max = 900\ndetector_threshold = 25\ncategories = Technology, AI\n"
    path = tmp_path / "publisher.ini"
    path.write_text(body)
    return config.load(path)


NOW = datetime.fromisoformat("2026-12-28T09:00:00+05:30")


def test_fifteen_a_day_means_ninety_six_minute_slots(tmp_path):
    s = settings_from(tmp_path, articles_per_day=15)
    sch = schedule.Schedule(s)
    assert sch.interval_minutes == 96
    slots = sch.slots(NOW)
    assert len(slots) == 15
    assert slots[1] - slots[0] == __import__("datetime").timedelta(minutes=96)


def test_five_a_day_changes_the_slots_without_a_code_edit(tmp_path):
    s = settings_from(tmp_path, articles_per_day=5)
    sch = schedule.Schedule(s)
    assert sch.interval_minutes == 288
    slots = sch.slots(NOW)
    assert len(slots) == 5
    assert slots[0].hour == 5 and slots[0].minute == 30


def test_thirty_a_day_changes_the_slots_again(tmp_path):
    s = settings_from(tmp_path, articles_per_day=30)
    sch = schedule.Schedule(s)
    assert sch.interval_minutes == 48
    assert len(sch.slots(NOW)) == 30


def test_queue_targets_follow_the_config(tmp_path):
    s = settings_from(tmp_path, queue_ahead=4, max_awaiting_approval=9)
    targets = schedule.Schedule(s).targets()
    assert targets["queue_min"] == 4
    assert targets["queue_max"] == 8
    assert targets["awaiting_max"] == 9
    assert targets["per_day"] == 15


def test_report_text_states_the_schedule(tmp_path):
    s = settings_from(tmp_path, articles_per_day=10)
    text = schedule.Schedule(s).describe()
    assert "10/day" in text and "144 min" in text


def test_window_and_next_slot(tmp_path):
    s = settings_from(tmp_path, articles_per_day=15, publish_window_start="05:30", publish_window_end="23:30")
    sch = schedule.Schedule(s)
    assert sch.in_window(NOW)
    assert not sch.in_window(datetime.fromisoformat("2026-12-28T23:45:00+05:30"))
    nxt = sch.next_slot(NOW)  # 05:30, 07:06, 08:42, 10:18
    assert (nxt.hour, nxt.minute) == (10, 18)


def test_other_settings_are_read_from_the_same_file(tmp_path):
    s = settings_from(tmp_path, articles_per_day=8)
    assert s.word_min == 300
    assert s.word_max == 900
    assert s.detector_threshold == 25
    assert s.categories == ("Technology", "AI")
    assert s.publish_gap_seconds == 420


def test_tick_uses_the_configured_targets(tmp_path):
    """The service, not just the schedule object, follows the config."""
    from publisher import service as service_mod
    from publisher import store

    s = settings_from(tmp_path, articles_per_day=6, queue_ahead=1, max_awaiting_approval=2)
    s = config.Settings(**{**s.__dict__, "db_path": tmp_path / "svc.db", "data_dir": tmp_path, "profile_dir": tmp_path})
    svc = service_mod.Service(s)
    planned: list[int] = []

    class FakePipeline:
        store = svc.store

        def retry_failed(self):
            return []

        def plan(self, limit):
            planned.append(limit)
            return []

        def draft(self, uid):
            raise AssertionError("should not draft with an empty queue")

    svc.pipeline = FakePipeline()
    svc.commands.pipeline = svc.pipeline
    out = svc.tick(NOW)
    assert out["targets"]["queue_min"] == 1
    assert planned == [1]
    assert svc.schedule.interval_minutes == 240
    svc.store.close()
