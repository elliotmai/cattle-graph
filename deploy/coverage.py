#!/usr/bin/env python3
"""Estimate how much of a breed's registry the crawl has, by sampling.

Pedigree-following reaches every animal connected to the crawl through a sire,
a dam or a listed calf. An animal with no registered relatives in that web is
never reached. This measures how many such animals there are instead of
guessing:

  1. Read the registration numbers already crawled (data_<CODE>.jsonl) and
     find the range they span, per prefix ("MA430053" is prefix MA).
  2. Pick --sample random numbers in that range that we do NOT have.
  3. Look each one up once (crawl.py, --max-depth 0, its own frontier).
  4. found / sampled is the share of unknown numbers that are real animals.
     Times the unknown numbers in the range, that estimates what is missing.

Every animal the probe finds is written to data_<CODE>.jsonl like any other,
and queued in the breed's own frontier so its crawler follows its relatives:
the probe both measures the gap and starts filling it.

A breed with a real gap gets a full sweep: --sweep queues every unknown number
in the range into the breed's own frontier at priority -1. The crawler always
takes pedigree work (priority 0) first, so the sweep runs in its spare time,
on the same lane and at the same pace, and never doubles the load on the site.
A finished breed's crawler, which otherwise sits idle, spends its days on it.

    ./deploy/coverage.py MAINE --sample 300           # plan and run
    ./deploy/coverage.py MAINE --sample 300 --dry-run # just the plan
    ./deploy/coverage.py MAINE --report               # re-read a finished probe
    ./deploy/coverage.py MAINE --sweep                # queue the whole range

Each probe lookup is one request where the number does not exist and a full
animal (four requests) where it does, at the crawler's adaptive pace.
"""
from __future__ import annotations

import argparse
import json
import os
import random
import re
import sqlite3
import subprocess
import sys
from collections import Counter

