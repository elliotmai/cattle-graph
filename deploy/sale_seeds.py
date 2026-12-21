#!/usr/bin/env python3
"""Queue the animals on GalaxyFarm's sale lots that the catalog does not hold.

GalaxyFarm (cattle sale prospects) reads auction pages and keeps each lot's
registration number. `/api/cron/crawl-queue` there answers with the ones the
catalog is missing; this puts them at the front of the right breed's frontier,
so a sale's animals get their pedigrees without anybody typing a number.

    GF_URL=https://galaxyfarm.netlify.app GF_CRON_KEY=... \
        ./deploy/sale_seeds.py

Idempotent: a number already in a frontier is left alone, and once the crawl
has an animal GalaxyFarm stops listing it. Runs daily from cattle-refresh.
"""
from __future__ import annotations

import json
import os
import sqlite3
import sys
import urllib.request

APP_DIR = os.environ.get("APP_DIR", os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
PRIORITY = 5  # ahead of the sweep (-1) and ordinary pedigree work (0)


def fetch(url: str, key: str) -> list[dict]:
    req = urllib.request.Request(
        url.rstrip("/") + "/api/cron/crawl-queue",
        headers={"authorization": f"Bearer {key}", "user-agent": "cattle-graph-sale-seeds"},
    )
    with urllib.request.urlopen(req, timeout=120) as response:  # noqa: S310 (our own site)
        return json.load(response).get("requests", [])


def queue(requests: list[dict], app_dir: str = APP_DIR) -> dict[str, int]:
    """Insert each request into frontier_<lane>.db. Returns new rows per lane."""
    added: dict[str, int] = {}
    by_lane: dict[str, list[tuple[str, str]]] = {}
    for item in requests:
        lane = str(item.get("lane") or "")
        seed = str(item.get("seed") or "")
        association, _, reg = seed.partition(":")
        if lane and association and reg and lane.replace("_", "").isalnum():
            by_lane.setdefault(lane, []).append((association, reg))
    for lane, rows in by_lane.items():
        path = os.path.join(app_dir, f"frontier_{lane}.db")
        if not os.path.exists(path):
            print(f"frontier_{lane}.db is not on this box; skipped {len(rows)}", file=sys.stderr)
            continue
        con = sqlite3.connect(path, timeout=60)
        with con:
            before = con.total_changes
            con.executemany(
                "INSERT OR IGNORE INTO queue (association, reg_number, depth, priority, "
                "discovered_from, updated_at) VALUES (?, ?, 0, ?, 'sale-lot', datetime('now'))",
                [(a, r, PRIORITY) for a, r in rows],
            )
            added[lane] = con.total_changes - before
        con.close()
    return added


def main() -> int:
    url = os.environ.get("GF_URL", "").strip()
    key = os.environ.get("GF_CRON_KEY", "").strip()
    if not url or not key:
        print("GF_URL and GF_CRON_KEY are not set; nothing to do", file=sys.stderr)
        return 0
    requests = fetch(url, key)
    added = queue(requests)
    print(f"{len(requests)} sale animals missing; new in frontiers: {added}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
