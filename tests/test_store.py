from __future__ import annotations

import pytest

from publisher import store


@pytest.fixture()
def db(tmp_path):
    s = store.Store(tmp_path / "test.db")
    yield s
    s.close()


def test_create_and_get(db):
    job = db.create_job("https://example.com/a", "A story", "2026-12-28T09:00:00+05:30")
    assert job.state == store.QUEUED
    assert job.attempts == 0
    again = db.get(job.uid)
    assert again.source_url == "https://example.com/a"
    assert again.tags == []


def test_happy_path(db):
    job = db.create_job("https://example.com/a", "A story")
    db.transition(job.uid, store.DRAFTED, headline="Something happened", body="Body")
    db.transition(job.uid, store.AWAITING_DETECTOR)
    db.transition(job.uid, store.AWAITING_APPROVAL, detector_score=12)
    db.transition(job.uid, store.APPROVED)
    db.transition(job.uid, store.PUBLISHING)
    done = db.transition(job.uid, store.PUBLISHED, published_url="https://site.test/p/1")
    assert done.state == store.PUBLISHED
    assert done.published_url == "https://site.test/p/1"


def test_illegal_transition_is_refused(db):
    job = db.create_job("https://example.com/b")
    with pytest.raises(store.InvalidTransition):
        db.transition(job.uid, store.PUBLISHED)


def test_terminal_states_are_terminal(db):
    job = db.create_job("https://example.com/c")
    db.transition(job.uid, store.REJECTED)
    with pytest.raises(store.InvalidTransition):
        db.transition(job.uid, store.APPROVED)


def test_failure_counts_attempts_and_can_requeue(db):
    job = db.create_job("https://example.com/d")
    failed = db.transition(job.uid, store.FAILED, last_error="selector missing")
    assert failed.attempts == 1
    assert failed.last_error == "selector missing"
    again = db.transition(job.uid, store.QUEUED)
    assert again.state == store.QUEUED


def test_events_are_recorded(db):
    job = db.create_job("https://example.com/e")
    db.transition(job.uid, store.DRAFTED, headline="H")
    kinds = [r["kind"] for r in db.events(job.uid)]
    assert kinds[0] == "created"
    assert "state:drafted" in kinds


def test_tags_round_trip(db):
    job = db.create_job("https://example.com/f")
    db.update(job.uid, tags=["AI", "Security"])
    assert db.get(job.uid).tags == ["AI", "Security"]


def test_counts_and_listing(db):
    a = db.create_job("https://example.com/g")
    db.create_job("https://example.com/h")
    db.transition(a.uid, store.REJECTED)
    assert db.counts() == {"queued": 1, "rejected": 1}
    assert len(db.list([store.QUEUED])) == 1
    assert len(db.list()) == 2


def test_survives_reopen(tmp_path):
    path = tmp_path / "persist.db"
    s = store.Store(path)
    job = s.create_job("https://example.com/i", "Persisted")
    s.close()
    s2 = store.Store(path)
    assert s2.get(job.uid).source_title == "Persisted"
    s2.close()
