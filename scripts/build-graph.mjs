// Bundles the herd graph page (graph-src/ -> public/graph/). Netlify's build
// command is empty on purpose, so the bundle is committed; CI rebuilds it and
// fails when the committed copy is stale (npm run build:graph && git diff --exit-code).
import { build } from 'esbuild';
import { copyFile } from 'node:fs/promises';

await build({
  entryPoints: ['graph-src/app.js'], outfile: 'public/graph/app.js', bundle: true, minify: true,
  format: 'iife', target: 'es2020', legalComments: 'none', logLevel: 'info',
});
await copyFile('graph-src/graph.css', 'public/graph/graph.css');
