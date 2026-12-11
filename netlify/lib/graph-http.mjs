import * as graph from './graph.mjs';

/**
 * The herd graph's HTTP routes, independent of where they run. They run in the
 * Supabase edge function `catalog-graph` (next to the database, which is how
 * the Netlify site gets no database password at all) and in scripts/dev-graph.mjs
 * against a local Postgres. `query(sql, params)` returns rows.
 *
 * Routes are the last path segment: search, neighborhood, herd, animal, breeds, dump.
 */
const HEADERS = {
  'content-type': 'application/json',
  'x-content-type-options': 'nosniff',
  'x-robots-tag': 'noindex, nofollow',
};
const json = (body, status = 200, extra = {}) =>
  new Response(JSON.stringify(body), { status, headers: { ...HEADERS, ...extra } });

let breedCache = { at: 0, rows: null };

export async function handle(request, query) {
  const url = new URL(request.url);
  const route = url.pathname.replace(/\/+$/, '').split('/').pop();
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
      case 'dump': // 30k rows is ~2 MB: cache a day, the catalog changes slowly
        return json(await graph.dump(query, { after: url.searchParams.get('after') ?? '', limit: g('limit') }), 200, { 'cache-control': 'public, max-age=3600' });
      default:
        return json({ error: 'unknown_route' }, 404);
    }
  } catch (err) {
    // Never echo the driver's message: it can carry the host name.
    console.error('catalog-graph', route, err?.code, err?.message);
    return json({ error: 'query_failed', message: err?.code === '57014' ? 'That took too long. Narrow the search.' : 'The catalog did not answer.' }, 502);
  }
}
