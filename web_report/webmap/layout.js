/* Disposition calculée en JS : « Clusters » (blocs par rubrique) et « Arbre ».
 * Fonction pure sur le modèle : aucune dépendance au DOM ni au dessin. */
import {
  N, NODES, ROOT, PARENT, BRANCH, DEPTH, ORDER, EXITS
} from "./model.js";

export const CARD_W = 260;
export const CARD_H = 256;
export const EXIT_W = 180;
export const EXIT_H = 34;
const GAP_X = 20, GAP_Y = 28, COL_GAP = 48, PAD = 20, HEAD_H = 46;
const LABEL_H = 26, BLOCK_GAP = 40, ROOT_GAP = 84;
const TREE_VGAP = 64, TREE_ROW_GAP = 40, ORPHAN_GAP = 140;
export const ORPHAN_TITLE = "Hors arborescence";

const clamp = (v, a, b) => Math.max(a, Math.min(b, v));
const autoL = n => clamp(Math.ceil(Math.sqrt(n * 1.6)), 2, 12);

/* ---------- niveaux visibles et rattachement au plus proche ancêtre ---------- */
function visibility(levels) {
  const vis = new Uint8Array(N);
  const list = [];
  for (let i = 0; i < N; i++) if (levels.has(DEPTH[i])) { vis[i] = 1; list.push(i); }
  list.sort((a, b) => ORDER[a] - ORDER[b]);
  const vparent = new Int32Array(N).fill(-1);
  for (const v of list) {
    let p = PARENT[v];
    for (let guard = 0; p >= 0 && !vis[p] && guard < N; guard++) p = PARENT[p];
    vparent[v] = p >= 0 && vis[p] ? p : -1;
  }
  return { vis, visList: Int32Array.from(list), vparent };
}

/* ---------- mode Clusters ---------- */
function layoutBlock(block, Lopt, Hopt) {
  const nodes = block.nodes;
  const n = nodes.length;
  const L = Lopt || autoL(n);
  const H = Hopt || 12;
  const plain = n === 1;
  const bands = new Map();
  for (const i of nodes) {
    if (!bands.has(DEPTH[i])) bands.set(DEPTH[i], []);
    bands.get(DEPTH[i]).push(i);
  }
  const depths = [...bands.keys()].sort((a, b) => a - b);
  const columns = [{ items: [], rows: 0 }];
  let maxCols = 1;
  for (const depth of depths) {
    const list = bands.get(depth);
    const cols = Math.min(L, list.length);
    maxCols = Math.max(maxCols, cols);
    if (!plain) columns[columns.length - 1].items.push({ t: "label", depth, cont: false });
    for (let at = 0; at < list.length; at += cols) {
      let col = columns[columns.length - 1];
      if (col.rows >= H) {
        const last = col.items[col.items.length - 1];
        let carried = null;
        if (last && last.t === "label") { col.items.pop(); carried = last; }
        col = { items: [], rows: 0 };
        columns.push(col);
        if (carried) col.items.push(carried);
        else if (!plain) col.items.push({ t: "label", depth, cont: true });
      }
      col.items.push({ t: "row", nodes: list.slice(at, at + cols) });
      col.rows++;
    }
  }
  const pad = plain ? 0 : PAD;
  const head = plain ? 0 : HEAD_H;
  const colW = maxCols * (CARD_W + GAP_X) - GAP_X;
  const cards = [], labels = [];
  let maxH = 0;
  columns.forEach((col, ci) => {
    let y = 0;
    const cx = pad + ci * (colW + COL_GAP);
    for (const item of col.items) {
      if (item.t === "label") {
        labels.push({
          rx: cx, ry: head + pad + y + 4,
          text: `N${item.depth}${item.cont ? " (suite)" : ""}`
        });
        y += LABEL_H;
      } else {
        item.nodes.forEach((i, k) => cards.push({
          i, rx: cx + k * (CARD_W + GAP_X), ry: head + pad + y
        }));
        y += CARD_H + GAP_Y;
      }
    }
    maxH = Math.max(maxH, y - GAP_Y);
  });
  block.plain = plain;
  block.cards = cards;
  block.labels = labels;
  block.w = pad * 2 + columns.length * colW + (columns.length - 1) * COL_GAP;
  block.h = pad * 2 + head + Math.max(maxH, 0);
}

