import cytoscape from 'cytoscape';
import dagre from 'cytoscape-dagre';
import {
  createIcons, ArrowLeft, Search, X, SlidersHorizontal, GitFork, Users, ZoomIn, ZoomOut, Maximize,
  LayoutDashboard, Minus, Plus, ArrowUpFromLine, ArrowDownToLine, Split, Crosshair, Dna, Telescope, Filter, Pause, Play, RotateCw,
} from 'lucide';
import { inbreeding } from './inbreeding.js';
import { createDump } from './dump.js';

cytoscape.use(dagre);
const ICONS = { ArrowLeft, Search, X, SlidersHorizontal, GitFork, Users, ZoomIn, ZoomOut, Maximize, LayoutDashboard, Minus, Plus, ArrowUpFromLine, ArrowDownToLine, Split, Crosshair, Dna, Telescope, Filter, Pause, Play, RotateCw };
const icons = () => createIcons({ icons: ICONS });

const BREED = {
  CHIA: 'Chianina', MAINE: 'Maine-Anjou', SHORT: 'Shorthorn', SIMM: 'Simmental', LIMI: 'Limousin', BRAUN: 'Braunvieh',
  GELB: 'Gelbvieh', ANGUS: 'Angus', ANGUSHB: 'Angus', RED: 'Red Angus', HERF: 'Hereford', BRAH: 'Brahman',
  SGBI: 'Santa Gertrudis', BBU: 'Beefmaster', BELT: 'Belted Galloway', CHAR: 'Charolais', TAUS: 'Tarentaise',
  AKAU: 'Akaushi', SALERS: 'Salers',
};
const breedName = (c) => BREED[String(c).toUpperCase()] ?? c;

const $ = (id) => document.getElementById(id);
const el = (tag, props = {}, ...kids) => {
  const n = document.createElement(tag);
  Object.entries(props).forEach(([k, v]) => (k.includes('-') ? n.setAttribute(k, v) : (n[k] = v)));
  kids.flat().forEach((k) => n.append(k));
  return n;
};
const framed = window.parent !== window;

/* ---------------- state ---------------- */
const S = {
  focus: null, mode: null, herd: null, selected: null, view: 'graph', // 'graph' (filtered) or 'all' (whole catalog)
  up: 3, down: 1,
  f: { breed: '', sex: '', owner: '', carrier: false, full: false },
  nodes: new Map(), // uid -> node data from the API
  common: new Set(),
};

/* ---------------- api ---------------- */
let inflight = 0;
async function api(path, params = {}, signal) {
  const qs = new URLSearchParams(Object.entries(params).filter(([, v]) => v !== '' && v != null && v !== false)).toString();
  const res = await fetch(`/api/graph/${path}${qs ? `?${qs}` : ''}`, { signal });
  const body = await res.json().catch(() => ({}));
  if (!res.ok) { const e = new Error(body.message || body.error || `HTTP ${res.status}`); e.code = body.error; throw e; }
  return body;
}
function busy(text) {
  const s = $('status');
  if (!text) { inflight = Math.max(0, inflight - 1); if (!inflight) s.hidden = true; return; }
  inflight += 1; s.replaceChildren(el('span', { className: 'spin' }), text); s.hidden = false;
}
function note(text, ms = 3500) {
  const s = $('status'); s.replaceChildren(text); s.hidden = false;
  clearTimeout(note.t); note.t = setTimeout(() => { if (!inflight) s.hidden = true; }, ms);
}

/* ---------------- graph ---------------- */
const css = (v) => getComputedStyle(document.documentElement).getPropertyValue(v).trim();
function styleSheet() {
  const ink = css('--ink'); const paper = css('--paper'); const card = css('--card');
  return [
    { selector: 'node', style: {
      shape: 'round-rectangle', width: 150, height: 36, label: 'data(label)', 'font-size': 12, 'font-family': css('--sans'),
      'font-weight': 600, color: '#fff', 'text-valign': 'center', 'text-halign': 'center', 'text-wrap': 'ellipsis',
      'text-max-width': 134, 'background-color': css('--unk'), 'border-width': 2, 'border-color': card,
      'min-zoomed-font-size': 7, 'transition-property': 'opacity', 'transition-duration': 150 } },
    { selector: 'node[sex = "M"]', style: { 'background-color': css('--bull') } },
    { selector: 'node[sex = "F"]', style: { 'background-color': css('--cow') } },
    { selector: 'node[?pedOnly]', style: { 'background-opacity': 0.12, color: ink, 'border-style': 'dashed', 'border-color': css('--unk') } },
    { selector: 'node[?outside]', style: { 'background-opacity': 0.18, color: ink, 'border-style': 'dashed', 'border-color': css('--unk') } },
    { selector: 'node[?carrier]', style: { 'border-width': 3, 'border-color': css('--carrier') } },
    { selector: 'node.common', style: { 'border-width': 4, 'border-color': css('--common'), 'border-style': 'solid' } },
    { selector: 'node.focus', style: { width: 176, height: 44, 'font-size': 14, 'border-width': 4, 'border-color': ink, 'text-max-width': 160 } },
    { selector: 'node.compact', style: { width: 108, height: 26, 'font-size': 10.5, 'text-max-width': 98, 'border-width': 1.5 } },
    { selector: 'node:selected', style: { 'overlay-color': css('--teal'), 'overlay-opacity': 0.22, 'overlay-padding': 7, 'border-color': ink } },
    { selector: 'node.faded', style: { opacity: 0.2 } },
    { selector: 'edge', style: { width: 2, 'curve-style': 'bezier', 'line-color': css('--edge-sire'), 'target-arrow-shape': 'none', opacity: 0.9 } },
    { selector: 'edge[role = "dam"]', style: { 'line-color': css('--edge-dam') } },
    { selector: 'edge.hot', style: { width: 3.5, opacity: 1 } },
    { selector: 'edge.faded', style: { opacity: 0.12 } },
    { selector: 'edge.ci', style: { width: 3.5, 'line-color': css('--common') } },
    { selector: ':parent', style: { 'background-color': paper } },
  ];
}
const cy = cytoscape({
  container: $('cy'), wheelSensitivity: 0.25, minZoom: 0.08, maxZoom: 2.5, boxSelectionEnabled: false, style: styleSheet(),
  autoungrabify: false,
});
matchMedia('(prefers-color-scheme: dark)').addEventListener('change', () => cy.style(styleSheet()));

