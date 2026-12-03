#!/usr/bin/env python3
"""The crawler's adaptive pace: slows on refusals, eases back on clean runs."""
import sys

import crawl


def main() -> int:
    p = crawl.Pace(1.5, 60.0, ease_after=3)
    assert p.delay == 1.5
    p.refused()
    assert p.delay == 3.0, p.delay           # doubled
    for _ in range(10):
        p.refused()
    assert p.delay == 60.0, p.delay          # capped
    for _ in range(3):
        p.ok()
    assert p.delay == 51.0, p.delay          # eased 15% after a clean run of 3
    for _ in range(3 * 100):
        p.ok()
    assert p.delay == 1.5, p.delay           # never below the floor
    p.ok(); p.refused(); p.ok(); p.ok()
    assert p.delay == 3.0, p.delay           # a refusal resets the clean run
    z = crawl.Pace(0.0)
    z.refused()
    assert z.delay == 1.0, z.delay           # a zero floor still backs off
    ns = crawl.build_parser().parse_args(["--association", "SIMM", "--status-name", "ANGUSHB",
                                          "--min-delay", "1", "--max-delay", "30", "--idle-wait", "900"])
    assert ns.idle_wait == 900, ns.idle_wait
    assert (ns.status_name, ns.min_delay, ns.max_delay) == ("ANGUSHB", 1.0, 30.0)
    print("pace ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
