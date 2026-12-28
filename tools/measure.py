"""Measure the memory a publish cycle actually costs.

Runs one publish against the mock admin and samples the resident memory of the
whole process tree (this Python process plus every Chromium process it starts)
every 200 ms, then reports the peak.

    python3 tools/measure.py
"""

from __future__ import annotations

import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import mock_admin  # noqa: E402
from publisher.publisher import AdminPublisher, Article  # noqa: E402


def process_tree_rss_kb(root_pid: int) -> int:
    out = subprocess.run(["ps", "-eo", "pid,ppid,rss", "--no-headers"], capture_output=True, text=True).stdout
    rows = []
    for line in out.splitlines():
        parts = line.split()
        if len(parts) >= 3:
            rows.append((int(parts[0]), int(parts[1]), int(parts[2])))
    children: dict[int, list[int]] = {}
    rss: dict[int, int] = {}
    for pid, ppid, kb in rows:
        children.setdefault(ppid, []).append(pid)
        rss[pid] = kb
    total = 0
    stack = [root_pid]
    seen = set()
    while stack:
        pid = stack.pop()
        if pid in seen:
            continue
        seen.add(pid)
        total += rss.get(pid, 0)
        stack.extend(children.get(pid, []))
    return total


def main() -> None:
    server, state = mock_admin.serve()
    admin_url = f"http://127.0.0.1:{server.server_address[1]}"
    workdir = Path(tempfile.mkdtemp(prefix="measure-"))
    image = workdir / "cover.png"
    image.write_bytes(mock_admin.GOOD_IMAGE)

    body = "\n\n".join(
        [
            "Nvidia published the update at 9:30 PM IST (11:00 AM ET) on 28 December, and it is already "
            "rolling out through the company's own updater as well as the driver packages that laptop "
            "makers repackage for their own machines. The release notes list a fix for machines that "
            "failed to wake from sleep, a change to how the driver handles external displays, and a "
            "number of stability fixes for recent games."
        ]
        * 5
        + ["The bottom line: laptop owners should update when the driver appears in their updater."]
    )
    article = Article(
        headline="Nvidia ships a new driver for laptop GPUs",
        body=body,
        category="Technology",
        tags=["Nvidia", "Drivers"],
        image_path=str(image),
    )

    peak = {"kb": 0}
    stop = threading.Event()

    def sample() -> None:
        while not stop.is_set():
            peak["kb"] = max(peak["kb"], process_tree_rss_kb(0) if False else process_tree_rss_kb(__import__("os").getpid()))
            time.sleep(0.2)

    baseline = process_tree_rss_kb(__import__("os").getpid())
    t = threading.Thread(target=sample, daemon=True)
    t.start()
    started = time.time()
    with AdminPublisher(admin_url, workdir / "profile", mode="mock") as pub:
        result = pub.publish(article)
        report = pub.verify(result.url, article)
    elapsed = time.time() - started
    stop.set()
    t.join(timeout=2)

    print(f"baseline (python only):      {baseline/1024:.0f} MB")
    print(f"peak (python + chromium):    {peak['kb']/1024:.0f} MB")
    print(f"publish cycle wall time:     {elapsed:.1f}s")
    print(f"verification:                {'ok' if report.ok else report.issues}")
    server.shutdown()


if __name__ == "__main__":
    main()
