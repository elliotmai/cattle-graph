// Read-only queries behind the herd graph. Pure functions over a `query(sql,
// params)` that returns rows, so the tests run them on a throwaway Postgres and
// the function runs them on the catalog_reader pool. Nothing here writes, and
// every user value is a bound parameter.
//
// The graph calls answer a bounded neighborhood -- a search page, one animal's
// relatives, one herd's first N. The one exception is dump(), the "whole
// catalog" view: bare skeleton rows in keyset pages the browser streams in.

export const LIMITS = { up: 6, down: 3, search: 40, siblings: 60, perLevel: 120, total: 300, herd: 250, dumpPage: 30000, dumpMax: 50000 };

const clamp = (v, lo, hi, d) => {
  const n = Number.parseInt(v, 10);
  return Number.isFinite(n) ? Math.min(hi, Math.max(lo, n)) : d;
};

/** Same folding the loader applies to names (loader.norm_name), so a typed name lines up with name_norm. */
export const normName = (s) => String(s ?? '')
  .toUpperCase().replace(/[^A-Z0-9 ]/g, '').replace(/\s+/g, ' ').trim();

const likeEscape = (s) => String(s).replace(/[%_\\]/g, '\\$&');

const NODE_SQL = `
  select a.uid, a.name, a.sex, a.dob, a.color, a.horn_status as horn, a.sire_uid as sire, a.dam_uid as dam,
    (select coalesce(jsonb_agg(jsonb_build_object('a', r.association, 'n', r.reg_number, 's', r.stub, 'o', r.owner)), '[]'::jsonb)
       from catalog.registration r where r.animal_uid = a.uid) as regs,
    (select coalesce(array_agg(d.defect order by d.defect), '{}') from catalog.defect_test d
       where d.animal_uid = a.uid and d.status = 'C') as carrier,
    (select count(*)::int from (select 1 from catalog.animal c where c.sire_uid = a.uid or c.dam_uid = a.uid limit 101) k) as kids
  from catalog.animal a where a.uid = any($1::text[])`;

/** Shape a row for the browser: only what the graph draws and filters on. */
function shape(row) {
  const regs = row.regs ?? [];
  return {
    uid: row.uid, name: row.name || row.uid, sex: row.sex || null, dob: row.dob || null,
    color: row.color || null, horn: row.horn || null,
    sire: row.sire || null, dam: row.dam || null,
    breeds: [...new Set(regs.map((r) => r.a))],
    regs: regs.slice(0, 6).map((r) => ({ a: r.a, n: r.n })),
    owners: [...new Set(regs.map((r) => r.o).filter(Boolean))].slice(0, 3),
    // Known only from somebody else's pedigree, never read from its own registry page.
    pedigreeOnly: regs.length > 0 && regs.every((r) => r.s),
    carrier: row.carrier ?? [],
    kids: row.kids ?? 0,
  };
}

export async function nodes(query, uids) {
  if (!uids.length) return [];
  const rows = await query(NODE_SQL, [uids]);
  return rows.map(shape);
}

/**
 * Find animals by name, registration number, tattoo or International ID.
 * Filters (breed = association code, sex, owner text) narrow the same search;
 * with no text and an owner, it lists that herd instead.
 */