function addNodes(list) {
  const fresh = [];
  list.forEach((n) => {
    S.nodes.set(n.uid, { ...S.nodes.get(n.uid), ...n });
    const d = dataOf(S.nodes.get(n.uid));
    const ex = cy.getElementById(n.uid);
    if (ex.length) ex.data(d); else fresh.push({ group: 'nodes', data: d });
  });
  cy.add(fresh);
  // Link every loaded animal to whichever of its parents is on screen.
  const edges = [];
  S.nodes.forEach((n) => {
    [['sire', n.sire], ['dam', n.dam]].forEach(([role, p]) => {
      const id = `${p}>${n.uid}`;
      if (p && cy.getElementById(p).length && cy.getElementById(n.uid).length && !cy.getElementById(id).length) {
        edges.push({ group: 'edges', data: { id, source: p, target: n.uid, role } });
      }
    });
  });
  cy.add(edges);
  return fresh.length;
}
const dataOf = (n) => ({
  id: n.uid, label: n.name, sex: n.sex, pedOnly: n.pedigreeOnly && !n.outside, outside: !!n.outside,
  carrier: n.carrier.length > 0,
});

let layoutRun;
function layout({ fit = false, animate = true } = {}) {
  layoutRun?.stop();
  const n = cy.nodes().length;
  const herd = S.mode === 'herd';
  cy.nodes().toggleClass('compact', herd);
  const opts = herd && n > 40
    ? { name: 'cose', animate: false, fit, padding: 40, nodeRepulsion: () => 60000, idealEdgeLength: () => 130, edgeElasticity: () => 80, gravity: 0.35, numIter: 800, randomize: true, componentSpacing: 80, nodeOverlap: 40, nodeDimensionsIncludeLabels: true }
    : { name: 'dagre', rankDir: 'LR', nodeSep: 14, rankSep: 70, edgeSep: 8, ranker: 'network-simplex', animate: animate && n < 250 ? 'end' : false, animationDuration: 260, animationEasing: 'ease-out-cubic', fit, padding: 40 };
  layoutRun = cy.layout(opts);
  layoutRun.run();
}

function paintFocus() {
  cy.nodes().removeClass('focus');
  if (S.focus) cy.getElementById(S.focus).addClass('focus');
}

/* Fit everything, but never smaller than text can be read: a deep pedigree on a phone would
   otherwise shrink to specks, so past that point center on the animal and let people pan. */
function fitSmart(uid) {
  cy.fit(cy.nodes(), 40);
  const floor = cy.width() < 600 ? 0.62 : 0.5;
  if (cy.zoom() < floor && uid) { cy.zoom({ level: floor, renderedPosition: { x: cy.width() / 2, y: cy.height() / 2 } }); cy.center(cy.getElementById(uid)); }
}

/* ---------------- loading ---------------- */
let loadSeq = 0;
async function openAnimal(uid, { push = true, keepSheet = false } = {}) {
  const seq = ++loadSeq; leaveAll();
  hideResults(); $('empty').hidden = true; if (!keepSheet) setFilters(false);
  busy('Loading pedigree');
  try {
    const out = await api('neighborhood', { uid, up: S.up, down: S.down });
    if (seq !== loadSeq) return;
    reset(); S.mode = 'focus'; S.focus = uid;
    addNodes(out.nodes); paintFocus(); chrome(true);
    layout({ fit: true, animate: false });
    select(uid, { fit: false });
    applyFilters(); fitCanvas(); fitSmart(uid);
    if (out.truncated) note('This animal has many relatives. Showing the newest first.');
    if (push) history.pushState({ uid }, '', `?a=${encodeURIComponent(uid)}`);
    cy.one('layoutstop', () => cy.fit(cy.nodes(), 48));
  } catch (e) {
    fail(e);
  } finally { busy(); }
}