/* étagères : essaie plusieurs largeurs cibles, garde le ratio le plus proche */
function shelfPack(blocks, aspect, rootH) {
  const maxW = Math.max(...blocks.map(b => b.w));
  const sumW = blocks.reduce((s, b) => s + b.w + BLOCK_GAP, -BLOCK_GAP);
  const candidates = [];
  const steps = 36;
  for (let k = 0; k <= steps; k++) {
    candidates.push(maxW * Math.pow(Math.max(sumW / maxW, 1), k / steps));
  }
  let best = null;
  for (const target of candidates) {
    const rows = [];
    let row = null;
    for (const b of blocks) {
      if (!row || (row.w + BLOCK_GAP + b.w > target && row.blocks.length)) {
        row = { blocks: [], w: 0, h: 0 };
        rows.push(row);
      }
      row.w += (row.blocks.length ? BLOCK_GAP : 0) + b.w;
      row.h = Math.max(row.h, b.h);
      row.blocks.push(b);
    }
    const w = Math.max(...rows.map(r => r.w));
    const h = rootH + rows.reduce((s, r) => s + r.h, 0) + BLOCK_GAP * (rows.length - 1);
    const score = Math.abs(Math.log((w / h) / aspect));
    if (!best || score < best.score - 1e-9
      || (Math.abs(score - best.score) <= 1e-9 && w * h < best.w * best.h)) {
      best = { rows, w, h, score };
    }
  }
  return best;
}

function clusterLayout(ctx) {
  const { visList, Lopt, Hopt, aspect, pos } = ctx;
  const map = new Map();
  let rootVisible = false;
  for (const i of visList) {
    if (i === ROOT) { rootVisible = true; continue; }
    const key = BRANCH[i] >= 0 ? BRANCH[i] : -2;
    if (!map.has(key)) map.set(key, { key, nodes: [] });
    map.get(key).nodes.push(i);
  }
  const blocks = [...map.values()].sort((a, b) =>
    (a.key < 0 ? 1e9 : ORDER[a.key]) - (b.key < 0 ? 1e9 : ORDER[b.key]));
  for (const b of blocks) {
    layoutBlock(b, Lopt, Hopt);
    b.title = b.key < 0 ? ORPHAN_TITLE : NODES[b.key].title;
    b.color = b.key < 0 ? "#717680" : NODES[b.key].color;
  }
  const rootH = rootVisible ? CARD_H + ROOT_GAP : 0;
  const out = { blocks: [], labels: [] };
  let totalW = rootVisible ? CARD_W : 0;
  let packed = null;
  if (blocks.length) {
    packed = shelfPack(blocks, aspect, rootH);
    totalW = Math.max(totalW, packed.w);
  }
  if (rootVisible) {
    pos(ROOT, (totalW - CARD_W) / 2, 0);
  }
  if (packed) {
    let y = rootH;
    for (const row of packed.rows) {
      let x = (totalW - row.w) / 2;
      for (const b of row.blocks) {
        b.x = x; b.y = y;
        for (const c of b.cards) pos(c.i, x + c.rx, y + c.ry);
        for (const l of b.labels) out.labels.push({ x: x + l.rx, y: y + l.ry, text: l.text });
        if (!b.plain) {
          out.blocks.push({
            x, y, w: b.w, h: b.h, title: b.title, color: b.color,
            count: b.nodes.length
          });
        }
        x += b.w + BLOCK_GAP;
      }
      y += row.h + BLOCK_GAP;
    }
  }
  return out;
}