export async function search(query, { q = '', breed = '', sex = '', owner = '', limit } = {}) {
  const lim = clamp(limit, 1, LIMITS.search, 20);
  const text = normName(q);
  const raw = String(q).trim().toUpperCase();
  const filters = [];
  const p = [];
  const bind = (v) => { p.push(v); return `$${p.length}`; };
  if (sex === 'M' || sex === 'F') filters.push(`a.sex = ${bind(sex)}`);
  if (breed) filters.push(`exists (select 1 from catalog.registration r where r.animal_uid = a.uid and r.association = ${bind(String(breed).toUpperCase())})`);
  if (owner) filters.push(`exists (select 1 from catalog.registration r where r.animal_uid = a.uid and r.owner ilike ${bind('%' + likeEscape(owner) + '%')})`);
  const where = filters.length ? 'and ' + filters.join(' and ') : '';

  let sql;
  // Name matching needs two real characters of name; a string of wildcards folds to nothing and must not match everything.
  const byName = text.length >= 2;
  const byNumber = /[A-Z0-9]{2}/.test(raw);
  if (byName || byNumber) {
    const parts = [];
    if (byName) {
      const t = bind(text); const tpre = bind(`${likeEscape(text)}%`); const tlike = bind(`%${likeEscape(text)}%`);
      parts.push(`(select uid, 0 as rank from catalog.animal where name_norm = ${t} limit 20)`,
        `(select uid, 1 from catalog.animal where name_norm like ${tpre} limit 60)`,
        `(select uid, 2 from catalog.animal where name_norm like ${tlike} limit 60)`);
    }
    if (byNumber) {
      const rawv = bind(raw);
      parts.push(`(select animal_uid, 0 from catalog.registration where reg_number = ${rawv} limit 20)`,
        `(select uid, 1 from catalog.animal where tattoo = ${rawv} limit 40)`,
        `(select uid, 0 from catalog.animal where intl_id = ${rawv} limit 5)`);
      if (/\d/.test(raw)) parts.push(`(select animal_uid, 1 from catalog.registration where reg_number like ${bind(`${likeEscape(raw)}%`)} limit 40)`);
    }
    sql = `
      with hit as (${parts.join('\n        union all\n        ')}),
      best as (select uid, min(rank) as rank from hit group by uid)
      select a.uid from best b join catalog.animal a on a.uid = b.uid
      where true ${where}
      order by b.rank, a.name_norm limit ${lim}`;
  } else if (owner) {
    sql = `select a.uid from catalog.animal a where true ${where} order by a.name_norm limit ${lim}`;
  } else {
    return [];
  }
  const ids = (await query(sql, p)).map((r) => r.uid);
  const found = await nodes(query, ids);
  const order = new Map(ids.map((u, i) => [u, i]));
  return found.sort((x, y) => order.get(x.uid) - order.get(y.uid));
}

/**
 * One animal and the relatives asked for: `up` generations of ancestors,
 * `down` generations of offspring, and optionally siblings. Capped so a
 * breeding bull with thousands of calves still answers in a blink; `truncated`
 * says so rather than silently dropping them.
 */
export async function neighborhood(query, uid, { up = 3, down = 0, sibs = false } = {}) {
  const u = clamp(up, 0, LIMITS.up, 3);
  const d = clamp(down, 0, LIMITS.down, 0);
  const have = new Set([uid]);
  let truncated = false;

  if (u > 0) {
    const rows = await query('select distinct uid from catalog.ancestors($1, $2)', [uid, u]);
    rows.forEach((r) => have.add(r.uid));
  }
  let level = [uid];
  for (let g = 0; g < d && level.length; g += 1) {
    const rows = await query(
      `select uid from catalog.animal where sire_uid = any($1::text[]) or dam_uid = any($1::text[])
       order by dob desc nulls last, uid limit ${LIMITS.perLevel + 1}`, [level]);
    if (rows.length > LIMITS.perLevel) truncated = true;
    level = rows.slice(0, LIMITS.perLevel).map((r) => r.uid).filter((x) => !have.has(x));
    level.forEach((x) => have.add(x));
    if (have.size >= LIMITS.total) { truncated = true; break; }
  }
  if (sibs) {
    const rows = await query(
      `select s.uid from catalog.animal me join catalog.animal s
         on (s.sire_uid = me.sire_uid and me.sire_uid is not null) or (s.dam_uid = me.dam_uid and me.dam_uid is not null)
       where me.uid = $1 and s.uid <> me.uid order by s.dob desc nulls last, s.uid limit ${LIMITS.siblings + 1}`, [uid]);
    if (rows.length > LIMITS.siblings) truncated = true;
    rows.slice(0, LIMITS.siblings).forEach((r) => have.add(r.uid));
  }
  return { focus: uid, truncated, nodes: await nodes(query, [...have]) };
}