async function openHerd(owner, { push = true } = {}) {
  const seq = ++loadSeq; leaveAll();
  hideResults(); $('empty').hidden = true; setFilters(false);
  busy(`Loading ${owner}`);
  try {
    const out = await api('herd', { owner, sex: S.f.sex, breed: S.f.breed });
    if (seq !== loadSeq) return;
    if (!out.nodes.length) { showEmpty({ title: 'No animals for that owner', body: 'Check the spelling, or try a shorter part of the name. Owner names come from the registry, for example "Eastview Maines".' }); return; }
    reset(); S.mode = 'herd'; S.herd = owner; S.focus = null;
    addNodes(out.nodes); chrome(true);
    layout({ fit: true, animate: false });
    applyFilters();
    cy.one('layoutstop', () => cy.fit(cy.nodes(), 40));
    note(out.truncated ? `Showing the first ${out.nodes.filter((n) => !n.outside).length} animals of ${owner}. Add a breed or sex filter to narrow it.` : `${out.nodes.filter((n) => !n.outside).length} animals. Dashed boxes are sires and dams outside this herd that link two or more of these animals.`, 6000);
    if (push) history.pushState({ herd: owner }, '', `?herd=${encodeURIComponent(owner)}`);
  } catch (e) { fail(e); } finally { busy(); }
}

function reset() {
  cy.elements().remove(); S.nodes.clear(); S.common.clear(); S.selected = null; $('card').hidden = true;
}
function chrome(on) { $('tools').hidden = !on; $('legend').hidden = !on; }
function showEmpty({ title, body, err }) {
  reset(); chrome(false);
  const e = $('empty'); e.hidden = false; e.classList.toggle('err', !!err);
  e.querySelector('h2').textContent = title; e.querySelector('.empty-card > p').textContent = body;
  e.querySelector('.herd-form').hidden = !!err;
}
function fail(e) {
  if (e.name === 'AbortError') return;
  if (e.code === 'not_configured') {
    showEmpty({ err: true, title: 'The catalog is not connected here', body: 'This site has no catalog connection yet, so there is nothing to draw. Ask whoever runs the crawl board to add the catalog connection to this site.' });
  } else if (S.nodes.size) {
    note(e.message || 'Something went wrong. Try again.', 5000);
  } else {
    showEmpty({ err: true, title: 'That did not load', body: `${e.message || 'The catalog did not answer.'} Try again in a moment.` });
  }
}

/* expand one step from a node: parents, offspring or siblings */
async function expand(uid, kind) {
  busy('Adding relatives');
  try {
    const out = await api('neighborhood', { uid, up: kind === 'parents' ? 1 : 0, down: kind === 'offspring' ? 1 : 0, sibs: kind === 'siblings' ? '1' : '' });
    const added = addNodes(out.nodes);
    if (added) { layout({ animate: true }); } else note('Everything related is already on screen.');
    if (out.truncated) note('Showing the newest relatives first. This animal has many.');
    applyFilters(); select(uid, { fit: false }); S.common.size && recomputeCommon();
  } catch (e) { fail(e); } finally { busy(); }
}

/* ---------------- selection + card ---------------- */
function select(uid, { fit = true } = {}) {
  S.selected = uid;
  cy.nodes().unselect(); const n = cy.getElementById(uid); n.select();
  cy.edges().removeClass('hot'); n.connectedEdges().addClass('hot');
  if (fit) cy.animate({ center: { eles: n }, duration: 220 });
  renderCard(uid);
}
cy.on('tap', 'node', (e) => select(e.target.id(), { fit: false }));
cy.on('dbltap', 'node', (e) => { const id = e.target.id(); expand(id, 'parents'); expand(id, 'offspring'); });
cy.on('tap', (e) => { if (e.target === cy) { cy.nodes().unselect(); cy.edges().removeClass('hot'); S.selected = null; $('card').hidden = true; } });

const reg = (r) => el('span', { className: 'chip' }, breedName(r.a), ' ', el('code', {}, r.n));

function actBtn(icon, label, count, onClick, why) {
  const b = el('button', { className: 'btn', type: 'button', disabled: !!why }, el('i', { 'data-lucide': icon }), label, count != null ? el('small', {}, String(count)) : '');
  if (why) b.title = why; else b.addEventListener('click', onClick);
  return b;
}

