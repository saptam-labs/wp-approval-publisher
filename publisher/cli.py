"""Small operator CLI: inspect and drive the queue without the bot.

    python -m publisher.cli init
    python -m publisher.cli add --url https://... --title "..." --published 2026-12-28T09:10+05:30
    python -m publisher.cli list --state queued
    python -m publisher.cli show <uid>
    python -m publisher.cli log <uid>
    python -m publisher.cli stats
"""

from __future__ import annotations

import argparse
import json
import sys

from . import config, store


def _open() -> store.Store:
    settings = config.load()
    settings.ensure_dirs()
    return store.Store(settings.db_path)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="publisher")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("init", help="create the database and data directories")
    sub.add_parser("stats", help="counts by state")

    add = sub.add_parser("add", help="queue a story")
    add.add_argument("--url")
    add.add_argument("--title")
    add.add_argument("--published")

    lst = sub.add_parser("list", help="list jobs")
    lst.add_argument("--state", action="append")
    lst.add_argument("--limit", type=int, default=20)

    show = sub.add_parser("show", help="show one job as JSON")
    show.add_argument("uid")

    log = sub.add_parser("log", help="show a job's event log")
    log.add_argument("uid")

    args = parser.parse_args(argv)
    db = _open()

    if args.cmd == "init":
        print(f"database ready at {db.path}")
        return 0
    if args.cmd == "stats":
        print(json.dumps(db.counts(), indent=2, sort_keys=True))
        return 0
    if args.cmd == "add":
        job = db.create_job(args.url, args.title, args.published)
        print(job.uid)
        return 0
    if args.cmd == "list":
        for job in db.list(args.state, args.limit):
            print(f"{job.uid}  {job.state:<18} {job.headline or job.source_title or '-'}")
        return 0
    if args.cmd == "show":
        job = db.get(args.uid)
        print(json.dumps(job.__dict__, indent=2, default=str))
        return 0
    if args.cmd == "log":
        for row in db.events(args.uid):
            print(f"{row['ts']}  {row['kind']:<22} {row['detail'] or ''}")
        return 0
    return 2


if __name__ == "__main__":
    sys.exit(main())