APP_DIR = os.environ.get("APP_DIR", os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
REG = re.compile(r"^([A-Z]*)(\d+)$")


def known_regs(code: str) -> set[str]:
    regs: set[str] = set()
    with open(os.path.join(APP_DIR, f"data_{code}.jsonl"), encoding="utf-8") as f:
        for line in f:
            try:
                reg = str(json.loads(line).get("regNumber") or "").strip().upper()
            except ValueError:
                continue
            if reg:
                regs.add(reg)
    return regs


def plan(code: str, sample: int, rng: random.Random,
         low: int | None = None, high: int | None = None, prefix: str | None = None) -> dict:
    """The dominant numbering scheme, its range, and a sample of unknown numbers in it."""
    regs = known_regs(code)
    by_prefix: dict[str, list[tuple[int, int]]] = {}
    for r in regs:
        m = REG.match(r)
        if m:
            by_prefix.setdefault(m.group(1), []).append((int(m.group(2)), len(m.group(2))))
    if not by_prefix:
        raise SystemExit(f"{code}: no numbered registrations to sample from")
    if prefix is None:
        prefix, nums = max(by_prefix.items(), key=lambda kv: len(kv[1]))
    elif prefix in by_prefix:
        nums = by_prefix[prefix]
    else:
        raise SystemExit(f"{code}: no registrations with prefix {prefix!r}; "
                         f"have {sorted((k or '(none)', len(v)) for k, v in by_prefix.items())}")
    width = Counter(w for _, w in nums).most_common(1)[0][0]
    values = sorted(n for n, _ in nums)
    # The 1st to 99th percentile, so one mistyped number does not stretch the
    # range by millions.
    lo = values[len(values) // 100] if low is None else low
    hi = values[min(len(values) - 1, len(values) * 99 // 100)] if high is None else high
    have = {n for n, _ in nums}
    unknown = (hi - lo + 1) - sum(1 for n in have if lo <= n <= hi)
    picks: set[int] = set()
    tries = 0
    while len(picks) < min(sample, unknown) and tries < sample * 50:
        tries += 1
        n = rng.randint(lo, hi)
        if n not in have:
            picks.add(n)
    fmt = (lambda n: f"{prefix}{n:0{width}d}") if prefix else str
    return {"code": code, "prefix": prefix, "width": width, "low": lo, "high": hi,
            "known": len(have), "known_in_range": (hi - lo + 1) - unknown,
            "unknown_in_range": unknown, "sample": sorted(fmt(n) for n in picks),
            "_have": have}


def fmt_reg(p: dict, n: int) -> str:
    return f"{p['prefix']}{n:0{p['width']}d}" if p["prefix"] else str(n)


def sweep_days(p: dict, hit_rate: float, rate_per_min: float) -> float | None:
    """Days to look up every unknown number, at the breed's measured pace.

    rate_per_min counts animals, each four requests; a number that does not
    exist costs one. So a sweep of mostly empty numbers runs about four times
    faster per number than the animal rate suggests.
    """
    if rate_per_min <= 0:
        return None
    requests = p["unknown_in_range"] * (hit_rate * 4 + (1 - hit_rate))
    return round(requests / (rate_per_min * 4) / 60 / 24, 1)


def breed_rate(code: str) -> float:
    try:
        with open(os.path.join(APP_DIR, f"status_{code}.json"), encoding="utf-8") as f:
            return float(json.load(f).get("rate_per_min") or 0)
    except (OSError, ValueError):
        return 0.0


def sweep(code: str, p: dict) -> int:
    """Queue every unknown number in the range, behind all pedigree work."""
    have = p["_have"]
    rows = ((code, fmt_reg(p, n)) for n in range(p["low"], p["high"] + 1) if n not in have)
    m = sqlite3.connect(os.path.join(APP_DIR, f"frontier_{code}.db"), timeout=60)
    with m:
        before = m.total_changes
        m.executemany(
            "INSERT OR IGNORE INTO queue (association, reg_number, depth, priority, discovered_from, updated_at) "
            "VALUES (?, ?, 0, -1, 'number-sweep', datetime('now'))", rows)
        added = m.total_changes - before
    m.close()
    return added


def probe_db(code: str) -> str:
    return os.path.join(APP_DIR, f"probe_{code}.db")


def report(code: str, p: dict | None = None) -> dict:
    con = sqlite3.connect(probe_db(code))
    rows = dict(con.execute("SELECT status, COUNT(*) FROM queue GROUP BY status").fetchall())
    found = [r for (r,) in con.execute("SELECT reg_number FROM queue WHERE status='done'")]
    con.close()
    looked = rows.get("done", 0) + rows.get("skipped", 0)
    out = {"breed": code, "looked_up": looked, "found": len(found),
           "not_found": rows.get("skipped", 0), "still_pending": rows.get("pending", 0),
           "failed": rows.get("failed", 0)}
    if p is None:
        try:
            with open(probe_db(code) + ".plan.json", encoding="utf-8") as f:
                p = json.load(f)
        except OSError:
            p = None
    if p and looked:
        rate = len(found) / looked
        missing = round(rate * p["unknown_in_range"])
        out.update({"range": f'{p["prefix"]}{p["low"]}-{p["prefix"]}{p["high"]}',
                    "known": p["known"],
                    "unknown_in_range": p["unknown_in_range"],
                    "hit_rate_pct": round(100 * rate, 2),
                    "estimated_missing": missing,
                    "estimated_coverage_pct": round(100 * p["known"] / (p["known"] + missing), 1),
                    "sweep_days_at_current_pace": sweep_days(p, rate, breed_rate(code))})
    # Found animals go to the breed's own crawler, which follows their families.
    main = os.path.join(APP_DIR, f"frontier_{code}.db")
    if found and os.path.exists(main):
        m = sqlite3.connect(main, timeout=60)
        with m:
            m.executemany(
                "INSERT OR IGNORE INTO queue (association, reg_number, depth, discovered_from, updated_at) "
                "VALUES (?, ?, 0, 'coverage-probe', datetime('now'))", [(code, r) for r in found])
        m.close()
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("breed", help="Association code, e.g. MAINE")
    ap.add_argument("--sample", type=int, default=300)
    ap.add_argument("--seed", type=int, default=None, help="Random seed, for a repeatable sample.")
    ap.add_argument("--dry-run", action="store_true", help="Print the plan; look nothing up.")
    ap.add_argument("--report", action="store_true", help="Report a probe that already ran.")
    ap.add_argument("--sweep", action="store_true",
                    help="Queue every unknown number in the range behind the pedigree work.")
    ap.add_argument("--prefix", default=None,
                    help="Numbering series to check, e.g. X; '' for plain numbers "
                         "(default: the series with the most animals).")
    ap.add_argument("--series", action="store_true",
                    help="List each numbering series and its size, then stop.")
    ap.add_argument("--low", type=int, default=None, help="Start of the range (default: 1st percentile).")
    ap.add_argument("--high", type=int, default=None, help="End of the range (default: 99th percentile).")
    ap.add_argument("--delay", default=os.environ.get("CRAWL_DELAY", "3"))
    args = ap.parse_args()
    code = args.breed.upper()
    if not re.fullmatch(r"[A-Z]+", code):
        raise SystemExit(f"{code!r} is not an association code")

    if args.report:
        print(json.dumps(report(code)))
        return 0

    if args.series:
        counts = Counter((m.group(1) or "(none)") for m in map(REG.match, known_regs(code)) if m)
        print(json.dumps(dict(counts.most_common())))
        return 0

    p = plan(code, args.sample, random.Random(args.seed), args.low, args.high, args.prefix)
    summary = {k: v for k, v in p.items() if k not in ("sample", "_have")} | {"sampled": len(p["sample"])}
    if args.sweep:
        print(json.dumps(summary | {"queued": sweep(code, p),
                                    "sweep_days_if_all_empty": sweep_days(p, 0.0, breed_rate(code))}))
        return 0
    if args.dry_run:
        print(json.dumps(summary))
        return 0
    print(json.dumps(summary), file=sys.stderr)

    with open(probe_db(code) + ".plan.json", "w", encoding="utf-8") as f:
        json.dump({k: v for k, v in p.items() if k != "_have"}, f)
    seeds = probe_db(code) + ".seeds.txt"
    with open(seeds, "w", encoding="utf-8") as f:
        f.writelines(f"{code}:{r}\n" for r in p["sample"])
    py = os.path.join(APP_DIR, ".venv", "bin", "python")
    cmd = [py if os.path.exists(py) else sys.executable, os.path.join(APP_DIR, "crawl.py"),
           "--association", code, "--db", probe_db(code), "--seeds-file", seeds,
           "--out", os.path.join(APP_DIR, f"data_{code}.jsonl"),
           "--max-depth", "0", "--skip-steers", "--no-epds", "--ignore-robots",
           "--delay", str(args.delay), "--user-agent", os.environ.get("CRAWL_UA", "cattle-graph-crawler/1.0")]
    subprocess.run(cmd, cwd=APP_DIR, check=False)
    print(json.dumps(report(code, p)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