async function renderCard(uid) {
  const n = S.nodes.get(uid); if (!n) return;
  const card = $('card'); card.hidden = false;
  const have = (id) => cy.getElementById(id).length > 0;
  const parentsLeft = [n.sire, n.dam].filter((p) => p && !have(p)).length;
  const hasParents = !!(n.sire || n.dam);
  const kidsOnScreen = cy.getElementById(uid).outgoers('node').length;
  const kidsLeft = Math.max(0, n.kids - kidsOnScreen);

  const head = el('div', { className: 'card-head' }, el('h2', { id: 'cardName' }, n.name),
    el('button', { className: 'icon-btn', type: 'button', 'aria-label': 'Close details', onclick: () => { cy.nodes().unselect(); $('card').hidden = true; S.selected = null; } }, el('i', { 'data-lucide': 'x' })));

  const facts = el('div', { className: 'facts' });
  [[n.sex === 'M' ? 'Bull' : n.sex === 'F' ? 'Cow or heifer' : 'Sex unknown', true], [n.dob ? `Born ${n.dob}` : null], [n.color], [n.horn]].forEach(([t, b]) => { if (t) facts.append(el(b ? 'b' : 'span', {}, t)); });

  const chips = el('div', { className: 'chips' }, n.regs.map(reg));
  n.carrier.forEach((c) => chips.append(el('span', { className: 'chip warn' }, `Carrier: ${c}`)));
  if (n.pedigreeOnly) chips.append(el('span', { className: 'chip' }, 'Seen only in a pedigree'));
  n.owners.forEach((o) => chips.append(el('span', { className: 'chip' }, o)));

  const acts = el('div', { className: 'acts' },
    actBtn('arrow-up-from-line', 'Parents', hasParents ? (parentsLeft ? `+${parentsLeft}` : 'shown') : 'none', () => expand(uid, 'parents'), !hasParents ? 'No parents are recorded for this animal.' : !parentsLeft ? 'Both parents are already on screen.' : ''),
    actBtn('arrow-down-to-line', 'Offspring', n.kids ? (kidsLeft ? `+${n.kids >= 101 ? '100+' : kidsLeft}` : 'shown') : 'none', () => expand(uid, 'offspring'), !n.kids ? 'No offspring are recorded for this animal.' : !kidsLeft ? 'All recorded offspring are on screen.' : ''),
    actBtn('split', 'Siblings', null, () => expand(uid, 'siblings'), !hasParents ? 'Siblings need at least one recorded parent.' : ''),
    actBtn('crosshair', 'Center on this', null, () => openAnimal(uid), uid === S.focus && S.mode === 'focus' ? 'This animal is already the center.' : ''));

  const inb = inbreedingBlock(uid);
  const body = el('div', { className: 'card-body' }, facts, chips, acts, inb, el('div', { id: 'more' }, el('div', { className: 'sk', style: 'width:60%' }), el('div', { className: 'sk', style: 'width:85%' })));
  card.replaceChildren(head, body); icons();

  try {
    const d = await api('animal', { uid });
    if (S.selected !== uid) return;
    const more = $('more'); if (!more) return;
    more.replaceChildren(...moreBlocks(d)); icons();
  } catch { const m = $('more'); if (m) m.replaceChildren(el('p', { className: 'r-note' }, 'The full record did not load.')); }
}

function moreBlocks(d) {
  const out = [];
  if (d.composition?.length) {
    out.push(el('h3', { className: 'sect-h' }, 'Breed makeup'),
      el('div', { className: 'chips' }, d.composition.map((c) => el('span', { className: 'chip' }, `${breedName(c.breed)} ${c.percent != null ? `${Math.round(c.percent)}%` : ''}`))));
  }
  if (d.defects?.length) {
    out.push(el('h3', { className: 'sect-h' }, 'Tested traits'),
      el('div', { className: 'chips' }, d.defects.map((c) => el('span', { className: `chip ${c.status === 'C' ? 'warn' : ''}` }, `${c.defect}: ${c.status === 'F' ? 'free' : c.status === 'C' ? 'carrier' : c.status}`))));
  }
  (d.registrations || []).forEach((r) => {
    const kv = el('dl', { className: 'kv' });
    const add = (k, v) => { if (v != null && v !== '') kv.append(el('dt', {}, k), el('dd', {}, String(v))); };
    add('Name', r.name); add('Owner', r.owner); add('Breeder', r.breeder);
    const epds = r.epds && typeof r.epds === 'object' ? Object.entries(r.epds).filter(([, v]) => v != null).slice(0, 12) : [];
    epds.forEach(([k, v]) => add(k, typeof v === 'object' ? (v.epd ?? v.value ?? JSON.stringify(v)) : v));
    out.push(el('h3', { className: 'sect-h' }, `${breedName(r.a)} ${r.n}${r.stub ? ' (from a pedigree)' : ''}`), kv);
  });
  return out;
}

