#!/usr/bin/env python3
"""Write the registration numbers other breeds cite for one association.

A stub registration is a number some pedigree mentioned but nobody has read
yet. Queueing them is how a breed with no progeny view (Red Angus, Simmental)
reaches the animals that matter to us: the ones Maine-Anjou, Chianina and
Simmental pedigrees already point at.

    CATALOG_DATABASE_URL=... deploy/stub_seeds.py RED > seeds_RED.txt
    .venv/bin/python crawl.py --association RED --seeds-file seeds_RED.txt \
        --db frontier_RED.db --add-seeds-only

One indexed range read on catalog.registration's primary key; it holds no
transaction open and writes nothing.
"""
import os
import sys

import psycopg


def main() -> int:
    if len(sys.argv) != 2:
        print(__doc__, file=sys.stderr)
        return 2
    url = os.environ.get("CATALOG_DATABASE_URL")
    if not url:
        print("CATALOG_DATABASE_URL is not set", file=sys.stderr)
        return 1
    with psycopg.connect(url, autocommit=True) as conn:
        rows = conn.execute(
            "select reg_number from catalog.registration "
            "where association = %s and stub order by reg_number",
            (sys.argv[1].upper(),)).fetchall()
    for (reg,) in rows:
        print(reg)
    print(f"{len(rows)} stub numbers", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