/** A herd: the first animals whose registration lists this owner, with their parents so the lines connect. */
export async function herd(query, owner, { sex = '', breed = '' } = {}) {
  const o = String(owner).trim();
  if (o.length < 3) return { owner: o, truncated: false, nodes: [] };
  const p = [`%${likeEscape(o)}%`];
  let extra = '';
  if (sex === 'M' || sex === 'F') { p.push(sex); extra += ` and a.sex = $${p.length}`; }
  if (breed) { p.push(String(breed).toUpperCase()); extra += ` and r.association = $${p.length}`; }
  const rows = await query(
    `select distinct a.uid, a.dob from catalog.registration r join catalog.animal a on a.uid = r.animal_uid
     where r.owner ilike $1 ${extra} order by a.dob desc nulls last, a.uid limit ${LIMITS.herd + 1}`, p);
  const truncated = rows.length > LIMITS.herd;
  const ids = rows.slice(0, LIMITS.herd).map((r) => r.uid);
  const members = await nodes(query, ids);
  const wanted = new Set(ids);
  // Parents outside the herd only earn a place when they tie two or more herd animals together
  // (a shared sire or dam); a parent with a single calf here is just clutter on a herd-sized graph.
  const seen = new Map();
  members.forEach((m) => [m.sire, m.dam].forEach((x) => { if (x && !wanted.has(x)) seen.set(x, (seen.get(x) ?? 0) + 1); }));
  const parents = [...seen].filter(([, n]) => n >= 2).map(([x]) => x);
  const outside = (await nodes(query, parents)).map((n) => ({ ...n, outside: true }));
  return { owner: o, truncated, nodes: [...members, ...outside] };
}

/** Full record for the side panel: every registry's copy, breed makeup, DNA-tested loci, EPDs. */
export async function detail(query, uid) {
  const [a] = await nodes(query, [uid]);
  if (!a) return null;
  const [regs, comp, defects] = await Promise.all([
    query(`select association as a, reg_number as n, name_as_recorded as name, owner, breeder, epds, stub, source_url
           from catalog.registration where animal_uid = $1 order by association, reg_number`, [uid]),
    query('select breed, percent::float as percent from catalog.composition where animal_uid = $1 order by percent desc nulls last', [uid]),
    query('select defect, status from catalog.defect_test where animal_uid = $1 order by defect', [uid]),
  ]);
  return { ...a, registrations: regs, composition: comp, defects };
}

/**
 * Which breeds exist, for the filter. A loose index scan down the primary key
 * (association, reg_number): one probe per breed, where count(*) group by read
 * all 1.5M registrations (8 s).
 */
export async function breeds(query) {
  return query(`
    with recursive t as (
      select min(association) as code from catalog.registration
      union all
      select (select min(association) from catalog.registration where association > t.code) from t where t.code is not null
    ) select code from t where code is not null order by code`);
}

/**
 * One keyset page of the whole catalog, for the "whole catalog" view: just the
 * skeleton the canvas draws (uid, sex, birth year, parents) as compact arrays,
 * in uid order, `after` being the last uid of the previous page. No names, no
 * owners, no joins -- a primary-key range scan, so every page costs the same.
 * `total` (a planner estimate, first page only) lets the browser show progress.
 */
export async function dump(query, { after = '', limit } = {}) {
  const n = clamp(limit, 1, LIMITS.dumpMax, LIMITS.dumpPage);
  const rows = await query(
    `select uid, sex, nullif(left(dob, 4), '') as y, sire_uid as s, dam_uid as d
       from catalog.animal where uid > $1 order by uid limit $2`, [String(after), n]);
  const out = { rows: rows.map((r) => [r.uid, r.sex || '', r.y && /^\d{4}$/.test(r.y) ? Number(r.y) : 0, r.s || '', r.d || '']),
    next: rows.length === n ? rows[rows.length - 1].uid : null };
  if (!after) {
    const [t] = await query(`select greatest(reltuples, 0)::bigint as n from pg_class where oid = 'catalog.animal'::regclass`);
    out.total = Number(t?.n ?? 0);
  }
  return out;
}