function inbreedingBlock(uid) {
  const r = inbreeding(S.nodes, uid);
  if (!r.hasBothParents) return '';
  const wrap = el('div', { className: 'inb' });
  if (!r.common.length) {
    wrap.append('No common ancestors in the generations on screen.', el('p', {}, 'Load more generations from the filters to look further back.'));
    return wrap;
  }
  const show = S.common.size > 0;
  wrap.append(el('b', {}, `${(r.coefficient * 100).toFixed(1)}%`), ' inbreeding from what is on screen',
    el('p', {}, `${r.common.length} common ${r.common.length === 1 ? 'ancestor' : 'ancestors'}: ${r.common.slice(0, 3).map((c) => S.nodes.get(c.uid)?.name ?? c.uid).join(', ')}${r.common.length > 3 ? '…' : ''}. A lower bound: older generations not loaded can only raise it.`),
    el('button', { className: 'btn', type: 'button', style: 'margin-top:.5rem', onclick: () => { toggleCommon(uid); renderCard(uid); } }, show ? 'Hide common ancestors' : 'Highlight common ancestors'));
  return wrap;
}
function toggleCommon(uid) {
  if (S.common.size) { S.common.clear(); } else { inbreeding(S.nodes, uid).common.forEach((c) => S.common.add(c.uid)); S.commonFor = uid; }
  paintCommon();
}
function recomputeCommon() { S.common.clear(); inbreeding(S.nodes, S.commonFor ?? S.selected).common.forEach((c) => S.common.add(c.uid)); paintCommon(); }
function paintCommon() {
  cy.nodes().removeClass('common'); cy.edges().removeClass('ci');
  S.common.forEach((u) => cy.getElementById(u).addClass('common'));
  if (S.common.size && S.commonFor) {
    // Draw the lines from the animal up to each common ancestor.
    const up = (id, seen = new Set()) => { if (seen.has(id)) return; seen.add(id); cy.getElementById(id).incomers('edge').forEach((e) => { e.addClass('ci'); up(e.source().id(), seen); }); };
    cy.edges().removeClass('ci'); up(S.commonFor);
  }
}

/* ---------------- filters ---------------- */
function matches(n) {
  const f = S.f;
  if (f.breed && !n.breeds.includes(f.breed)) return false;
  if (f.sex && n.sex !== f.sex) return false;
  if (f.owner && !n.owners.some((o) => o.toLowerCase().includes(f.owner.toLowerCase()))) return false;
  if (f.carrier && !n.carrier.length) return false;
  if (f.full && n.pedigreeOnly) return false;
  return true;
}
function applyFilters() {
  const active = Object.values(S.f).some(Boolean);
  const c = Object.entries(S.f).filter(([, v]) => v).length;
  $('fcount').hidden = !c; $('fcount').textContent = c;
  cy.batch(() => {
    cy.nodes().forEach((node) => { node.toggleClass('faded', active && !matches(S.nodes.get(node.id()))); });
    cy.edges().forEach((e) => e.toggleClass('faded', e.source().hasClass('faded') || e.target().hasClass('faded')));
  });
  if (active && cy.nodes().length) {
    const m = cy.nodes().filter((x) => !x.hasClass('faded')).length;
    $('fHint').textContent = `${m} of ${cy.nodes().length} animals on screen match. Breed, sex and owner also narrow the search.`;
  } else $('fHint').textContent = 'Breed, sex and owner narrow the search and fade other animals in the graph. Changing generations reloads the open animal.';
}
function readFilters() {
  S.f.breed = $('fBreed').value; S.f.sex = document.querySelector('input[name=fSex]:checked').value;
  S.f.owner = $('fOwner').value.trim(); S.f.carrier = $('fCarrier').checked; S.f.full = $('fFull').checked;
  applyFilters(); if (!$('results').hidden) runSearch();
}
['fBreed', 'fOwner', 'fCarrier', 'fFull'].forEach((id) => $(id).addEventListener(id === 'fOwner' ? 'input' : 'change', readFilters));
document.querySelectorAll('input[name=fSex]').forEach((r) => r.addEventListener('change', readFilters));
$('fReset').addEventListener('click', () => {
  $('fBreed').value = ''; $('fOwner').value = ''; $('fCarrier').checked = false; $('fFull').checked = false;
  document.querySelector('input[name=fSex][value=""]').checked = true; readFilters();
});
const stepper = (id, key, lo, hi) => {
  const set = (v) => { S[key] = Math.min(hi, Math.max(lo, v)); $(`${id}Val`).textContent = S[key]; $(`${id}Minus`).disabled = S[key] <= lo; $(`${id}Plus`).disabled = S[key] >= hi; };
  $(`${id}Minus`).addEventListener('click', () => { set(S[key] - 1); reloadFocus(); });
  $(`${id}Plus`).addEventListener('click', () => { set(S[key] + 1); reloadFocus(); });
  set(S[key]);
};
const reloadFocus = (() => { let t; return () => { clearTimeout(t); t = setTimeout(() => { if (S.mode === 'focus' && S.focus) openAnimal(S.focus, { push: false, keepSheet: true }); }, 450); }; })();
stepper('up', 'up', 1, 6); stepper('down', 'down', 0, 3);

function setFilters(open) {
  $('filters').hidden = !open; $('filterBtn').setAttribute('aria-expanded', String(open)); $('scrim').hidden = !open;
  if (open) $('filters').querySelector('select').focus(); else if (document.activeElement && $('filters').contains(document.activeElement)) $('filterBtn').focus();
}
$('filterBtn').addEventListener('click', () => setFilters($('filters').hidden));
$('fclose').addEventListener('click', () => setFilters(false));
$('fDone').addEventListener('click', () => setFilters(false));
$('scrim').addEventListener('click', () => setFilters(false));

