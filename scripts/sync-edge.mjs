// Copies the herd graph's shared code into the edge function (it deploys as a
// folder and cannot import from netlify/lib). `--check` fails when stale.
import { readFile, writeFile } from 'node:fs/promises';

const FILES = ['graph.mjs', 'graph-http.mjs'];
const check = process.argv.includes('--check');
let stale = false;
for (const f of FILES) {
  const src = await readFile(new URL(`../netlify/lib/${f}`, import.meta.url), 'utf8');
  const dest = new URL(`../supabase/functions/catalog-graph/${f}`, import.meta.url);
  const have = await readFile(dest, 'utf8').catch(() => null);
  if (have === src) continue;
  if (check) { console.error(`supabase/functions/catalog-graph/${f} is out of date; run npm run sync:edge`); stale = true; } else await writeFile(dest, src);
}
process.exit(stale ? 1 : 0);
