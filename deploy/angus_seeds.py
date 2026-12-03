#!/usr/bin/env python3
"""List every Angus number the crawled breeds cite, as herdbook lookups.

angus.org blocks crawlers, but herdbook.org (ASA) carries each Angus animal
that appears in a Simmental pedigree -- the AI sires behind SimAngus above all
-- under its own ASA number, with its pedigree. Looking those up by their
Angus number ("USAAN13054003") fills in the Angus side of the graph from a
source we already crawl. Numbers herdbook does not know are simply skipped by
the crawler.

Reads the data_*.jsonl files (no database needed) and prints one
`SIMM:USAAN<reg>` line per distinct Angus number, ready for --seeds-file:

    ./deploy/angus_seeds.py > /tmp/angus_seeds.txt
    sudo -u ubuntu .venv/bin/python crawl.py --association SIMM \\
        --db frontier_ANGUSHB.db --seeds-file /tmp/angus_seeds.txt --add-seeds-only

Or queue them straight into the Angus lane's frontier, skipping numbers it
already has. cattle-refresh runs this daily, so every Angus animal any breed's
pedigree cites -- including the parents of Angus animals herdbook returns --
joins the lane as the other crawls find it:

    ./deploy/angus_seeds.py --queue frontier_ANGUSHB.db
"""
from __future__ import annotations

import glob
import json
import os
import sqlite3
import sys

APP_DIR = os.environ.get("APP_DIR", os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def angus_refs(rec: dict):
    for key in ("sire", "dam"):
        p = rec.get(key) or {}
        if (p.get("association") or "").upper() == "ANGUS" and p.get("regNumber"):
            yield p["regNumber"]
        for x in p.get("cross_refs") or []:
            if (x.get("association") or "").upper() == "ANGUS":
                yield x.get("regNumber")
    for x in rec.get("cross_refs") or []:
        if (x.get("association") or "").upper() == "ANGUS":
            yield x.get("regNumber")


def main() -> int:
    seen: set[str] = set()
    for path in sorted(glob.glob(os.path.join(APP_DIR, "data_*.jsonl"))):
        with open(path, encoding="utf-8") as f:
            for line in f:
                if '"ANGUS"' not in line:
                    continue
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                for reg in angus_refs(rec):
                    reg = str(reg or "").strip()
                    # Angus numbers run to eight digits; longer ones are
                    # another registry's number misfiled, and cost a lookup each.
                    if reg.isdigit() and len(reg) <= 8:
                        seen.add(reg)
    if len(sys.argv) == 3 and sys.argv[1] == "--queue":
        db = sys.argv[2] if os.path.isabs(sys.argv[2]) else os.path.join(APP_DIR, sys.argv[2])
        if not os.path.exists(db):
            raise SystemExit(f"{db}: no such frontier")
        con = sqlite3.connect(db, timeout=60)
        with con:
            before = con.total_changes
            con.executemany(
                "INSERT OR IGNORE INTO queue (association, reg_number, depth, discovered_from, updated_at) "
                "VALUES ('SIMM', ?, 0, 'angus-seeds', datetime('now'))",
                [(f"USAAN{reg}",) for reg in seen])
            added = con.total_changes - before
        con.close()
        print(f"{len(seen)} Angus numbers cited, {added} new to the lane", file=sys.stderr)
        return 0
    for reg in sorted(seen, key=int):
        print(f"SIMM:USAAN{reg}")
    print(f"{len(seen)} Angus numbers", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