/* ---------------- search ---------------- */
let sc; let st; let results = []; let active = -1;
const rbox = $('results'); const qin = $('q');
function hideResults() { rbox.hidden = true; qin.setAttribute('aria-expanded', 'false'); active = -1; qin.removeAttribute('aria-activedescendant'); }
function showResults() { rbox.hidden = false; qin.setAttribute('aria-expanded', 'true'); }
async function runSearch() {
  const q = qin.value.trim();
  $('qclear').hidden = !q;
  if (q.length < 2 && !(S.view === 'graph' && S.f.owner)) { hideResults(); return; }
  sc?.abort(); sc = new AbortController();
  rbox.replaceChildren(el('li', { className: 'r-note', role: 'presentation' }, 'Searching…')); showResults();
  try {
    const f = S.view === 'all' ? {} : S.f;
    const out = await api('search', { q, breed: f.breed, sex: f.sex, owner: f.owner }, sc.signal);
    results = out.results; active = -1;
    if (!results.length) {
      rbox.replaceChildren(el('li', { className: 'r-note', role: 'presentation' }, el('strong', {}, 'No animals found'),
        'Try fewer letters, a registration number, or clear a filter.')); return;
    }
    rbox.replaceChildren(...results.map((r, i) => el('li', { role: 'option', id: `opt${i}`, onclick: () => go(r.uid), onmousemove: () => mark(i) },
      el('span', { className: `dot ${r.sex ?? ''}` }), el('span', { className: 'r-name' }, r.name),
      el('span', { className: 'r-meta' }, [r.regs.slice(0, 2).map((g) => `${breedName(g.a)} ${g.n}`).join(' · '), r.dob].filter(Boolean).join(' · ') || r.uid))));
  } catch (e) {
    if (e.name === 'AbortError') return;
    if (e.code === 'not_configured') { hideResults(); fail(e); return; }
    rbox.replaceChildren(el('li', { className: 'r-note', role: 'presentation' }, el('strong', {}, 'Search did not finish'), e.message));
  }
}
function mark(i) {
  active = i; [...rbox.children].forEach((li, k) => li.setAttribute('aria-selected', String(k === i)));
  qin.setAttribute('aria-activedescendant', `opt${i}`); rbox.children[i]?.scrollIntoView({ block: 'nearest' });
}
qin.addEventListener('input', () => { clearTimeout(st); st = setTimeout(runSearch, 250); $('qclear').hidden = !qin.value; });
/* Picking a hit hides the list but leaves the box focused, so a second tap on it fires no `focus`
   and used to do nothing (usage showed 4 rage taps right after a pick). Show the list on any tap or
   focus, and select the text so typing replaces the last search. */
function reopenResults() { if (qin.value.trim().length >= 2 && rbox.children.length) showResults(); }
qin.addEventListener('focus', () => { reopenResults(); qin.select(); });
qin.addEventListener('click', reopenResults);
qin.addEventListener('keydown', (e) => {
  const n = results.length;
  if (e.key === 'ArrowDown' && n) { e.preventDefault(); mark((active + 1) % n); }
  else if (e.key === 'ArrowUp' && n) { e.preventDefault(); mark((active - 1 + n) % n); }
  else if (e.key === 'Enter') { e.preventDefault(); if (active >= 0) go(results[active].uid); else if (results[0]) go(results[0].uid); else runSearch(); }
  else if (e.key === 'Escape') { hideResults(); }
});
document.addEventListener('pointerdown', (e) => { if (!e.target.closest('.search')) hideResults(); });
$('qclear').addEventListener('click', () => { qin.value = ''; $('qclear').hidden = true; hideResults(); qin.focus(); });
document.addEventListener('keydown', (e) => {
  if (e.key === 'Escape') { if (!$('filters').hidden) setFilters(false); }
  if (e.key === '/' && document.activeElement === document.body) { e.preventDefault(); qin.focus(); }
});

$('herdForm').addEventListener('submit', (e) => { e.preventDefault(); const v = $('herdIn').value.trim(); if (v.length >= 3) openHerd(v); else $('herdIn').setCustomValidity('Enter at least 3 letters of the owner name.'), $('herdIn').reportValidity(); });
$('herdIn').addEventListener('input', () => $('herdIn').setCustomValidity(''));

/* ---------------- tools ---------------- */
const zoomBy = (k) => S.view === 'all' ? dump?.zoom(k) : cy.animate({ zoom: { level: cy.zoom() * k, renderedPosition: { x: cy.width() / 2, y: cy.height() / 2 } }, duration: 160 });
$('zin').addEventListener('click', () => zoomBy(1.4));
$('zout').addEventListener('click', () => zoomBy(1 / 1.4));
$('fit').addEventListener('click', () => (S.view === 'all' ? dump?.fit() : fitSmart(S.selected ?? S.focus)));
$('relayout').addEventListener('click', () => { layout({ fit: true, animate: false }); });

