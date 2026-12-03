"""
Checks the Postgres backend lands the same catalog as the in-memory one.

    CATALOG_TEST_DATABASE_URL=postgresql://localhost/cattle_test python test_pg_backend.py

Loads the repo's sample records through loader.Loader twice, once into
InMemoryBackend and once into a fresh `catalog` schema built from
deploy/catalog.sql, and compares animals, registrations, parents, breed
makeup and defect results. It DROPS the catalog schema of the database it is
pointed at, so never point it at Supabase. Without the variable it says so
and exits 0, so the other test scripts still run on a box with no Postgres.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

from loader import InMemoryBackend, Loader, load_records

HERE = Path(__file__).parent
url = os.environ.get("CATALOG_TEST_DATABASE_URL")
if not url:
    print("skipped: set CATALOG_TEST_DATABASE_URL to a throwaway Postgres to run this")
    sys.exit(0)
if "supabase" in url:
    sys.exit("refusing: this drops the catalog schema; point it at a throwaway database")

import psycopg  # noqa: E402

from pg_backend import PostgresBackend  # noqa: E402

failures: list[str] = []


def check(cond, msg):
    print(("  ok   " if cond else "  FAIL ") + msg)
    if not cond:
        failures.append(msg)


# A fresh schema, plus the Supabase roles the migration grants to.
with psycopg.connect(url, autocommit=True) as conn:
    conn.execute("drop schema if exists catalog cascade")
    conn.execute("create schema if not exists extensions")
    for role in ("anon", "authenticated", "service_role"):
        conn.execute(f"do $$ begin if not exists (select 1 from pg_roles where rolname = '{role}') "
                     f"then create role {role} nologin; end if; end $$")
    conn.execute((HERE / "deploy" / "catalog.sql").read_text())

records = []
for name in ("sample_records.json", "records.jsonl"):
    records += load_records(str(HERE / name))
records += records[:5]          # a repeated load must change nothing

class Recording(InMemoryBackend):
    """Memory backend that also remembers the last value each call set."""
    def __init__(self):
        super().__init__()
        self.last_parent, self.last_pct = {}, {}

    def link_parent(self, child_uid, parent_uid, role):
        super().link_parent(child_uid, parent_uid, role)
        if child_uid != parent_uid:
            self.last_parent[(child_uid, role)] = parent_uid

    def attach_breed(self, uid, breed_code, percent):
        super().attach_breed(uid, breed_code, percent)
        self.last_pct[(uid, breed_code)] = percent


mem = Recording()
Loader(mem).load_all(records)

pg = PostgresBackend(url, batch=7)
Loader(pg).load_all(records)
pg.close()

with psycopg.connect(url) as conn:
    q = lambda sql: conn.execute(sql).fetchall()  # noqa: E731
    animals = {r[0]: r[1:] for r in q("select uid, name, dob, sex from catalog.animal")}
    regs = {(a, r): u for a, r, u in q(
        "select association, reg_number, animal_uid from catalog.registration")}
    parents = {(c, p, "SIRE") for c, p in q(
        "select uid, sire_uid from catalog.animal where sire_uid is not null")}
    parents |= {(c, p, "DAM") for c, p in q(
        "select uid, dam_uid from catalog.animal where dam_uid is not null")}
    breeds = {(u, b, float(p)) for u, b, p in q(
        "select animal_uid, breed, percent from catalog.composition")}
    defects = {(u, d): s for u, d, s in q(
        "select animal_uid, defect, status from catalog.defect_test")}
    epds = q("select count(*) from catalog.registration where epds ? 'BW'")[0][0]

print(f"\n{len(records)} records -> {len(mem.animals)} animals in memory, {len(animals)} in Postgres")
check(set(animals) == set(mem.animals), "same animals")
for uid, (name, dob, sex) in animals.items():
    m = mem.animals.get(uid, {})
    if (name, dob, sex) != (m.get("name"), m.get("dob"), m.get("sex")):
        check(False, f"{uid} props differ: {(name, dob, sex)} vs memory")
check(regs == mem.reg_index, f"same registrations ({len(regs)})")
# Memory keeps every parent edge it was ever told about, so a record crawled
# twice with a corrected pedigree has two sires there. The table keeps one
# sire and one dam, the latest, and refuses an animal as its own parent.
mem_parents = {(c, p, r) for c, p, r in mem.parent_edges if c != p}
check(parents <= mem_parents, f"every parent in Postgres is one memory has ({len(parents)})")
check({(c, r) for c, _, r in parents} == {(c, r) for c, _, r in mem_parents},
      "every animal with a sire or dam in memory has one in Postgres")
check(parents == {(c, p, r) for (c, r), p in mem.last_parent.items()},
      "the latest record's parent wins")
# Same for breed makeup: memory appends, the table keeps the latest percent.
check(breeds == {(u, b, pct) for (u, b), pct in mem.last_pct.items()},
      f"same breed makeup, latest percent wins ({len(breeds)})")
check(defects == mem.defect_edges, f"same defect results ({len(defects)})")
check(epds > 0, "EPDs stored as JSON, queryable by key")

with psycopg.connect(url) as conn:
    some_child = next((c for c, _, _ in parents), None)
    if some_child:
        n = conn.execute("select count(*) from catalog.ancestors(%s, 5)", (some_child,)).fetchone()[0]
        check(n >= 1, f"ancestors() walks {some_child}'s pedigree ({n} rows)")

print("\nall checks passed" if not failures else f"\n{len(failures)} check(s) FAILED")
sys.exit(1 if failures else 0)
