from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import mock_admin  # noqa: E402

from publisher.publisher import AdminPublisher, Article, PublishFailed  # noqa: E402


@pytest.fixture()
def admin():
    server, state = mock_admin.serve()
    yield f"http://127.0.0.1:{server.server_address[1]}", state
    server.shutdown()


@pytest.fixture()
def image(tmp_path):
    path = tmp_path / "cover.png"
    path.write_bytes(mock_admin.GOOD_IMAGE)
    return str(path)


def _body() -> str:
    """About 500 words, which is what the drafting stage targets."""
    paragraph = (
        "Nvidia published the update at 9:30 PM IST (11:00 AM ET) on 28 December, and it is "
        "already rolling out through the company's own updater as well as the usual driver "
        "packages that laptop makers repackage for their own machines. The release notes list "
        "a fix for machines that failed to wake from sleep, a change to how the driver handles "
        "external displays, and a small number of stability fixes for recent games. Owners of "
        "older cards are not included in this round, and Nvidia says the previous branch keeps "
        "receiving security fixes for now."
    )
    return "\n\n".join([paragraph] * 5 + ["The bottom line: laptop owners should update when the driver appears in their updater."])


def _article(image_path, category="Technology"):
    return Article(
        headline="Nvidia ships a new driver for laptop GPUs",
        body=_body(),
        category=category,
        tags=["Nvidia", "Drivers"],
        image_path=image_path,
    )


def test_publish_succeeds_and_is_verified(admin, image, tmp_path):
    url, state = admin
    with AdminPublisher(url, tmp_path / "profile", mode="mock") as pub:
        result = pub.publish(_article(image))
        assert "/posts/1" in result.url
        report = pub.verify(result.url, _article(image))
    assert len(state.posts) == 1
    assert state.posts[0].title.startswith("Nvidia ships")
    assert state.posts[0].category == "Technology"
    assert report.ok, report.issues


def test_missing_category_fails_silently_and_is_caught(admin, image, tmp_path):
    url, state = admin
    with AdminPublisher(url, tmp_path / "profile", mode="mock", timeout_ms=3000) as pub:
        with pytest.raises(PublishFailed) as err:
            pub.publish(_article(image, category=""))
    assert err.value.kind == "silent"
    assert state.posts == []


def test_gap_is_refused_not_ignored(admin, image, tmp_path):
    url, state = admin
    with AdminPublisher(url, tmp_path / "profile", mode="mock") as pub:
        pub.publish(_article(image))
        with pytest.raises(PublishFailed) as err:
            pub.publish(_article(image))
    assert err.value.kind == "gap"
    assert err.value.retry_after and err.value.retry_after > 0
    assert len(state.posts) == 1


def test_gap_survives_a_restart(admin, image, tmp_path):
    url, state = admin
    profile = tmp_path / "profile"
    with AdminPublisher(url, profile, mode="mock") as pub:
        pub.publish(_article(image))
    with AdminPublisher(url, profile, mode="mock") as pub:
        assert pub.gap_remaining() > 0
        with pytest.raises(PublishFailed) as err:
            pub.publish(_article(image))
    assert err.value.kind == "gap"


def test_blank_featured_image_is_reported(admin, image, tmp_path):
    url, state = admin
    state.broken_image = True
    with AdminPublisher(url, tmp_path / "profile", mode="mock") as pub:
        result = pub.publish(_article(image))
        report = pub.verify(result.url, _article(image))
    assert not report.ok
    assert any("featured image" in issue for issue in report.issues)


def test_dry_run_publishes_nothing(admin, image, tmp_path):
    url, state = admin
    with AdminPublisher(url, tmp_path / "profile", mode="mock") as pub:
        result = pub.publish(_article(image), dry_run=True)
    assert state.posts == []
    assert result.screenshot
