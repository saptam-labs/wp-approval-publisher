"""End-to-end on the mock admin: source to published page, with a fake model.

Real Playwright, real HTTP, real SQLite. Only the model and the detector are
stand-ins, because they need credentials the deploy supplies.

    python3 tools/e2e.py
"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import mock_admin  # noqa: E402
from publisher import pipeline, store  # noqa: E402
from publisher.publisher import AdminPublisher  # noqa: E402

BODY = "\n\n".join(
    [
        "Nvidia published a driver update at 9:30 PM IST (11:00 AM ET) on 28 December, and it is "
        "rolling out through the company's own updater now, alongside the packages that laptop "
        "makers repackage for their own machines.",
        "The release notes list a fix for laptops that failed to wake from sleep, a change to how "
        "external displays are handled, and stability fixes for recent games.",
        "Owners of older cards are not included in this round. Nvidia says the previous branch "
        "keeps receiving security fixes for now, and the company has not said when the older "
        "cards will see the same fixes.",
    ]
    * 6
    + ["The bottom line: laptop owners should update when the driver appears in their updater."]
)


class FakeModel:
    def complete(self, system_instruction: str, parts: list[str]) -> str:
        return json.dumps(
            {
                "headline": "Nvidia ships a driver update for laptop GPUs",
                "body": BODY,
                "category": "Technology",
                "tags": ["Nvidia", "Drivers", "Laptops"],
                "image_query": "Nvidia graphics card",
                "event_time_line": "9:30 PM IST (11:00 AM ET)",
            }
        )


class FixedDetector:
    def score(self, text: str) -> int:
        return 11


def main() -> None:
    server, state = mock_admin.serve()
    admin_url = f"http://127.0.0.1:{server.server_address[1]}"
    workdir = Path(tempfile.mkdtemp(prefix="e2e-"))
    image = workdir / "cover.png"
    image.write_bytes(mock_admin.GOOD_IMAGE)

    db = store.Store(workdir / "e2e.db")

    def factory() -> AdminPublisher:
        return AdminPublisher(admin_url, workdir / "profile", mode="mock", state_file=workdir / "last.json")

    pipe = pipeline.Pipeline(
        store=db,
        model=FakeModel(),
        publisher_factory=factory,
        detector=FixedDetector(),
        fetch=lambda url: "Nvidia released a driver update for laptop GPUs on 28 December.",
    )

    job = db.create_job("https://example.com/nvidia-driver", "Nvidia driver update")
    print(f"1. queued          {job.uid}")
    job = pipe.draft(job.uid)
    print(f"2. drafted         {job.state} score={job.detector_score} headline={job.headline!r}")
    if job.state == store.AWAITING_IMAGE:
        job = pipe.attach_image(job.uid, str(image), "Test fixture / CC0")
    job = pipe.approve(job.uid)
    print(f"3. approved        {job.state}")
    job = pipe.publish(job.uid)
    print(f"4. published       {job.state} url={job.published_url}")
    print(f"   mock site posts: {len(state.posts)} | title on page: {state.posts[0].title!r}")

    print("\nevent log:")
    for row in db.events(job.uid):
        print(f"  {row['ts']}  {row['kind']:<22} {(row['detail'] or '')[:90]}")

    # a second publish straight away must be refused by the gap
    job2 = db.create_job("https://example.com/second", "Second story")
    job2 = pipe.draft(job2.uid)
    if job2.state == store.AWAITING_IMAGE:
        job2 = pipe.attach_image(job2.uid, str(image), "Test fixture / CC0")
    job2 = pipe.approve(job2.uid)
    job2 = pipe.publish(job2.uid)
    print(f"\n5. second publish  {job2.state} error={job2.last_error}")
    print(f"   mock site posts: {len(state.posts)} (must still be 1)")
    server.shutdown()


if __name__ == "__main__":
    main()
