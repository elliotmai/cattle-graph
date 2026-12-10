// Wright's coefficient from whatever generations are loaded:
//   F = sum over common ancestors A, over each pair of paths (sire ... A) and
//       (dam ... A), of (1/2)^(n1 + n2 + 1)
// where n1 and n2 count the steps from the sire and from the dam up to A.
// The ancestor's own inbreeding is left out, and so are generations that are
// not loaded, so this is a lower bound -- the card says so.

/** Every path from `uid` up to each ancestor: Map(ancestor -> list of step counts). */
function pathsUp(nodes, uid, maxDepth = 8) {
  const out = new Map();
  const walk = (id, d) => {
    if (d > maxDepth) return;
    const n = nodes.get(id); if (!n) return;
    [n.sire, n.dam].forEach((p) => {
      if (!p || !nodes.has(p)) return;
      const list = out.get(p) ?? []; list.push(d + 1); out.set(p, list);
      walk(p, d + 1);
    });
  };
  walk(uid, 0);
  return out;
}

export function inbreeding(nodes, uid) {
  const me = nodes.get(uid);
  const none = { hasBothParents: false, coefficient: 0, common: [] };
  if (!me || !me.sire || !me.dam || !nodes.has(me.sire) || !nodes.has(me.dam)) return none;
  // Distances are measured from the sire (resp. dam), so the sire itself is at 0.
  const side = (p) => {
    const up = nodes.has(p) ? pathsUp(nodes, p) : new Map();
    up.set(p, [...(up.get(p) ?? []), 0]);
    return up;
  };
  const a = side(me.sire); const b = side(me.dam);
  const common = [];
  let f = 0;
  a.forEach((da, anc) => {
    const db = b.get(anc); if (!db) return;
    let part = 0;
    da.forEach((n1) => db.forEach((n2) => { part += 0.5 ** (n1 + n2 + 1); }));
    f += part; common.push({ uid: anc, share: part });
  });
  common.sort((x, y) => y.share - x.share);
  return { hasBothParents: true, coefficient: f, common };
}
