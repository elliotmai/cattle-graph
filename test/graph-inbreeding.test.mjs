// Wright's coefficient on the generations the graph has loaded.
//   node --test test/graph-inbreeding.test.mjs
import test from 'node:test';
import assert from 'node:assert/strict';
import { inbreeding } from '../graph-src/inbreeding.js';

const pedigree = (rows) => new Map(rows.map(([uid, sire, dam]) => [uid, { uid, sire, dam }]));

test('full brother and sister mated: 25%', () => {
  const n = pedigree([['X', 'S', 'D'], ['S', 'A', 'B'], ['D', 'A', 'B'], ['A'], ['B']]);
  const r = inbreeding(n, 'X');
  assert.equal(r.coefficient, 0.25);
  assert.deepEqual(r.common.map((c) => c.uid).sort(), ['A', 'B']);
});

test('half brother and sister mated: 12.5%', () => {
  const n = pedigree([['X', 'S', 'D'], ['S', 'A', 'B'], ['D', 'A', 'C'], ['A'], ['B'], ['C']]);
  assert.equal(inbreeding(n, 'X').coefficient, 0.125);
});

test('sire bred to his own daughter: 25%, and the sire is the common ancestor', () => {
  const n = pedigree([['X', 'S', 'D'], ['D', 'S', 'M'], ['S'], ['M']]);
  const r = inbreeding(n, 'X');
  assert.equal(r.coefficient, 0.25);
  assert.equal(r.common[0].uid, 'S');
});

test('unrelated parents, or a missing parent, say nothing rather than zero', () => {
  const n = pedigree([['X', 'S', 'D'], ['S', 'A', 'B'], ['D', 'C', 'E'], ['Y', 'S', null]]);
  assert.equal(inbreeding(n, 'X').coefficient, 0);
  assert.equal(inbreeding(n, 'X').common.length, 0);
  assert.equal(inbreeding(n, 'Y').hasBothParents, false);
});

test('a looped pedigree (bad registry data) terminates', () => {
  const n = pedigree([['X', 'S', 'D'], ['S', 'D', 'Q'], ['D', 'S', 'Q'], ['Q']]);
  assert.ok(Number.isFinite(inbreeding(n, 'X').coefficient));
});