/* ---------- mode Arbre ---------- */
function treeLayout(ctx) {
  const { visList, vparent, Lopt, pos } = ctx;
  const kids = new Map();
  const roots = [], orphans = [];
  for (const v of visList) {
    const p = vparent[v];
    if (p >= 0) {
      if (!kids.has(p)) kids.set(p, []);
      kids.get(p).push(v);
    } else if (v === ROOT || BRANCH[v] >= 0) roots.push(v);
    else orphans.push(v);
  }
  const w = new Float64Array(N), h = new Float64Array(N);
  const rowsOf = new Map();
  const chunk = list => {
    const L = Lopt || autoL(list.length);
    const rows = [];
    for (let at = 0; at < list.length; at += L) rows.push(list.slice(at, at + L));
    return rows;
  };
  const rowSize = row => ({
    w: row.reduce((s, c) => s + w[c], 0) + GAP_X * (row.length - 1),
    h: row.reduce((m, c) => Math.max(m, h[c]), 0)
  });
  for (let k = visList.length - 1; k >= 0; k--) {
    const v = visList[k];
    const ch = kids.get(v);
    if (!ch) { w[v] = CARD_W; h[v] = CARD_H; continue; }
    const rows = chunk(ch);
    rowsOf.set(v, rows);
    let cw = 0, chh = 0;
    for (const r of rows) { const s = rowSize(r); cw = Math.max(cw, s.w); chh += s.h; }
    chh += TREE_ROW_GAP * (rows.length - 1);
    w[v] = Math.max(CARD_W, cw);
    h[v] = CARD_H + TREE_VGAP + chh;
  }
  const forestRows = list => chunk(list);
  const place = (rows, y0, totalW) => {
    let y = y0;
    const stack = [];
    for (const r of rows) {
      const s = rowSize(r);
      let x = (totalW - s.w) / 2;
      for (const c of r) { stack.push([c, x, y]); x += w[c] + GAP_X; }
      y += s.h + TREE_ROW_GAP;
    }
    while (stack.length) {
      const [v, x0, y0v] = stack.pop();
      pos(v, x0 + (w[v] - CARD_W) / 2, y0v);
      const rs = rowsOf.get(v);
      if (!rs) continue;
      let yy = y0v + CARD_H + TREE_VGAP;
      for (const r of rs) {
        const s = rowSize(r);
        let xx = x0 + (w[v] - s.w) / 2;
        for (const c of r) { stack.push([c, xx, yy]); xx += w[c] + GAP_X; }
        yy += s.h + TREE_ROW_GAP;
      }
    }
    return y - TREE_ROW_GAP;
  };
  const sizeOf = rows => ({
    w: rows.reduce((m, r) => Math.max(m, rowSize(r).w), 0),
    h: rows.reduce((s, r) => s + rowSize(r).h, 0) + TREE_ROW_GAP * (rows.length - 1)
  });
  const mainRows = forestRows(roots);
  const orphRows = forestRows(orphans);
  const mainS = sizeOf(mainRows), orphS = sizeOf(orphRows);
  const totalW = Math.max(mainS.w, orphS.w, orphans.length ? 360 : 0);
  const out = { blocks: [], labels: [] };
  const bottom = roots.length ? place(mainRows, 0, totalW) : -ORPHAN_GAP;
  if (orphans.length) {
    const y0 = bottom + ORPHAN_GAP;
    out.labels.push({ x: (totalW - orphS.w) / 2, y: y0 - 40, text: ORPHAN_TITLE, big: true });
    place(orphRows, y0, totalW);
  }
  return out;
}

/* ---------- point d'entrée ---------- */
export function layoutKey(o) {
  return [[...o.levels].sort((a, b) => a - b).join(","), o.mode, o.L || 0, o.H || 0,
    Math.round(o.aspect * 10)].join("|");
}

export function computeLayout(o) {
  const { levels, mode } = o;
  const Lopt = o.L > 0 ? o.L : 0, Hopt = o.H > 0 ? o.H : 0;
  const aspect = clamp(o.aspect || 1.6, 0.5, 4);
  const { vis, visList, vparent } = visibility(levels);
  const total = N + EXITS.length;
  const x = new Float32Array(total), y = new Float32Array(total);
  let minX = Infinity, minY = Infinity, maxX = -Infinity, maxY = -Infinity;
  const pos = (i, px, py) => {
    x[i] = px; y[i] = py;
    if (px < minX) minX = px;
    if (py < minY) minY = py;
    if (px + CARD_W > maxX) maxX = px + CARD_W;
    if (py + CARD_H > maxY) maxY = py + CARD_H;
  };
  const ctx = { visList, vparent, Lopt, Hopt, aspect, pos };
  const out = visList.length
    ? (mode === "tree" ? treeLayout(ctx) : clusterLayout(ctx))
    : { blocks: [], labels: [] };
  for (const b of out.blocks) {
    minX = Math.min(minX, b.x); minY = Math.min(minY, b.y);
    maxX = Math.max(maxX, b.x + b.w); maxY = Math.max(maxY, b.y + b.h);
  }
  if (!visList.length) { minX = minY = 0; maxX = maxY = 1; }
  const bounds = { x: minX, y: minY, w: maxX - minX, h: maxY - minY };

  // sorties : sous la carte, regroupées par hôte (positions stables)
  let exitBounds = null;
  if (EXITS.length) {
    const cols = clamp(Math.floor(bounds.w / (EXIT_W + 14)), 3, 14);
    const rowsN = Math.ceil(EXITS.length / cols);
    const width = Math.min(cols, EXITS.length) * (EXIT_W + 14) - 14;
    const x0 = bounds.x + (bounds.w - width) / 2;
    const y0 = bounds.y + bounds.h + 120;
    for (let k = 0; k < EXITS.length; k++) {
      x[N + k] = x0 + (k % cols) * (EXIT_W + 14);
      y[N + k] = y0 + Math.floor(k / cols) * (EXIT_H + 12);
    }
    exitBounds = { x: x0, y: y0, w: width, h: rowsN * (EXIT_H + 12) - 12 };
  }
  return {
    key: layoutKey(o), mode, L: Lopt, H: Hopt, x, y, vis, visList, vparent,
    blocks: out.blocks, labels: out.labels, bounds, exitBounds
  };
}
