import pg from 'pg';
import * as graph from '../lib/graph.mjs';

/**
 * JSON behind /graph. Reads the catalog in Postgres as catalog_reader (select
 * only, 15 s statement timeout) through CATALOG_DATABASE_URL -- the same
 * variable GalaxyFarm reads. The catalog is public registry pedigree data and
 * the role cannot write; the real guard against abuse is that every route
 * answers a bounded neighborhood (see lib/graph.mjs), never a table.
 */
const HEADERS = {
  'content-type': 'application/json',
  'x-content-type-options': 'nosniff',
  'x-robots-tag': 'noindex, nofollow',
};

let pool;
const getPool = () => {
  const url = (process.env.CATALOG_DATABASE_URL ?? '').trim();
  if (!url) return null;
  // One small pool per warm function. The transaction pooler (:6543) hands
  // back server connections between statements, so keep this tiny.
  pool ??= new pg.Pool({ connectionString: url, max: 3, idleTimeoutMillis: 10_000, ssl: /@(localhost|127\.0\.0\.1)[:/]/.test(url) ? false : { rejectUnauthorized: false } });
  return pool;
};

const json = (body, status = 200, extra = {}) =>
  new Response(JSON.stringify(body), { status, headers: { ...HEADERS, ...extra } });

let breedCache = { at: 0, rows: null };

export default async (request) => {
  const p = getPool();
  if (!p) return json({ error: 'not_configured', message: 'CATALOG_DATABASE_URL is not set on this site.' }, 503);
  const query = async (sql, params) => (await p.query(sql, params)).rows;

  const url = new URL(request.url);
  const route = url.pathname.replace(/^\/api\/graph\/?/, '');
  const g = (k, d = '') => (url.searchParams.get(k) ?? d).slice(0, 80);
  const cache = { 'cache-control': 'public, max-age=60' };

  try {
    switch (route) {
      case 'search':
        return json({ results: await graph.search(query, { q: g('q'), breed: g('breed'), sex: g('sex'), owner: g('owner'), limit: g('limit') }) }, 200, cache);
      case 'neighborhood': {
        const uid = g('uid');
        if (!uid) return json({ error: 'uid_required' }, 400);
        const out = await graph.neighborhood(query, uid, { up: g('up', '3'), down: g('down', '0'), sibs: g('sibs') === '1' });
        return out.nodes.length ? json(out, 200, cache) : json({ error: 'not_found' }, 404);
      }
      case 'herd':
        return json(await graph.herd(query, g('owner'), { sex: g('sex'), breed: g('breed') }), 200, cache);
      case 'animal': {
        const out = await graph.detail(query, g('uid'));
        return out ? json(out, 200, cache) : json({ error: 'not_found' }, 404);
      }
      case 'breeds': {
        if (!breedCache.rows || Date.now() - breedCache.at > 3_600_000) {
          breedCache = { at: Date.now(), rows: await graph.breeds(query) };
        }
        return json({ breeds: breedCache.rows }, 200, { 'cache-control': 'public, max-age=3600' });
      }
      default:
        return json({ error: 'unknown_route' }, 404);
    }
  } catch (err) {
    // Never echo the driver's message: it can carry the host name.
    console.error('graph-api', route, err?.code, err?.message);
    return json({ error: 'query_failed', message: err?.code === '57014' ? 'That took too long. Narrow the search.' : 'The catalog did not answer.' }, 502);
  }
};

export const config = { path: '/api/graph/*' };
