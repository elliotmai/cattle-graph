// Supabase edge function: the herd graph's read API (cattle-graph /graph).
//
// graph.mjs and graph-http.mjs here are copies of netlify/lib/ -- run
// `npm run sync:edge` after changing either; CI fails when they differ.
//
// Every request runs in a READ ONLY transaction with a 15 s timeout, so the
// server refuses any write whatever the connection's privileges (SUPABASE_DB_URL
// is the platform's own, more privileged than catalog_reader; SET ROLE
// catalog_reader would narrow it, but postgres is not a member of that role --
// `grant catalog_reader to postgres` would allow it). No password lives
// anywhere else: the Netlify site just forwards requests here.
import postgres from 'npm:postgres@3.4.5';
import { handle } from './graph-http.mjs';

const sql = postgres(Deno.env.get('SUPABASE_DB_URL')!, { max: 3, idle_timeout: 10, prepare: false });

Deno.serve((request: Request) => {
  if (request.method !== 'GET') return new Response('Method not allowed', { status: 405 });
  return sql.begin('read only', async (tx) => {
    await tx.unsafe("set local statement_timeout = '15s'");
    return handle(request, async (text: string, params: unknown[] = []) => [...(await tx.unsafe(text, params as never[]))]);
  });
});