/* The title read as a button (3 dead taps in a day): it clears the search and refits what is on screen. */
$('home').addEventListener('click', () => {
  clearTimeout(st); sc?.abort(); qin.value = ''; $('qclear').hidden = true; hideResults(); qin.blur();
  if (S.view === 'all') dump?.fit(); else if (S.nodes.size) fitSmart(S.selected ?? S.focus);
});

/* A filter's name is text above its box; tapping the name opens the box, as a person expects. */
document.querySelectorAll('.field > span').forEach((label) => {
  const sel = label.parentElement.querySelector('select');
  if (sel && sel.showPicker) label.addEventListener('click', (e) => { e.preventDefault(); try { sel.showPicker(); } catch { sel.focus(); } });
});

/* The detail card sits beside (desktop) or under (phone) the canvas rather than over it, so the
   animal being read is never hidden behind its own card. */
const stage = document.querySelector('.stage');
function fitCanvas() {
  const card = $('card'); const open = !card.hidden;
  stage.classList.toggle('has-card', open);
  stage.style.setProperty('--card-w', open ? `${card.offsetWidth}px` : '0px');
  stage.style.setProperty('--card-h', open ? `${card.offsetHeight}px` : '0px');
  cy.resize();
}
new ResizeObserver(fitCanvas).observe($('card'));
new MutationObserver(fitCanvas).observe($('card'), { attributes: true, attributeFilter: ['hidden'] });
addEventListener('resize', fitCanvas);

/* ---------------- whole catalog ---------------- */
/* Every animal as a dot, no filters (dump.js). Built on first use; the pages keep streaming
   in the background until the whole catalog is on screen, and the data stays in memory so
   switching back and forth is instant. */
const isTouch = matchMedia('(pointer: coarse)').matches;
let dump = null; let dumpFailed = false;
const num = (n) => n.toLocaleString('en-US');

function ensureDump() {
  if (dump || dumpFailed) return dump;
  dump = createDump({
    glCanvas: $('dumpGl'), overlay: $('dumpOv'), api, breedName, isTouch,
    onPick: (uid) => { if (uid) renderDumpCard(uid); else closeDumpCard(); },
    onState: paintHud,
  });
  if (!dump) dumpFailed = true;
  return dump;
}

function paintHud(s) {
  const text = $('dumpText'); const go = $('dumpGo');
  const of = s.total && !s.done ? ` of about ${num(Math.max(s.total, s.loaded))}` : '';
  let label = ''; let icon = ''; let act = null;
  if (s.error) { text.textContent = `Stopped at ${num(s.loaded)} animals. ${s.error}`; label = 'Try again'; icon = 'rotate-cw'; act = () => dump.start(); }
  else if (s.done) { text.textContent = `All ${num(s.loaded)} animals are on screen.`; }
  else if (s.capped) { text.textContent = `Showing the first ${num(s.loaded)} animals to keep this phone smooth.`; label = 'Load the rest'; icon = 'play'; act = () => dump.loadAll(); }
  else if (s.running) { text.textContent = `Loading animals: ${num(s.loaded)}${of}`; label = 'Pause'; icon = 'pause'; act = () => dump.pause(); }
  else { text.textContent = `Paused at ${num(s.loaded)}${of} animals.`; label = 'Resume'; icon = 'play'; act = () => dump.start(); }
  const pct = s.done ? 100 : s.total ? Math.min(99, Math.round((s.loaded / s.total) * 100)) : 0;
  $('dumpBar').style.width = `${pct}%`; $('dumpMeter').setAttribute('aria-valuenow', String(pct));
  go.hidden = !act;
  if (act) { go.replaceChildren(el('i', { 'data-lucide': icon }), el('span', {}, label)); go.onclick = act; icons(); }
}

async function enterAll({ push = true } = {}) {
  if (S.view === 'all') return;
  if (!ensureDump()) { note('This browser cannot draw the whole catalog. It needs WebGL, which is turned off here.', 6000); return; }
  ++loadSeq; hideResults(); setFilters(false); S.view = 'all';
  $('empty').hidden = true; $('cy').hidden = true; $('dump').hidden = false; $('card').hidden = true;
  $('legend').hidden = true; $('tools').hidden = false; $('relayout').hidden = true;
  const fb = $('filterBtn'); fb.disabled = true; fb.classList.add('filter-off'); fb.title = 'Filters are off in the whole catalog view';
  const b = $('dumpBtn'); b.setAttribute('aria-pressed', 'true'); b.setAttribute('aria-label', 'Back to the filtered graph'); b.title = 'Back to the filtered graph';
  b.replaceChildren(el('i', { 'data-lucide': 'filter' }), el('span', {}, 'Filtered graph')); icons();
  dump.show(); dump.start();
  if (push) history.pushState({ view: 'all' }, '', '?view=all');
  fitCanvas();
}

