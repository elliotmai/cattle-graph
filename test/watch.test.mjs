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
