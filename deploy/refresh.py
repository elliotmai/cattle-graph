#!/usr/bin/env python3
"""Re-open a finished breed so the crawl picks up animals registered since.

A finished frontier never looks again: every animal is `done`, so a calf
registered last week is invisible until something points at it. New calves
hang off parents that are still breeding, so this re-queues exactly those:

  * the sire and dam of every animal born in the last --years (default 3),
  * and those young animals themselves, since they are the next parents.

Re-crawling a parent re-reads its progeny tab (DigitalBeef), which queues any
calf the frontier has not seen. Herdbook (SIMM) shows no progeny, so for
numeric registries the script also queues the next --ahead registration
numbers past the highest one seen; numbers that do not exist cost one request
and are skipped.

Steers are never added: crawl@ runs with --skip-steers, which drops them
before they are written, and the loader skips them again.

    ./deploy/refresh.py CHIA MAINE SHORT --dry-run
    ./deploy/refresh.py MAINE SHORT          # then: systemctl restart crawl@MAINE crawl@SHORT

Re-crawled animals append a second line to data_<CODE>.jsonl; the loader keys
on registration, so they update in place rather than duplicating.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import sys
from datetime import date, datetime, timezone

APP_DIR = os.environ.get("APP_DIR", os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def scan(code: str, years: int):
    """Return (regs to re-queue, highest numeric reg) from data_<code>.jsonl."""
    cutoff = date.today().replace(year=date.today().year - years).isoformat()
    requeue: set[str] = set()
    nums: list[int] = []
    path = os.path.join(APP_DIR, f"data_{code}.jsonl")
    with open(path, encoding="utf-8") as f:
        for line in f:
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            reg = str(rec.get("regNumber") or "")
            if reg.isdigit():
                nums.append(int(reg))
            if (rec.get("dob") or "") < cutoff or (rec.get("sex") or "").upper() == "S":
                continue
            requeue.add(reg)
            for key in ("sire", "dam"):
                p = rec.get(key) or {}
                if (p.get("association") or "").upper() == code and p.get("regNumber"):
                    requeue.add(str(p["regNumber"]))
    requeue.discard("")
    return requeue, top_number(nums)


def top_number(nums: list[int], gap: int = 50_000) -> int:
    """The highest registration number, ignoring stray far-off ones.

    A breed's numbers run densely; a lone number millions above the rest is
    another registry's number misfiled (Maine-Anjou had one at 42 million
    over a top near 571,000). Walk down from the top past any of the last
    few numbers that sit more than `gap` above the next one, so the
    look-ahead starts where the breed really is.
    """
    if not nums:
        return 0
    v = sorted(set(nums))
    stray = max(5, len(v) // 1000)   # never trim more than a handful
    i = len(v) - 1
    while i > 0 and len(v) - i <= stray and v[i] - v[i - 1] > gap:
        i -= 1
    return v[i]


def refresh(code: str, years: int, ahead: int, dry_run: bool) -> dict:
    regs, top = scan(code, years)
    db = sqlite3.connect(os.path.join(APP_DIR, f"frontier_{code}.db"))
    now = datetime.now(timezone.utc).isoformat()
    reopened = 0
    if not dry_run:
        with db:
            for reg in regs:
                cur = db.execute(
                    "UPDATE queue SET status='pending', attempts=0, updated_at=? "
                    "WHERE association=? AND reg_number=? AND status='done'",
                    (now, code, reg))
                reopened += cur.rowcount
    else:
        reopened = len(regs)

    new_numbers = 0
    numeric = top > 0 and ahead > 0
    if numeric:
        rows = [(code, str(n), 0, now) for n in range(top + 1, top + ahead + 1)]
        if not dry_run:
            with db:
                before = db.total_changes
                db.executemany(
                    "INSERT OR IGNORE INTO queue (association, reg_number, depth, updated_at) "
                    "VALUES (?,?,?,?)", rows)
                new_numbers = db.total_changes - before
        else:
            new_numbers = len(rows)
    return {"breed": code, "reopened": reopened, "new_numbers": new_numbers,
            "highest_numeric_reg": top or None}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("breeds", nargs="+", help="Association codes, e.g. MAINE SHORT")
    ap.add_argument("--years", type=int, default=3,
                    help="Animals born within this many years count as recent (default 3).")
    ap.add_argument("--ahead", type=int, default=3000,
                    help="Numeric registries: queue this many numbers past the highest "
                         "seen (default 3000; 0 to skip).")
    ap.add_argument("--dry-run", action="store_true", help="Count only; change nothing.")
    args = ap.parse_args()
    for code in args.breeds:
        code = code.upper()
        if not re.fullmatch(r"[A-Z]+", code):
            print(f"skip {code!r}: not an association code", file=sys.stderr)
            continue
        try:
            print(json.dumps(refresh(code, args.years, args.ahead, args.dry_run)))
        except FileNotFoundError as e:
            print(f"skip {code}: {e}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
