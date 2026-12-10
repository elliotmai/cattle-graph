/* The "whole catalog" view: every animal as one dot, drawn on the GPU.
 *
 * The filtered graph (app.js) is Cytoscape, which makes a DOM-free canvas but still
 * a JS object per node and is built for hundreds. This view is built for 1.4M:
 * rows stream in as compact keyset pages (/api/graph/dump), go into typed arrays,
 * and are drawn by one small WebGL program (points + parent lines). Nothing here
 * creates a DOM node or an object per animal.
 *
 * Layout is fixed and deterministic, so the picture only fills in as pages arrive:
 *   x = birth year (a strip on the left holds animals with no date)
 *   y = one band per breed (the registry prefix of the uid), bulls above cows
 * Jitter inside a cell comes from a hash of the uid, so a dot never moves.
 */

const YEAR0 = 1880; const YEAR1 = 2030; const XPY = 3; // world units per year
const UNK_X0 = -50; const UNK_X1 = -10; // the "no date" strip
const BAND = 10;
const PAGE = 40000;
const NPAL = 24;

// Mid-lightness hues that read on both the light and the dark paper. No gold or brass.
const PALETTE = ['#1f9bb0', '#c8483a', '#4f9a56', '#3f78c4', '#8a5cc2', '#d0629a', '#9a6a45', '#6f8794',
  '#d9622b', '#7fa83a', '#2fb5a0', '#5b62c9', '#b0449c', '#b5533c', '#6b8f4e', '#4aa3d9',
  '#7d4e8a', '#e8806f', '#3b9c84', '#5d7fa8', '#8e3b4a', '#5e8c3a', '#9b86d0', '#2a7f86'];

const hex = (s) => {
  const m = /^#?([0-9a-f]{6})$/i.exec(String(s).trim());
  if (!m) return [0.5, 0.5, 0.5];
  const n = parseInt(m[1], 16);
  return [(n >> 16) / 255, ((n >> 8) & 255) / 255, (n & 255) / 255];
};

function fnv(str) {
  let h = 2166136261;
  for (let i = 0; i < str.length; i += 1) { h ^= str.charCodeAt(i); h = Math.imul(h, 16777619); }
  return h >>> 0;
}

const VS_POINT = `
attribute vec2 a_pos; attribute vec2 a_attr;
uniform vec2 u_center; uniform vec2 u_zoom; uniform vec2 u_res; uniform float u_size; uniform float u_mode;
uniform vec3 u_pal[${NPAL}]; uniform vec3 u_sexc[3];
varying vec3 v_col;
void main(){
  vec2 p = (a_pos - u_center) * u_zoom;
  gl_Position = vec4(p.x * 2.0 / u_res.x, p.y * 2.0 / u_res.y, 0.0, 1.0);
  gl_PointSize = u_size;
  int bi = int(mod(a_attr.x, ${NPAL}.0));
  int si = int(a_attr.y);
  v_col = u_mode < 0.5 ? u_pal[bi] : u_sexc[si];
}`;
const FS_POINT = `
precision mediump float; varying vec3 v_col; uniform float u_alpha;
void main(){ vec2 d = gl_PointCoord - 0.5; if (dot(d, d) > 0.25) discard; gl_FragColor = vec4(v_col * u_alpha, u_alpha); }`;
const VS_EDGE = `
attribute vec2 a_pos; attribute float a_k;
uniform vec2 u_center; uniform vec2 u_zoom; uniform vec2 u_res; uniform float u_mode;
uniform vec3 u_edge; uniform vec3 u_sexc[3];
varying vec3 v_col;
void main(){
  vec2 p = (a_pos - u_center) * u_zoom;
  gl_Position = vec4(p.x * 2.0 / u_res.x, p.y * 2.0 / u_res.y, 0.0, 1.0);
  v_col = u_mode < 0.5 ? u_edge : (a_k < 0.5 ? u_sexc[1] : u_sexc[2]);
}`;
const FS_EDGE = `
precision mediump float; varying vec3 v_col; uniform float u_alpha;
void main(){ gl_FragColor = vec4(v_col * u_alpha, u_alpha); }`;

