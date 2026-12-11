/**
 * /api/graph/* on the board's site. The herd graph reads the catalog in
 * Postgres, but this site holds no database password: it forwards each request
 * to the `catalog-graph` Supabase edge function, which runs beside the database
 * and answers as the read-only `catalog_reader` role. The URL is public (the
 * catalog is public registry pedigree data and every route is a bounded
 * neighborhood, see lib/graph.mjs). GRAPH_EDGE_URL overrides it for a preview.
 */
const EDGE = (process.env.GRAPH_EDGE_URL ?? 'https://fcjiummxpacwriwopcho.supabase.co/functions/v1/catalog-graph').replace(/\/$/, '');
const ROUTES = new Set(['search', 'neighborhood', 'herd', 'animal', 'breeds', 'dump']);

export default async (request) => {
  const url = new URL(request.url);
  const route = url.pathname.replace(/^\/api\/graph\/?/, '').replace(/\/$/, '');
  if (!ROUTES.has(route)) return fail(404, 'unknown_route', 'No such graph route.');
  try {
    const res = await fetch(`${EDGE}/${route}${url.search}`, { signal: AbortSignal.timeout(20_000) });
    const headers = new Headers({
      'content-type': 'application/json',
      'x-content-type-options': 'nosniff',
      'x-robots-tag': 'noindex, nofollow',
    });
    const cache = res.headers.get('cache-control');
    if (cache) headers.set('cache-control', cache);
    return new Response(await res.text(), { status: res.status, headers });
  } catch {
    return fail(502, 'query_failed', 'The catalog did not answer.');
  }
};

const fail = (status, error, message) =>
  new Response(JSON.stringify({ error, message }), { status, headers: { 'content-type': 'application/json' } });

export const config = { path: '/api/graph/*' };
