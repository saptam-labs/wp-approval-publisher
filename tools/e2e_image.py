"""End to end with a real image: Commons search, download, publish on the mock.

    python3 tools/e2e_image.py "Nvidia graphics card"

Only the model and the detector are fakes; the image search, the download, the
browser and the database are real.
"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import mock_admin  # noqa: E402
from publisher import images, pipeline, store  # noqa: E402
from publisher.publisher import AdminPublisher  # noqa: E402

BODY = "\n\n".join(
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
    def __init__(self, query: str):
        self.query = query

    def complete(self, system_instruction: str, parts: list[str]) -> str:
        return json.dumps(
            {
                "headline": "Nvidia ships a driver update for laptop GPUs",
                "body": BODY,
                "category": "Technology",
                "tags": ["Nvidia", "Drivers"],
                "image_query": self.query,
                "event_time_line": "9:30 PM IST (11:00 AM ET)",
            }
        )


class FixedDetector:
    def score(self, text: str) -> int:
        return 9


def main() -> None:
    query = sys.argv[1] if len(sys.argv) > 1 else "Nvidia graphics card"
    server, state = mock_admin.serve()
    admin_url = f"http://127.0.0.1:{server.server_address[1]}"
    work = Path(tempfile.mkdtemp(prefix="e2e-img-"))
    db = store.Store(work / "e2e.db")

    pipe = pipeline.Pipeline(
        store=db,
        model=FakeModel(query),
        publisher_factory=lambda: AdminPublisher(admin_url, work / "profile", mode="mock", state_file=work / "last.json"),
        detector=FixedDetector(),
        fetch=lambda url: "Nvidia released a driver update.",
        image_dir=str(work / "images"),
    )
    job = db.create_job("https://example.com/nvidia", "Nvidia driver update")
    job = pipe.draft(job.uid)
    print(f"state after draft: {job.state}")
    if job.state == store.AWAITING_IMAGE:
        print(f"refused: {job.last_error}")
        print("this is the correct outcome when no CC0 photo matches: a human supplies one")
        server.shutdown()
        return
    print(f"image: {job.image_path} ({Path(job.image_path).stat().st_size // 1024} KB)")
    print(f"credit: {job.image_credit}")
    job = pipe.approve(job.uid)
    job = pipe.publish(job.uid)
    print(f"published: {job.state} {job.published_url}")
    print(f"mock posts: {len(state.posts)} | image bytes sent: {state.posts[0].image_bytes // 1024} KB")
    server.shutdown()


if __name__ == "__main__":
    main()
