"""
Postgres backend for loader.py: writes the catalog to the Hive Supabase
project's `catalog` schema instead of Neo4j.

The tables are defined in the Hive repo, supabase/migrations/*_catalog.sql:
animal (sire_uid / dam_uid are the pedigree), registration, composition,
defect_test, dna_case. Entity resolution stays in loader.Loader; this only
answers its lookups and performs its writes.

The connection URL comes from CATALOG_DATABASE_URL (role catalog_loader),
never the command line: an argument is visible to anyone who can run `ps`.

Writes are committed every `batch` records rather than per statement, because
a round trip per statement to a hosted database is what makes a 300,000-animal
load take a day. A crash loses at most the open batch, and the load is
idempotent, so re-running picks it back up.
"""

from __future__ import annotations

import json
from typing import Optional

from loader import GraphBackend

ANIMAL_FIELDS = ("intl_id", "name", "name_norm", "sex", "dob", "tattoo", "color", "horn_status")
REG_FIELDS = ("name_as_recorded", "owner", "breeder", "epds", "attributes",
              "source_url", "scraped_at", "stub", "via_cross_ref")
JSON_FIELDS = ("epds", "attributes")


class PostgresBackend(GraphBackend):
    def __init__(self, url: str, batch: int = 200):
        import psycopg
        self.conn = psycopg.connect(url, autocommit=False)
        with self.conn.cursor() as cur:
            cur.execute("set search_path = catalog, extensions")
        self.batch = batch
        self._pending = 0

    # ---- plumbing ----
    def _one(self, sql: str, *params) -> Optional[str]:
        with self.conn.cursor() as cur:
            cur.execute(sql, params)
            row = cur.fetchone()
        return row[0] if row else None

    def _all(self, sql: str, *params) -> list[str]:
        with self.conn.cursor() as cur:
            cur.execute(sql, params)
            return [r[0] for r in cur.fetchall()]

    def _exec(self, sql: str, *params) -> None:
        with self.conn.cursor() as cur:
            cur.execute(sql, params)

    def record_done(self) -> None:
        """Called by the loader after each record; commits every `batch`."""
        self._pending += 1
        if self._pending >= self.batch:
            self.conn.commit()
            self._pending = 0

    # ---- lookups ----
    def find_by_intl_id(self, intl_id):
        return self._one("select uid from animal where intl_id = %s limit 1", intl_id)

    def find_by_registration(self, assoc, reg):
        return self._one(
            "select animal_uid from registration where association = %s and reg_number = %s",
            assoc, reg)

    def find_by_dna(self, case_ids):
        return self._one(
            "select animal_uid from dna_case where case_id = any(%s) limit 1", list(case_ids))

    def find_by_tattoo_dob_sex(self, tattoo, dob, sex):
        return self._one(
            "select uid from animal where tattoo = %s and dob = %s and sex = %s limit 1",
            tattoo, dob, sex)

    def find_by_name_dob(self, name_norm, dob):
        return self._one(
            "select uid from animal where name_norm = %s and dob = %s limit 1", name_norm, dob)

    def find_all_by_name_dob(self, name_norm, dob):
        if not name_norm or not dob:
            return []
        return self._all(
            "select uid from animal where name_norm = %s and dob = %s", name_norm, dob)

    def find_real_by_name(self, name_norm):
        if not name_norm:
            return None
        return self._one(
            "select uid from animal where name_norm = %s and dob is not null limit 1", name_norm)

    def find_bare_stubs_by_name(self, name_norm):
        if not name_norm:
            return []
        return self._all(
            "select uid from animal where name_norm = %s and dob is null", name_norm)

    # ---- writes ----
    def merge_animals(self, keep_uid, drop_uid):
        if keep_uid != drop_uid:
            self._exec("select catalog.merge_animals(%s, %s)", keep_uid, drop_uid)

    def create_animal(self, uid, props):
        # Neo4j did MERGE + SET a += props: create, or overwrite with whatever
        # non-null values this call carries. Same here.
        vals = [props.get(k) for k in ANIMAL_FIELDS]
        sets = ", ".join(f"{k} = coalesce(excluded.{k}, animal.{k})" for k in ANIMAL_FIELDS)
        self._exec(
            f"insert into animal (uid, {', '.join(ANIMAL_FIELDS)}) "
            f"values (%s, {', '.join(['%s'] * len(ANIMAL_FIELDS))}) "
            f"on conflict (uid) do update set {sets}, updated_at = now()",
            uid, *vals)

    def enrich_animal(self, uid, props):
        # Fill gaps only: what is already known wins.
        sets = ", ".join(f"{k} = coalesce({k}, %s)" for k in ANIMAL_FIELDS)
        self._exec(f"update animal set {sets}, updated_at = now() where uid = %s",
                   *[props.get(k) for k in ANIMAL_FIELDS], uid)

    def attach_registration(self, uid, assoc, reg, props):
        given = {k: v for k, v in props.items() if k in REG_FIELDS and v is not None}
        for k in JSON_FIELDS:
            if isinstance(given.get(k), str):
                try:
                    given[k] = json.loads(given[k])
                except json.JSONDecodeError:
                    given.pop(k)
        from psycopg.types.json import Jsonb
        for k in JSON_FIELDS:
            if k in given:
                given[k] = Jsonb(given[k])
        cols = ["association", "reg_number", "animal_uid", *given]
        vals = [assoc, reg, uid, *given.values()]
        # A registration belongs to one animal: the latest record to claim it
        # wins, as it did when Neo4j's MERGE re-pointed it. Only the fields this
        # call carries are overwritten (SET r += props).
        sets = ", ".join(["animal_uid = excluded.animal_uid",
                          *(f"{k} = excluded.{k}" for k in given)])
        self._exec(
            f"insert into registration ({', '.join(cols)}) "
            f"values ({', '.join(['%s'] * len(cols))}) "
            f"on conflict (association, reg_number) do update set {sets}",
            *vals)

    def attach_dna(self, uid, case_id):
        self._exec(
            "insert into dna_case (case_id, animal_uid) values (%s, %s) "
            "on conflict (case_id) do nothing", case_id, uid)

    def attach_breed(self, uid, breed_code, percent):
        self._exec(
            "insert into composition (animal_uid, breed, percent) values (%s, %s, %s) "
            "on conflict (animal_uid, breed) do update set percent = excluded.percent",
            uid, breed_code, percent)

    def attach_defect(self, uid, defect_code, status):
        self._exec(
            "insert into defect_test (animal_uid, defect, status) values (%s, %s, %s) "
            "on conflict (animal_uid, defect) do update set status = excluded.status",
            uid, defect_code, status)

    def link_parent(self, child_uid, parent_uid, role):
        if child_uid == parent_uid:
            return  # a mistyped registration; the table refuses it anyway
        col = "sire_uid" if role == "SIRE" else "dam_uid"
        # The latest crawl of the child names its parent: a corrected pedigree
        # replaces the old one rather than leaving two sires.
        self._exec(f"update animal set {col} = %s, updated_at = now() where uid = %s",
                   parent_uid, child_uid)

    def close(self):
        self.conn.commit()
        self.conn.close()
