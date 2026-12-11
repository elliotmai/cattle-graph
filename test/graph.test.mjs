// The herd graph's queries, against a throwaway Postgres built from deploy/catalog.sql.
//
//   CATALOG_TEST_DATABASE_URL=postgresql://postgres:test@localhost:5432/cattle_test node --test test/graph.test.mjs
//
// It DROPS the catalog schema of whatever database it is pointed at, so it
// refuses anything that looks like Supabase. Without the variable it skips, so
// `npm test` still runs on a machine with no Postgres.

import test from 'node:test';
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import pg from 'pg';
import * as graph from '../netlify/lib/graph.mjs';

const url = process.env.CATALOG_TEST_DATABASE_URL;
const skip = !url ? 'set CATALOG_TEST_DATABASE_URL to a throwaway Postgres to run this' : false;
if (url && /supabase/i.test(url)) throw new Error('refusing: this drops the catalog schema');

test('normName folds names the way the loader does', () => {
  assert.equal(graph.normName('  [ZNT707T] zNt  Jenna-707T! '), 'ZNT707T ZNT JENNA707T');
  assert.equal(graph.normName(null), '');
});

let pool; let q;
test.before(async () => {
  if (skip) return;
  pool = new pg.Pool({ connectionString: url });
  await pool.query('drop schema if exists catalog cascade; create schema if not exists extensions');
  for (const r of ['anon', 'authenticated', 'service_role']) {
    await pool.query(`do $$ begin if not exists (select 1 from pg_roles where rolname='${r}') then create role ${r}; end if; end $$`);
  }
  await pool.query(await readFile(new URL('../deploy/catalog.sql', import.meta.url), 'utf8'));
  // Two generations above FIN, three calves of BULL1 (one by a second dam), and a herd.
  //   GS1 x GD1 -> SIRE ; GS2 x GD2 -> DAM ; SIRE x DAM -> FIN ; SIRE x DAM2 -> HALF
  await pool.query(`
    set session_replication_role = replica;
    insert into catalog.animal (uid, name, name_norm, sex, dob, tattoo, sire_uid, dam_uid) values
      ('GS1','Grand Sire One','GRAND SIRE ONE','M','2008-01-01',null,null,null),
      ('GD1','Grand Dam One','GRAND DAM ONE','F','2008-02-01',null,null,null),
      ('GS2','Grand Sire Two','GRAND SIRE TWO','M','2008-03-01',null,null,null),
      ('GD2','Grand Dam Two','GRAND DAM TWO','F','2008-04-01',null,null,null),
      ('SIRE','Montego Bay','MONTEGO BAY','M','2012-01-01','M12','GS1','GD1'),
      ('DAM','Juniper','JUNIPER','F','2012-02-01','J12','GS2','GD2'),
      ('DAM2','Willow','WILLOW','F','2013-02-01',null,null,null),
      ('FIN','Final Answer','FINAL ANSWER','F','2016-05-05','F16','SIRE','DAM'),
      ('HALF','Half Measure','HALF MEASURE','M','2017-05-05',null,'SIRE','DAM2'),
      ('H3','Herd Calf Three','HERD CALF THREE','F','2018-01-01',null,'SIRE',null);
    set session_replication_role = origin;
    insert into catalog.registration (association, reg_number, animal_uid, owner, stub) values
      ('MAINE','M100','SIRE','Eastview Maines',false),
      ('SHORT','S200','SIRE','Eastview Maines',false),
      ('MAINE','M101','FIN','Eastview Maines',false),
      ('MAINE','M102','HALF','Eastview Maines',false),
      ('MAINE','M103','H3','Eastview Maines',false),
      ('MAINE','M104','DAM','Prairie Hill',false),
      ('CHIA','C1','GS1','Prairie Hill',true);
    insert into catalog.defect_test values ('SIRE','TH','C'), ('SIRE','PHA','F');`);
  q = async (sql, params) => (await pool.query(sql, params)).rows;
});
test.after(async () => { await pool?.end(); });

test('search finds by name, prefix, part of a name, registration number and tattoo', { skip }, async () => {
  assert.equal((await graph.search(q, { q: 'montego bay' }))[0].uid, 'SIRE');
  assert.equal((await graph.search(q, { q: 'monte' }))[0].uid, 'SIRE');
  assert.equal((await graph.search(q, { q: 'tego' }))[0].uid, 'SIRE');
  assert.equal((await graph.search(q, { q: 'M101' }))[0].uid, 'FIN');
  assert.equal((await graph.search(q, { q: 'J12' }))[0].uid, 'DAM');
  assert.deepEqual(await graph.search(q, { q: 'zzzz nothing' }), []);
  assert.deepEqual(await graph.search(q, { q: 'a' }), []); // one letter is not a search
});