function program(gl, vs, fs) {
  const mk = (type, src) => {
    const s = gl.createShader(type); gl.shaderSource(s, src); gl.compileShader(s);
    if (!gl.getShaderParameter(s, gl.COMPILE_STATUS)) throw new Error(gl.getShaderInfoLog(s));
    return s;
  };
  const p = gl.createProgram();
  gl.attachShader(p, mk(gl.VERTEX_SHADER, vs)); gl.attachShader(p, mk(gl.FRAGMENT_SHADER, fs));
  gl.linkProgram(p);
  if (!gl.getProgramParameter(p, gl.LINK_STATUS)) throw new Error(gl.getProgramInfoLog(p));
  return p;
}

/**
 * @param {{ glCanvas: HTMLCanvasElement, overlay: HTMLCanvasElement,
 *   api: (path: string, params?: object, signal?: AbortSignal) => Promise<any>,
 *   breedName: (code: string) => string,
 *   onPick: (uid: string | null) => void, onState: (s: object) => void,
 *   isTouch: boolean }} opts
 * @returns the controller, or null when this browser cannot do WebGL.
 */
export function createDump({ glCanvas, overlay, api, breedName, onPick, onState, isTouch }) {
  const gl = glCanvas.getContext('webgl', { alpha: true, premultipliedAlpha: true, antialias: false, powerPreference: 'high-performance' });
  if (!gl) return null;
  let pPoint; let pEdge;
  try { pPoint = program(gl, VS_POINT, FS_POINT); pEdge = program(gl, VS_EDGE, FS_EDGE); } catch { return null; }
  const octx = overlay.getContext('2d');

  /* ---- store: typed arrays, grown by doubling ---- */
  let cap = 0; let n = 0;
  let X = new Float32Array(0); let Y = new Float32Array(0);
  let BR = new Uint8Array(0); let SX = new Uint8Array(0); let YR = new Uint16Array(0);
  const uids = [];
  const index = new Map(); // uid -> row
  const pending = new Map(); // parent uid not loaded yet -> [child row * 2 + (0 sire | 1 dam)]
  const breeds = []; const breedIdx = new Map(); // registry code -> band
  let edgeCount = 0;
  const chunks = []; // { pts: {pos, attr, count}, edges: {buf, count} }

  const grow = (need) => {
    if (need <= cap) return;
    const c = Math.max(need, cap * 2, 65536);
    const g = (A, T) => { const B = new T(c); B.set(A); return B; };
    X = g(X, Float32Array); Y = g(Y, Float32Array); BR = g(BR, Uint8Array); SX = g(SX, Uint8Array); YR = g(YR, Uint16Array);
    cap = c;
  };
  const bandOf = (code) => {
    let b = breedIdx.get(code);
    if (b === undefined) { b = breeds.length; breeds.push(code); breedIdx.set(code, b); }
    return b;
  };

  const buf = (data) => { const b = gl.createBuffer(); gl.bindBuffer(gl.ARRAY_BUFFER, b); gl.bufferData(gl.ARRAY_BUFFER, data, gl.STATIC_DRAW); return b; };

  function ingest(rows) {
    const base = n; grow(n + rows.length);
    const pos = new Float32Array(rows.length * 2); const attr = new Uint8Array(rows.length * 2);
    const ev = []; // [child, parent, kind] pairs now resolvable
    rows.forEach((r, i) => {
      const [uid, sex, yr, sire, dam] = r;
      const row = base + i;
      const colon = uid.indexOf(':');
      const b = bandOf(colon > 0 ? uid.slice(0, colon) : uid);
      const h = fnv(uid); const h1 = (h & 0xffff) / 65536; const h2 = (h >>> 16) / 65536;
      const s = sex === 'M' ? 1 : sex === 'F' ? 2 : 0;
      const x = yr ? (Math.min(YEAR1, Math.max(YEAR0, yr)) - YEAR0) * XPY + h1 * (XPY - 0.4) : UNK_X0 + h1 * (UNK_X1 - UNK_X0);
      const y = b * BAND + BAND * (s === 1 ? 0.54 + 0.44 * h2 : s === 2 ? 0.02 + 0.44 * h2 : 0.02 + 0.96 * h2);
      X[row] = x; Y[row] = y; BR[row] = b; SX[row] = s; YR[row] = yr;
      pos[i * 2] = x; pos[i * 2 + 1] = y; attr[i * 2] = b; attr[i * 2 + 1] = s;
      uids[row] = uid; index.set(uid, row);
      if (sire) ev.push(row, sire, 0);
      if (dam) ev.push(row, dam, 1);
    });
    n = base + rows.length;
    // Parents that arrived with this page free up children that were waiting for them.
    const pairs = [];
    for (let i = 0; i < ev.length; i += 3) {
      const p = index.get(ev[i + 1]);
      if (p !== undefined) pairs.push(ev[i], p, ev[i + 2]);
      else {
        const w = pending.get(ev[i + 1]);
        if (w) w.push(ev[i] * 2 + ev[i + 2]); else pending.set(ev[i + 1], [ev[i] * 2 + ev[i + 2]]);
      }
    }
    for (let i = base; i < n; i += 1) {
      const w = pending.get(uids[i]);
      if (w) { w.forEach((c) => pairs.push(c >> 1, i, c & 1)); pending.delete(uids[i]); }
    }
    const e = new Float32Array((pairs.length / 3) * 6); let o = 0;
    for (let i = 0; i < pairs.length; i += 3) {
      const c = pairs[i]; const p = pairs[i + 1]; const k = pairs[i + 2];
      if ((YR[c] === 0) !== (YR[p] === 0)) continue; // a line from the undated strip to a dated animal would only cross the whole map
      e[o] = X[p]; e[o + 1] = Y[p]; e[o + 2] = k; e[o + 3] = X[c]; e[o + 4] = Y[c]; e[o + 5] = k; o += 6;
    }
    edgeCount += o / 6;
    if (autoFit && W > 1) fit();
    chunks.push({ pos: buf(pos), attr: buf(attr), count: rows.length, edges: o ? buf(e.subarray(0, o)) : null, ecount: o / 3 });
    dirty = true;
  }

  /* ---- loading ---- */
  const st = { loaded: 0, total: 0, done: false, running: false, error: '', limit: isTouch ? 300000 : Infinity, capped: false };
  let after = ''; let ctl = null; let runId = 0;
  const emit = () => { st.loaded = n; onState({ ...st, edges: edgeCount, breeds: breeds.length }); };

  async function page(signal) {
    for (let attempt = 0; ; attempt += 1) {
      try { return await api('dump', { after, limit: PAGE }, signal); } catch (e) {
        if (e.name === 'AbortError' || attempt >= 2) throw e;
        await new Promise((r) => setTimeout(r, 800 * (attempt + 1)));
      }
    }
  }
  async function run() {
    if (st.running || st.done) return;
    const id = ++runId; ctl = new AbortController(); st.running = true; st.error = ''; st.capped = false; emit();
    let next = page(ctl.signal);
    try {
      while (id === runId) {
        const out = await next;
        if (id !== runId) return;
        if (out.total && !st.total) st.total = out.total;
        ingest(out.rows); after = out.next ?? after;
        if (!out.next) { st.done = true; st.total = n; break; }
        if (n >= st.limit) { st.capped = true; break; }
        next = page(ctl.signal); // fetch the next page while this one is drawn
        emit();
        await new Promise((r) => requestAnimationFrame(r));
      }
    } catch (e) {
      if (e.name !== 'AbortError') st.error = e.message || 'The catalog did not answer.';
    }
    if (id === runId) st.running = false;
    emit();
  }

  /* ---- camera ---- */
  const view = { cx: 0, cy: 0, z: 1, r: 1 }; // z = pixels per world unit across; r stretches the vertical so the map fills tall and wide screens
  let autoFit = true; // refit as bands arrive, until the person moves the map
  let W = 1; let H = 1; let dpr = 1; let dirty = true; let interacting = false; let sel = -1;
  let anim = null;
  const bounds = () => {
    const rows = Math.max(1, breeds.length);
    return { x0: UNK_X0 - 6, x1: (YEAR1 - YEAR0) * XPY + 6, y0: -2, y1: rows * BAND + 2 };
  };
  const minZoom = () => { const b = bounds(); return Math.min(W / (b.x1 - b.x0), H / ((b.y1 - b.y0) * view.r)) * 0.7; };
  const clampView = () => {
    const b = bounds();
    view.z = Math.min(600, Math.max(minZoom(), view.z));
    view.cx = Math.min(b.x1, Math.max(b.x0, view.cx)); view.cy = Math.min(b.y1, Math.max(b.y0, view.cy));
  };
  function fit() {
    const b = bounds();
    // Bands only fill in as pages arrive, so fit the rows that exist plus the full year range.
    const low = W < 760 ? 290 : 64; // on a phone the load panel floats over the map's bottom edge
    const zx = (W - 24) / (b.x1 - b.x0); const zy = (H - low) / (b.y1 - b.y0);
    view.r = Math.min(10, Math.max(1, zy / zx)); // never squash the years to fit a wide screen
    glide({ cx: (b.x0 + b.x1) / 2, cy: (b.y0 + b.y1) / 2 - (low / 2) / (zx * view.r), z: Math.min(zx, zy / view.r) }, 0);
  }
  const reduced = matchMedia('(prefers-reduced-motion: reduce)');
  function glide(to, ms = 420) {
    if (reduced.matches || ms <= 0) { Object.assign(view, to); clampView(); dirty = true; return; }
    const from = { ...view }; const t0 = performance.now();
    anim = (now) => {
      const t = Math.min(1, (now - t0) / ms); const k = 1 - (1 - t) ** 3;
      view.cx = from.cx + (to.cx - from.cx) * k; view.cy = from.cy + (to.cy - from.cy) * k;
      view.z = Math.exp(Math.log(from.z) + (Math.log(to.z) - Math.log(from.z)) * k);
      clampView(); dirty = true;
      if (t >= 1) anim = null;
    };
    dirty = true;
  }
  const zoomAt = (px, py, k) => {
    const wx = view.cx + (px - W / 2) / view.z; const wy = view.cy - (py - H / 2) / (view.z * view.r);
    view.z *= k; clampView();
    view.cx = wx - (px - W / 2) / view.z; view.cy = wy + (py - H / 2) / (view.z * view.r); clampView(); dirty = true;
  };

  /* ---- theme colors ---- */
  let theme = {};
  function readTheme() {
    const cs = getComputedStyle(document.documentElement); const v = (k) => cs.getPropertyValue(k).trim();
    theme = { ink: v('--ink'), paper: v('--paper'), dim: v('--dim'), rule: v('--rule'), teal: v('--teal'), unk: hex(v('--unk')), bull: hex(v('--bull')), cow: hex(v('--cow')), inkRgb: hex(v('--ink')) };
    dirty = true;
  }
  matchMedia('(prefers-color-scheme: dark)').addEventListener('change', readTheme);
  readTheme();

  const opts = { mode: 0, edges: true };
  const palFlat = new Float32Array(NPAL * 3); PALETTE.forEach((c, i) => palFlat.set(hex(c), i * 3));

  /* ---- draw ---- */
  const loc = (p, name) => gl.getUniformLocation(p, name);
  const U = {
    p: { center: loc(pPoint, 'u_center'), zoom: loc(pPoint, 'u_zoom'), res: loc(pPoint, 'u_res'), size: loc(pPoint, 'u_size'), mode: loc(pPoint, 'u_mode'), pal: loc(pPoint, 'u_pal[0]'), sexc: loc(pPoint, 'u_sexc[0]'), alpha: loc(pPoint, 'u_alpha') },
    e: { center: loc(pEdge, 'u_center'), zoom: loc(pEdge, 'u_zoom'), res: loc(pEdge, 'u_res'), mode: loc(pEdge, 'u_mode'), edge: loc(pEdge, 'u_edge'), sexc: loc(pEdge, 'u_sexc[0]'), alpha: loc(pEdge, 'u_alpha') },
  };
  const A = {
    p: { pos: gl.getAttribLocation(pPoint, 'a_pos'), attr: gl.getAttribLocation(pPoint, 'a_attr') },
    e: { pos: gl.getAttribLocation(pEdge, 'a_pos'), k: gl.getAttribLocation(pEdge, 'a_k') },
  };

  // 1.4M lines are a haze at full view, so they fade in as the map is zoomed.
  const edgeAlpha = () => Math.min(0.16, Math.max(0, (view.z - 2.4) * 0.0045));

  function drawGl() {
    gl.viewport(0, 0, glCanvas.width, glCanvas.height);
    gl.clearColor(0, 0, 0, 0); gl.clear(gl.COLOR_BUFFER_BIT);
    gl.enable(gl.BLEND); gl.blendFunc(gl.ONE, gl.ONE_MINUS_SRC_ALPHA);
    const sexc = new Float32Array([...theme.unk, ...theme.bull, ...theme.cow]);
    const showEdges = opts.edges && !(isTouch && interacting) && edgeCount > 0 && edgeAlpha() > 0.004;
    if (showEdges) {
      gl.useProgram(pEdge);
      gl.uniform2f(U.e.center, view.cx, view.cy); gl.uniform2f(U.e.zoom, view.z, view.z * view.r); gl.uniform2f(U.e.res, W, H);
      gl.uniform1f(U.e.mode, opts.mode); gl.uniform3fv(U.e.sexc, sexc); gl.uniform3f(U.e.edge, ...theme.inkRgb);
      gl.uniform1f(U.e.alpha, edgeAlpha());
      gl.enableVertexAttribArray(A.e.pos); gl.enableVertexAttribArray(A.e.k);
      for (const c of chunks) {
        if (!c.edges) continue;
        gl.bindBuffer(gl.ARRAY_BUFFER, c.edges);
        gl.vertexAttribPointer(A.e.pos, 2, gl.FLOAT, false, 12, 0); gl.vertexAttribPointer(A.e.k, 1, gl.FLOAT, false, 12, 8);
        gl.drawArrays(gl.LINES, 0, c.ecount);
      }
      gl.disableVertexAttribArray(A.e.pos); gl.disableVertexAttribArray(A.e.k);
    }
    gl.useProgram(pPoint);
    gl.uniform2f(U.p.center, view.cx, view.cy); gl.uniform2f(U.p.zoom, view.z, view.z * view.r); gl.uniform2f(U.p.res, W, H);
    gl.uniform1f(U.p.size, Math.min(9, Math.max(1.6, 1.1 + view.z * 0.4)) * dpr);
    gl.uniform1f(U.p.mode, opts.mode); gl.uniform3fv(U.p.pal, palFlat); gl.uniform3fv(U.p.sexc, sexc);
    gl.uniform1f(U.p.alpha, Math.min(0.9, 0.45 + view.z * 0.015));
    gl.enableVertexAttribArray(A.p.pos); gl.enableVertexAttribArray(A.p.attr);
    for (const c of chunks) {
      gl.bindBuffer(gl.ARRAY_BUFFER, c.pos); gl.vertexAttribPointer(A.p.pos, 2, gl.FLOAT, false, 8, 0);
      gl.bindBuffer(gl.ARRAY_BUFFER, c.attr); gl.vertexAttribPointer(A.p.attr, 2, gl.UNSIGNED_BYTE, false, 2, 0);
      gl.drawArrays(gl.POINTS, 0, c.count);
    }
    gl.disableVertexAttribArray(A.p.pos); gl.disableVertexAttribArray(A.p.attr);
  }

  const sx = (wx) => (wx - view.cx) * view.z + W / 2;
  const sy = (wy) => H / 2 - (wy - view.cy) * view.z * view.r;

  function drawLabels() {
    octx.setTransform(dpr, 0, 0, dpr, 0, 0); octx.clearRect(0, 0, W, H);
    octx.font = '600 12px ui-sans-serif, system-ui, sans-serif'; octx.textBaseline = 'middle';
    // Year grid
    const steps = [1, 2, 5, 10, 20, 50]; const step = steps.find((s) => s * XPY * view.z >= 64) ?? 50;
    octx.strokeStyle = theme.rule; octx.globalAlpha = 0.55; octx.lineWidth = 1; octx.beginPath();
    const years = [];
    for (let y = Math.ceil(YEAR0 / step) * step; y <= 2026; y += step) { const x = Math.round(sx((y - YEAR0) * XPY)); if (x > -2 && x < W + 2) { octx.moveTo(x + 0.5, 0); octx.lineTo(x + 0.5, H); years.push([y, x]); } }
    octx.stroke(); octx.globalAlpha = 1;
    octx.fillStyle = theme.dim; octx.textAlign = 'center';
    years.forEach(([y, x]) => octx.fillText(String(y), x, H - 12));
    const ux = sx((UNK_X0 + UNK_X1) / 2);
    if (ux > -60 && ux < W + 60) octx.fillText('No birth date', ux, H - 12);
    // Breed bands: a rule between bands and the name pinned to the left edge
    const bh = BAND * view.z * view.r;
    octx.textAlign = 'left'; const lx = W > 760 ? 70 : 13; // desktop: clear of the zoom buttons
    breeds.forEach((code, b) => {
      const top = sy((b + 1) * BAND); const mid = top + bh / 2;
      if (top > H || top + bh < 0) return;
      octx.strokeStyle = theme.rule; octx.globalAlpha = 0.9; octx.beginPath(); octx.moveTo(0, Math.round(top) + 0.5); octx.lineTo(W, Math.round(top) + 0.5); octx.stroke(); octx.globalAlpha = 1;
      if (bh < 15) return;
      const label = breedName(code);
      const w = octx.measureText(label).width + 14;
      octx.fillStyle = theme.paper; octx.globalAlpha = 0.86; octx.fillRect(lx - 7, Math.max(2, Math.min(H - 30, mid)) - 10, w, 20); octx.globalAlpha = 1;
      octx.fillStyle = opts.mode === 0 ? hexOf(PALETTE[b % NPAL]) : theme.ink;
      octx.fillText(label, lx, Math.max(2, Math.min(H - 30, mid)));
    });
    // Selection ring
    if (sel >= 0) {
      const px = sx(X[sel]); const py = sy(Y[sel]);
      octx.lineWidth = 3; octx.strokeStyle = theme.paper; octx.beginPath(); octx.arc(px, py, 9, 0, 6.2832); octx.stroke();
      octx.lineWidth = 2; octx.strokeStyle = theme.teal; octx.beginPath(); octx.arc(px, py, 9, 0, 6.2832); octx.stroke();
    }
  }
  const hexOf = (c) => c;

  let raf = 0;
  function frame(now) {
    raf = requestAnimationFrame(frame);
    if (anim) anim(now);
    if (!dirty) return;
    dirty = false; drawGl(); drawLabels();
  }

  /* ---- sizing ---- */
  function resize() {
    const r = overlay.getBoundingClientRect();
    if (!r.width || !r.height) return;
    W = r.width; H = r.height; dpr = Math.min(2, window.devicePixelRatio || 1);
    for (const c of [glCanvas, overlay]) { c.width = Math.round(W * dpr); c.height = Math.round(H * dpr); }
    clampView(); dirty = true;
  }
  new ResizeObserver(resize).observe(overlay);

  /* ---- picking: a linear scan of the typed arrays is a few ms at 1.4M ---- */
  function pickAt(px, py) {
    const wx = view.cx + (px - W / 2) / view.z; const wy = view.cy - (py - H / 2) / (view.z * view.r);
    const rp = isTouch ? 16 : 9; const r = rp / view.z; let best = -1; let bd = rp * rp;
    for (let i = 0; i < n; i += 1) {
      const dx = X[i] - wx; if (dx > r || dx < -r) continue;
      const d = (dx * view.z) ** 2 + ((Y[i] - wy) * view.z * view.r) ** 2;
      if (d < bd) { bd = d; best = i; }
    }
    return best;
  }
  function select(i) { sel = i; dirty = true; onPick(i >= 0 ? uids[i] : null); }

  /* ---- input ---- */
  const ptrs = new Map(); let down = null; let pinch = null;
  const local = (e) => { const r = overlay.getBoundingClientRect(); return [e.clientX - r.left, e.clientY - r.top]; };
  overlay.addEventListener('pointerdown', (e) => {
    overlay.setPointerCapture(e.pointerId); ptrs.set(e.pointerId, local(e)); anim = null; interacting = true; autoFit = false;
    down = ptrs.size === 1 ? { t: performance.now(), x: e.clientX, y: e.clientY, moved: false } : null;
    if (ptrs.size === 2) { const [a, b] = [...ptrs.values()]; pinch = { d: Math.hypot(a[0] - b[0], a[1] - b[1]) }; }
  });
  overlay.addEventListener('pointermove', (e) => {
    if (!ptrs.has(e.pointerId)) return;
    const [px, py] = local(e); const [ox, oy] = ptrs.get(e.pointerId); ptrs.set(e.pointerId, [px, py]);
    if (ptrs.size === 1) {
      if (down && Math.hypot(e.clientX - down.x, e.clientY - down.y) > 5) down.moved = true;
      view.cx -= (px - ox) / view.z; view.cy += (py - oy) / (view.z * view.r); clampView(); dirty = true;
    } else if (ptrs.size === 2 && pinch) {
      const [a, b] = [...ptrs.values()]; const d = Math.hypot(a[0] - b[0], a[1] - b[1]);
      zoomAt((a[0] + b[0]) / 2, (a[1] + b[1]) / 2, d / pinch.d); pinch.d = d;
    }
  });
  const end = (e) => {
    if (!ptrs.has(e.pointerId)) return;
    const [px, py] = ptrs.get(e.pointerId); ptrs.delete(e.pointerId);
    if (ptrs.size < 2) pinch = null;
    if (!ptrs.size) {
      interacting = false; dirty = true;
      if (e.type === 'pointerup' && down && !down.moved && performance.now() - down.t < 600) select(pickAt(px, py));
      down = null;
    }
  };
  overlay.addEventListener('pointerup', end); overlay.addEventListener('pointercancel', end);
  overlay.addEventListener('wheel', (e) => {
    e.preventDefault(); autoFit = false; const [px, py] = local(e);
    zoomAt(px, py, Math.exp(-e.deltaY * (e.ctrlKey ? 0.01 : 0.0016) * (e.deltaMode === 1 ? 16 : 1)));
    interacting = true; clearTimeout(end.t); end.t = setTimeout(() => { interacting = false; dirty = true; }, 160);
  }, { passive: false });
  overlay.addEventListener('dblclick', (e) => { const [px, py] = local(e); zoomAt(px, py, 2); });
  overlay.addEventListener('keydown', (e) => {
    const pan = 60 / view.z; const k = { ArrowLeft: [-pan, 0], ArrowRight: [pan, 0], ArrowUp: [0, pan], ArrowDown: [0, -pan] }[e.key];
    if (k) { e.preventDefault(); autoFit = false; view.cx += k[0]; view.cy += k[1] / view.r; clampView(); dirty = true; return; }
    if (e.key === '+' || e.key === '=') { zoomAt(W / 2, H / 2, 1.5); e.preventDefault(); }
    else if (e.key === '-') { zoomAt(W / 2, H / 2, 1 / 1.5); e.preventDefault(); }
    else if (e.key === '0') { autoFit = true; fit(); e.preventDefault(); }
    else if (e.key === 'Escape') select(-1);
  });
  document.addEventListener('visibilitychange', () => { dirty = true; });

  let fitted = false;
  return {
    /** Start (or continue) streaming pages. */
    start() { raf ||= requestAnimationFrame(frame); resize(); if (!fitted) { fit(); fitted = true; } run(); },
    pause() { runId += 1; ctl?.abort(); st.running = false; emit(); },
    /** Lift the phone cap and keep loading. */
    loadAll() { st.limit = Infinity; st.capped = false; run(); },
    hide() { runId += 1; ctl?.abort(); st.running = false; cancelAnimationFrame(raf); raf = 0; },
    show() { raf ||= requestAnimationFrame(frame); resize(); dirty = true; },
    setMode(m) { opts.mode = m === 'sex' ? 1 : 0; dirty = true; },
    setEdges(on) { opts.edges = on; dirty = true; },
    zoom(k) { autoFit = false; zoomAt(W / 2, H / 2, k); },
    fit() { autoFit = true; fit(); },
    /** Fly to a loaded animal and mark it. false when it has not streamed in yet. */
    flyTo(uid) {
      const i = index.get(uid); if (i === undefined) return false;
      autoFit = false; sel = i; glide({ cx: X[i], cy: Y[i], z: Math.max(view.z, 18) }); return true;
    },
    clear() { sel = -1; dirty = true; },
    focusCanvas() { overlay.focus({ preventScroll: true }); },
    info(uid) {
      const i = index.get(uid); if (i === undefined) return null;
      return { uid, breed: breeds[BR[i]], sex: SX[i] === 1 ? 'M' : SX[i] === 2 ? 'F' : null, year: YR[i] || null };
    },
    get state() { return { ...st, loaded: n, edges: edgeCount }; },
  };
}
