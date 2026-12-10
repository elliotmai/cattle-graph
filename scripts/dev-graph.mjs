// Local preview of the herd graph: serves public/ and runs the graph-api
// function against a throwaway Postgres (see test/fixtures/seed_catalog.sql).
//   CATALOG_DATABASE_URL=postgresql://dev:dev@localhost/cattle_dev node scripts/dev-graph.mjs
import http from 'node:http';
import { readFile } from 'node:fs/promises';
import { extname, join } from 'node:path';
import api from '../netlify/functions/graph-api.mjs';

const TYPES = { '.html': 'text/html', '.js': 'text/javascript', '.css': 'text/css', '.png': 'image/png', '.ico': 'image/x-icon' };
const port = Number(process.env.PORT ?? 8888);
http.createServer(async (req, res) => {
  const url = new URL(req.url, `http://localhost:${port}`);
  if (url.pathname.startsWith('/api/graph/')) {
    const r = await api(new Request(url));
    res.writeHead(r.status, Object.fromEntries(r.headers)); res.end(await r.text()); return;
  }
  let path = url.pathname.endsWith('/') ? `${url.pathname}index.html` : url.pathname;
  if (path === '/graph') path = '/graph/index.html';
  try {
    const body = await readFile(join('public', path));
    res.writeHead(200, { 'content-type': TYPES[extname(path)] ?? 'application/octet-stream' }); res.end(body);
  } catch { res.writeHead(404); res.end('not found'); }
}).listen(port, () => console.log(`http://localhost:${port}/graph`));
