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
        --db frontier_SIMM.db --seeds-file /tmp/angus_seeds.txt --add-seeds-only
"""
from __future__ import annotations

import glob
import json
import os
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
                    if reg.isdigit():
                        seen.add(reg)
    for reg in sorted(seen, key=int):
        print(f"SIMM:USAAN{reg}")
    print(f"{len(seen)} Angus numbers", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
