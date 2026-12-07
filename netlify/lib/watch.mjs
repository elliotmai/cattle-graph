/**
 * Watching the crawl from the board, so nobody has to.
 *
 * Every publish from the crawl box comes through /api/publish, about twice a
 * minute, for as long as the box is up. That makes it the one place that sees
 * every crawler without a Claude session, a laptop or a person being around:
 * the crawlers are systemd services and the board is a Netlify function, so
 * this keeps working when nobody is watching and when Claude is out of credits.
 *
 * From those publishes this module works out, per breed, what changed since it
 * last looked, and says what to tell whom:
 *   - Hive Brain gets one node per breed (`crawl:<CODE>`), kept up to date in
 *     place, plus an event when something actually happens (a crawl starts,
 *     finishes, gets blocked or goes quiet) and one progress line a day. The
 *     Hive TV draws its crawler panel from those nodes.
 *   - The person's phone (Hive notify, so ntfy) hears about two things only:
 *     a breed got blocked, and a breed finished (the box is ready for a new
 *     one). Everything else is Brain-only, so the phone stays worth reading.
 *
 * Pure: takes the last state and the boards, returns the next state and the
 * messages. publish.mjs does the sending, so this can be tested without a
 * network.
 */

export const BOARD_URL = 'https://cattle.flyingdoublemranch.com';

/** Codes the crawlers use, as people say them. Anything else shows as the code. */
export const BREED_NAMES = {
  CHIA: 'Chianina', MAINE: 'Maine-Anjou', SHORT: 'Shorthorn', SIMM: 'Simmental',
  LIMI: 'Limousin', BRAUN: 'Braunvieh', GELB: 'Gelbvieh', ANGUS: 'Angus',
  RED: 'Red Angus', HERF: 'Hereford', BRAH: 'Brahman', SGBI: 'Santa Gertrudis',
  BBU: 'Beefmaster', BELT: 'Belted Galloway', SALERS: 'Salers', ANGUSHB: 'Angus',
};
export const breedName = (code) => BREED_NAMES[code] ?? code;

/** A running crawler writes its heartbeat on every animal; this long without one means it is gone. */
export const STALE_SEC = 10 * 60;
/** How often a breed's Brain node is refreshed when nothing has changed. */
export const NODE_EVERY_SEC = 5 * 60;
/** How often a running breed gets a progress line in the Brain feed. */
export const DAILY_SEC = 24 * 3600;

/**
 * What a board says the crawl is doing, in one word.
 *
 * The crawler writes `running` while it works, `blocked` when the registry
 * refused it enough times in a row to stop, and `idle` when it stops for any
 * other reason -- which is "finished" only when nothing is left to read.
 */
export function crawlState(board, nowMs) {
  const s = String(board?.state ?? '');
  if (s === 'blocked') return 'blocked';
  if (s === 'running') {
    const at = Date.parse(board?.updated_at ?? '');
    if (!Number.isFinite(at) || (nowMs - at) / 1000 > STALE_SEC) return 'stale';
    return 'running';
  }
  return (Number(board?.pending) || 0) === 0 && (Number(board?.done) || 0) > 0 ? 'finished' : 'stopped';
}

const NODE_STATUS = { running: 'working', finished: 'done', blocked: 'waiting', stopped: 'idle', stale: 'idle' };

const n = (v) => Number(v) || 0;
const fmt = (v) => Math.round(n(v)).toLocaleString('en-US');

/** The attrs every report carries, which the TV reads. Counts only, never an animal. */
export function attrsFor(board, state) {
  const done = n(board.done), pending = n(board.pending);
  return {
    source: 'cattle-graph',
    breed: breedName(board.association),
    code: board.association,
    state,
    done,
    pending,
    total: done + pending,
    pct: n(board.pct),
    per_min: n(board.rate_per_min),
    failed: n(board.failed),
    blocked_reason: state === 'blocked' ? 'The registry refused the crawler repeatedly, so it stopped. Its queue is kept.' : null,
    updated_at: board.updated_at ?? null,
    url: BOARD_URL,
  };
}

function etaText(board) {
  const rate = n(board.rate_per_min), pending = n(board.pending);
  if (!rate || !pending) return '';
  const days = pending / rate / 60 / 24;
  return days < 1 ? ', under a day to go' : `, about ${Math.round(days)} days to go`;
}

/**
 * The next watch state and what to send.
 *
 * @param {{breeds?: Record<string, {state: string, nodeAt?: number, dailyAt?: number}>}|null} prev
 * @param {object[]} boards  merged boards, one per breed
 * @param {number} nowMs
 * @returns {{state: object, brain: object[], notify: object[]}}
 */
