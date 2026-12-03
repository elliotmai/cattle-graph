import { test } from 'node:test';
import assert from 'node:assert/strict';
import { watch, crawlState, STALE_SEC, NODE_EVERY_SEC, DAILY_SEC } from '../netlify/lib/watch.mjs';

const T0 = Date.parse('2026-12-03T20:00:00Z');
const iso = (ms) => new Date(ms).toISOString();
const board = (over = {}, at = T0) => ({
  association: 'SIMM', state: 'running', done: 100, pending: 900, failed: 0,
  rate_per_min: 20, pct: 10, updated_at: iso(at), ...over,
});

test('crawlState reads the four outcomes', () => {
  assert.equal(crawlState(board(), T0), 'running');
  assert.equal(crawlState(board(), T0 + (STALE_SEC + 1) * 1000), 'stale');
  assert.equal(crawlState(board({ state: 'blocked' }), T0), 'blocked');
  assert.equal(crawlState(board({ state: 'idle', pending: 0 }), T0), 'finished');
  assert.equal(crawlState(board({ state: 'idle' }), T0), 'stopped');
});

test('first sighting reports a node and a start, never the phone', () => {
  const { state, brain, notify } = watch(null, [board()], T0);
  assert.equal(brain.length, 1);
  assert.equal(brain[0].node.key, 'crawl:SIMM');
  assert.equal(brain[0].node.kind, 'session');
  assert.equal(brain[0].node.status, 'working');
  assert.equal(brain[0].node.attrs.breed, 'Simmental');
  assert.equal(brain[0].node.attrs.total, 1000);
  assert.equal(brain[0].event.type, 'crawl_start');
  assert.deepEqual(notify, []);
  assert.equal(state.breeds.SIMM.state, 'running');
});

test('a finished breed already done at first sighting is not news', () => {
  const { notify } = watch(null, [board({ state: 'idle', pending: 0 })], T0);
  assert.deepEqual(notify, []);
});

test('nothing new within five minutes sends nothing', () => {
  const s1 = watch(null, [board()], T0).state;
  const r = watch(s1, [board({}, T0 + 60e3)], T0 + 60e3);
  assert.deepEqual(r.brain, []);
  const later = T0 + NODE_EVERY_SEC * 1000;
  const r2 = watch(s1, [board({}, later)], later);
  assert.equal(r2.brain.length, 1);
  assert.equal(r2.brain[0].event, undefined, 'a refresh is node-only');
});

test('blocked: Needs you, phone alert, then cleared when it resumes', () => {
  const s1 = watch(null, [board()], T0).state;
  const b = watch(s1, [board({ state: 'blocked' })], T0 + 1000);
  assert.equal(b.brain[0].node.status, 'waiting');
  assert.equal(b.brain[0].event.type, 'crawl_blocked');
  assert.equal(b.brain[0].event.next_owner, 'you');
  assert.equal(b.notify.length, 1);
  assert.match(b.notify[0].title, /Simmental crawl blocked/);
  const r = watch(b.state, [board({}, T0 + 2000)], T0 + 2000);
  assert.equal(r.brain[0].event.type, 'crawl_resumed');
  assert.equal(r.brain[0].event.next_owner, 'nothing');
  assert.deepEqual(r.notify, []);
});

test('finishing says whether the box is free for a new breed', () => {
  const other = { ...board(), association: 'LIMI' };
  const s1 = watch(null, [board(), other], T0).state;
  const busy = watch(s1, [board({ state: 'idle', pending: 0 }), other], T0 + 1000);
  assert.equal(busy.notify.length, 1);
  assert.match(busy.notify[0].message, /Limousin still crawling/);

  const s2 = watch(null, [board()], T0).state;
  const free = watch(s2, [board({ state: 'idle', pending: 0 })], T0 + 1000);
  assert.match(free.notify[0].message, /ready for a new one/);
  assert.equal(free.brain[0].node.status, 'done');
});

test('one progress line a day while running', () => {
  const s1 = watch(null, [board()], T0).state;
  const day = T0 + DAILY_SEC * 1000;
  const r = watch(s1, [board({}, day)], day);
  assert.equal(r.brain[0].event.type, 'crawl_progress');
  assert.match(r.brain[0].event.summary, /to go\.$/);
  assert.equal(r.brain[0].event.next_owner, undefined);
});

test('a quiet crawler is reported once, without the phone', () => {
  const s1 = watch(null, [board()], T0).state;
  const late = T0 + (STALE_SEC + 60) * 1000;
  const r = watch(s1, [board()], late);
  assert.equal(r.brain[0].event.type, 'crawl_stale');
  assert.deepEqual(r.notify, []);
});

test('reports carry counts only, never an animal', () => {
  const { brain } = watch(null, [board({ current: { association: 'SIMM', reg: '1', name: 'X' } })], T0);
  assert.equal(JSON.stringify(brain).includes('"reg"'), false);
});

test('a finished breed re-opened by the refresh is a refresh, never a phone alert', () => {
  const s1 = watch(null, [board()], T0).state;
  const fin = watch(s1, [board({ state: 'idle', pending: 0, done: 1000 })], T0 + 1000);
  assert.equal(fin.notify.length, 1, 'the first finish pages');
  const again = watch(fin.state, [board({ done: 1000, pending: 300 }, T0 + 2000)], T0 + 2000);
  assert.equal(again.brain[0].event.type, 'crawl_refresh');
  assert.equal(again.brain[0].node.attrs.refresh, true);
  const done2 = watch(again.state, [board({ state: 'idle', pending: 0, done: 1012 }, T0 + 3000)], T0 + 3000);
  assert.equal(done2.brain[0].event.type, 'crawl_refreshed');
  assert.match(done2.brain[0].event.summary, /12 more read/);
  assert.deepEqual(done2.notify, []);
});

test('a breed first seen finished is treated as finished before', () => {
  const s1 = watch(null, [board({ state: 'idle', pending: 0 })], T0).state;
  const r = watch(s1, [board({ pending: 50 }, T0 + 1000)], T0 + 1000);
  assert.equal(r.brain[0].event.type, 'crawl_refresh');
});

test('a refused daily retry pages once; an unchanged block stays quiet', () => {
  const s1 = watch(null, [board()], T0).state;
  const b = watch(s1, [board({ state: 'blocked' }, T0 + 1000)], T0 + 1000);
  assert.equal(b.notify.length, 1);
  // Same blocked status published again: nothing new.
  const quiet = watch(b.state, [board({ state: 'blocked' }, T0 + 1000)], T0 + 2000 + NODE_EVERY_SEC * 1000);
  assert.deepEqual(quiet.notify, []);
  // The retry probe was refused: a fresh blocked status.
  const again = watch(quiet.state, [board({ state: 'blocked' }, T0 + 86400e3)], T0 + 86400e3);
  assert.equal(again.notify.length, 1);
  assert.match(again.notify[0].title, /Simmental still blocked/);
  assert.equal(again.brain[0].event.type, 'crawl_retry_failed');
  // And it does not page again until the next refusal.
  const after = watch(again.state, [board({ state: 'blocked' }, T0 + 86400e3)], T0 + 86400e3 + 60e3);
  assert.deepEqual(after.notify, []);
});