/** Back to the filtered graph's own screen. Quiet when the whole-catalog view is not open. */
function leaveAll() {
  if (S.view !== 'all') return;
  S.view = 'graph'; dump?.hide(); dump?.clear();
  $('dump').hidden = true; $('cy').hidden = false; $('card').hidden = true; $('relayout').hidden = false;
  const fb = $('filterBtn'); fb.disabled = false; fb.classList.remove('filter-off'); fb.title = '';
  const b = $('dumpBtn'); b.setAttribute('aria-pressed', 'false'); b.setAttribute('aria-label', 'Whole catalog'); b.title = 'Show every animal in the catalog, with no filters';
  b.replaceChildren(el('i', { 'data-lucide': 'telescope' }), el('span', {}, 'Whole catalog')); icons();
  const has = S.nodes.size > 0; chrome(has); $('empty').hidden = has;
  cy.resize(); if (has) cy.fit(cy.nodes(), 40);
}

function exitAll() {
  leaveAll();
  history.pushState({}, '', S.focus ? `?a=${encodeURIComponent(S.focus)}` : S.herd ? `?herd=${encodeURIComponent(S.herd)}` : location.pathname);
}
$('dumpBtn').addEventListener('click', () => (S.view === 'all' ? exitAll() : enterAll()));
$('dumpHud').addEventListener('change', (e) => {
  if (e.target.name === 'dumpColor') { dump.setMode(e.target.value); $('dumpKey').hidden = e.target.value !== 'sex'; }
  if (e.target.name === 'dumpArr') dump.setArrange(e.target.value);
  if (e.target.id === 'dumpLines') dump.setEdges(e.target.checked);
});

function closeDumpCard() { S.dumpSel = null; $('card').hidden = true; dump?.clear(); }
function renderDumpCard(uid) {
  S.dumpSel = uid; const info = dump.info(uid); const card = $('card'); card.hidden = false;
  const head = el('div', { className: 'card-head' }, el('h2', { id: 'cardName' }, uid),
    el('button', { className: 'icon-btn', type: 'button', 'aria-label': 'Close details', onclick: closeDumpCard }, el('i', { 'data-lucide': 'x' })));
  const facts = el('div', { className: 'facts' }, el('b', {}, info?.sex === 'M' ? 'Bull' : info?.sex === 'F' ? 'Cow or heifer' : 'Sex unknown'),
    info?.year ? el('span', {}, `Born ${info.year}`) : '', info ? el('span', {}, breedName(info.breed)) : '');
  const acts = el('div', { className: 'acts' }, el('button', { className: 'btn primary', type: 'button', style: 'grid-column:1/-1', onclick: () => openAnimal(uid) }, el('i', { 'data-lucide': 'git-fork' }), 'Open its pedigree graph'));
  const more = el('div', { id: 'more' }, el('div', { className: 'sk', style: 'width:60%' }), el('div', { className: 'sk', style: 'width:85%' }));
  card.replaceChildren(head, el('div', { className: 'card-body' }, facts, acts, more)); icons();
  api('animal', { uid }).then((d) => {
    if (S.view !== 'all' || S.dumpSel !== uid) return;
    $('cardName').textContent = d.name;
    const chips = el('div', { className: 'chips' }, d.regs.map(reg), d.carrier.map((c) => el('span', { className: 'chip warn' }, `Carrier: ${c}`)), d.owners.map((o) => el('span', { className: 'chip' }, o)));
    $('more').replaceChildren(chips, ...moreBlocks(d)); icons();
  }).catch(() => { const m = $('more'); if (m) m.replaceChildren(el('p', { className: 'r-note' }, 'The full record did not load.')); });
}

/** A search hit: fly to it on the whole-catalog map when it has streamed in, otherwise open its pedigree. */
function go(uid) {
  if (S.view !== 'all') { openAnimal(uid); return; }
  hideResults();
  if (dump.flyTo(uid)) { renderDumpCard(uid); return; }
  note('That animal has not loaded onto the map yet. Opening its pedigree graph.', 4500);
  openAnimal(uid);
}

/* ---------------- boot ---------------- */
async function loadBreeds() {
  try {
    const { breeds } = await api('breeds');
    const sel = $('fBreed');
    [...breeds].sort((x, y) => breedName(x.code).localeCompare(breedName(y.code))).forEach((b) => sel.append(el('option', { value: b.code }, breedName(b.code))));
  } catch { /* the filter simply stays at "Any breed" */ }
}
function fromUrl() {
  const p = new URLSearchParams(location.search);
  if (p.get('view') === 'all') { enterAll({ push: false }); return; }
  leaveAll();
  if (p.get('a')) openAnimal(p.get('a'), { push: false });
  else if (p.get('herd')) { $('herdIn').value = p.get('herd'); openHerd(p.get('herd'), { push: false }); }
  else { reset(); chrome(false); $('empty').hidden = false; }
}
addEventListener('popstate', fromUrl);
icons(); loadBreeds(); fromUrl();
if (framed) document.documentElement.classList.add('framed');
// Test hook: the browser checks drive the graph without synthesizing canvas clicks.
window.__graph = { cy, S, openAnimal, openHerd, enterAll, leaveAll, get dump() { return dump; } };