export function watch(prev, boards, nowMs) {
  const before = prev?.breeds ?? {};
  const after = {};
  const brain = [];
  const notify = [];
  const now = Math.round(nowMs / 1000);

  const states = new Map();
  for (const b of boards ?? []) {
    if (b?.association) states.set(b.association, crawlState(b, nowMs));
  }
  const othersRunning = (code) =>
    [...states].filter(([c, s]) => c !== code && s === 'running').map(([c]) => breedName(c));

  for (const b of boards ?? []) {
    const code = b?.association;
    if (!code) continue;
    const state = states.get(code);
    const was = before[code];
    const name = breedName(code);
    const node = {
      key: `crawl:${code}`,
      kind: 'session',
      title: `Crawl ${name}`,
      status: NODE_STATUS[state],
      attrs: attrsFor(b, state),
    };

    let event = null;
    // A breed that has finished once and is crawling again is the daily
    // refresh looking for new calves, not a new crawl: it gets its own words
    // in Brain and never pages the phone.
    const finishedDone = state === 'finished' ? n(b.done) : (was?.finishedDone ?? null);
    const refreshing = finishedDone !== null && state === 'running';
    node.attrs.refresh = refreshing;
    const changed = !was || was.state !== state;
    // The daily refresh probes a blocked crawler once. A probe the site
    // refuses again writes a fresh blocked status: same state, new time.
    const blockedAt = state === 'blocked' ? (b.updated_at ?? null) : null;
    const reblocked = !changed && state === 'blocked' && was?.blockedAt != null
      && blockedAt != null && blockedAt !== was.blockedAt;
    if (reblocked) {
      event = { type: 'crawl_retry_failed', summary: `The daily retry of the ${name} crawl was refused again, so it was left stopped with ${fmt(b.pending)} still queued.`, next_owner: 'you', next_line: `Decide what to do about the blocked ${name} crawl.` };
      notify.push({
        title: `${name} still blocked`,
        message: `Today's gentle retry was refused, so the crawler stays stopped with ${fmt(b.pending)} queued. Nothing was lost.`,
        tags: ['cow', 'warning'],
        click: BOARD_URL,
      });
    }
    if (changed) {
      if (state === 'running') {
        event = was?.state === 'blocked' || was?.state === 'stale'
          ? { type: 'crawl_resumed', summary: `The ${name} crawl is running again (${fmt(b.done)} read, ${fmt(b.pending)} to go).`, next_owner: 'nothing', next_line: `${name} is crawling again.` }
          : refreshing
            ? { type: 'crawl_refresh', summary: `Checking ${name} for new animals: ${fmt(b.pending)} re-queued.` }
            : { type: 'crawl_start', summary: `The ${name} crawl started: ${fmt(b.done)} read, ${fmt(b.pending)} queued.` };
      } else if (state === 'finished' && was?.finishedDone != null) {
        const added = n(b.done) - was.finishedDone;
        event = { type: 'crawl_refreshed', summary: `${name} re-check done: ${added > 0 ? `${fmt(added)} more read, ` : ''}${fmt(b.done)} in total.` };
      } else if (state === 'finished') {
        const busy = othersRunning(code);
        const line = busy.length ? `${busy.join(', ')} still crawling.` : 'The crawl box is ready for a new breed.';
        event = { type: 'crawl_done', summary: `The ${name} crawl finished with ${fmt(b.done)} animals read. ${line}`, next_owner: 'nothing', next_line: line };
        // Only a real finish tells the phone: a breed we have never seen before
        // that is already finished is old news, not an event.
        if (was) {
          notify.push({
            title: `${name} crawl finished`,
            message: `${fmt(b.done)} animals read. ${busy.length ? `${busy.join(', ')} still crawling.` : 'No breed is crawling, so the box is ready for a new one.'}`,
            tags: ['cow', 'white_check_mark'],
            click: BOARD_URL,
          });
        }
      } else if (state === 'blocked') {
        event = { type: 'crawl_blocked', summary: `The ${name} crawl was blocked: the registry refused it repeatedly, so it stopped with ${fmt(b.pending)} still queued. Nothing was lost.`, next_owner: 'you', next_line: `Decide whether to retry the ${name} crawl, slower.` };
        notify.push({
          title: `${name} crawl blocked`,
          message: `The registry refused the crawler repeatedly, so it stopped with ${fmt(b.pending)} still queued. Nothing was lost.`,
          tags: ['cow', 'warning'],
          click: BOARD_URL,
        });
      } else if (state === 'stale' && was?.state === 'running') {
        event = { type: 'crawl_stale', summary: `The ${name} crawler has gone quiet: no heartbeat for over ${STALE_SEC / 60} minutes.` };
      } else if (state === 'stopped' && was?.state === 'running') {
        event = { type: 'crawl_stopped', summary: `The ${name} crawl stopped with ${fmt(b.pending)} still queued.` };
      }
    }

    let dailyAt = was?.dailyAt ?? now;
    if (!event && state === 'running' && now - dailyAt >= DAILY_SEC) {
      event = { type: 'crawl_progress', summary: `${name}: ${fmt(b.done)} read, ${fmt(b.pending)} to go, ${n(b.rate_per_min).toFixed(1)} a minute${etaText(b)}.` };
      dailyAt = now;
    }

    const nodeDue = !was?.nodeAt || now - was.nodeAt >= NODE_EVERY_SEC;
    if (event || changed || nodeDue) {
      brain.push({ repo: 'elliotmai/cattle-graph', node, ...(event ? { event } : {}) });
      after[code] = { state, nodeAt: now, dailyAt, finishedDone, blockedAt };
    } else {
      after[code] = { ...was, state, finishedDone, blockedAt };
    }
  }

  // A breed that dropped off the board keeps its last state, so it coming
  // back is not mistaken for a first sighting.
  for (const [code, v] of Object.entries(before)) if (!(code in after)) after[code] = v;

  return { state: { breeds: after }, brain, notify };
}