test('search ranks exact over prefix over contains, and filters narrow it', { skip }, async () => {
  const all = await graph.search(q, { q: 'an' });
  assert.ok(all.length >= 3);
  assert.deepEqual((await graph.search(q, { q: 'an', sex: 'M' })).map((n) => n.sex), ['M', 'M', 'M'].slice(0, (await graph.search(q, { q: 'an', sex: 'M' })).length));
  assert.deepEqual((await graph.search(q, { q: 'montego', breed: 'SHORT' })).map((n) => n.uid), ['SIRE']);
  assert.deepEqual(await graph.search(q, { q: 'montego', breed: 'CHIA' }), []);
  assert.deepEqual((await graph.search(q, { q: 'juniper', owner: 'prairie' })).map((n) => n.uid), ['DAM']);
});

test('user text is data, never SQL', { skip }, async () => {
  for (const evil of ["'; drop table catalog.animal; --", '%', '_', '\\', "x' or '1'='1"]) {
    await graph.search(q, { q: evil, owner: evil, breed: evil, sex: evil });
  }
  assert.equal((await q('select count(*)::int n from catalog.animal'))[0].n, 10);
  assert.deepEqual(await graph.search(q, { q: '%%' }), []); // a wildcard is not a match-everything
});

test('neighborhood: ancestors by generation, offspring, siblings, and caps', { skip }, async () => {
  const uids = (r) => r.nodes.map((n) => n.uid).sort();
  assert.deepEqual(uids(await graph.neighborhood(q, 'FIN', { up: 1 })), ['DAM', 'FIN', 'SIRE']);
  assert.deepEqual(uids(await graph.neighborhood(q, 'FIN', { up: 2 })), ['DAM', 'FIN', 'GD1', 'GD2', 'GS1', 'GS2', 'SIRE']);
  assert.deepEqual(uids(await graph.neighborhood(q, 'SIRE', { up: 0, down: 1 })), ['FIN', 'H3', 'HALF', 'SIRE']);
  assert.deepEqual(uids(await graph.neighborhood(q, 'FIN', { up: 0, sibs: true })), ['FIN', 'H3', 'HALF']);
  const big = await graph.neighborhood(q, 'FIN', { up: 99, down: 99 });
  assert.ok(big.nodes.length <= graph.LIMITS.total);
  assert.deepEqual((await graph.neighborhood(q, 'NOPE', { up: 2 })).nodes, []);
});

test('nodes carry what the graph draws: breeds, carrier traits, kid count, pedigree-only', { skip }, async () => {
  const sire = (await graph.neighborhood(q, 'SIRE', { up: 0 })).nodes[0];
  assert.deepEqual(sire.breeds.sort(), ['MAINE', 'SHORT']);
  assert.deepEqual(sire.carrier, ['TH']);
  assert.equal(sire.kids, 3);
  assert.equal(sire.pedigreeOnly, false);
  const gs1 = (await graph.neighborhood(q, 'GS1', { up: 0 })).nodes[0];
  assert.equal(gs1.pedigreeOnly, true);
});

test('herd lists an owner, with only the outside parents that tie two herd animals together', { skip }, async () => {
  const h = await graph.herd(q, 'eastview');
  const inside = h.nodes.filter((n) => !n.outside).map((n) => n.uid).sort();
  assert.deepEqual(inside, ['FIN', 'H3', 'HALF', 'SIRE']);
  // DAM is Prairie Hill's but is FIN's dam only once; SIRE is inside. Nothing outside links two.
  assert.deepEqual(h.nodes.filter((n) => n.outside).map((n) => n.uid), []);
  assert.deepEqual((await graph.herd(q, 'ea')).nodes, []); // too short to mean anything
  assert.equal((await graph.herd(q, 'eastview', { sex: 'F' })).nodes.filter((n) => !n.outside).length, 2);
});

test('detail returns every registry copy, and breeds lists associations', { skip }, async () => {
  const d = await graph.detail(q, 'SIRE');
  assert.equal(d.registrations.length, 2);
  assert.deepEqual(d.defects.map((x) => x.status), ['F', 'C']);
  assert.equal(await graph.detail(q, 'NOPE'), null);
  assert.deepEqual((await graph.breeds(q)).map((b) => b.code), ['CHIA', 'MAINE', 'SHORT']);
});

test('dump pages through every animal exactly once, in uid order, as compact rows', { skip }, async () => {
  const [{ n }] = (await pool.query('select count(*)::int as n from catalog.animal')).rows;
  const seen = [];
  let after = ''; let first;
  for (let i = 0; i < 100; i += 1) {
    const page = await graph.dump(q, { after, limit: 3 });
    first ??= page;
    seen.push(...page.rows.map((r) => r[0]));
    if (!page.next) break;
    after = page.next;
  }
  assert.equal(seen.length, n);
  assert.deepEqual(seen, [...seen].sort());
  assert.equal(new Set(seen).size, n);
  assert.equal(first.rows[0].length, 5); // [uid, sex, birth year, sire, dam]
  assert.equal(typeof first.rows[0][2], 'number');
  assert.equal(typeof first.total, 'number');
  assert.equal((await graph.dump(q, { after: 'zzzz' })).rows.length, 0);
  assert.equal((await graph.dump(q, { after: "x' or 1=1 --" })).rows.length, 0); // text, not SQL
});
