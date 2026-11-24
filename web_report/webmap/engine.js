/* Carte Canvas 2D : zoom/déplacement (d3-zoom), rendu à la demande, culling,
 * niveaux de détail, liens par lots, grille spatiale, mini-carte. */
import { select } from "d3-selection";
import { zoom, zoomIdentity } from "d3-zoom";
import "d3-transition";
import {
  N, NODES, EXITS, EDGES, GROUPS, ROOT, PARENT,
  OUT_GROUPS, IN_GROUPS, links, adjacency
} from "./model.js";
import { computeLayout, layoutKey, CARD_W, CARD_H, EXIT_W, EXIT_H } from "./layout.js";
import { ImageStore } from "./images.js";
import { statusInfo, isMasked } from "./util.js";

export const LAYERS = [
  { key: "tree", label: "Arborescence", color: "#7F56D9", dash: [], kind: 0 },
  { key: "cross", label: "Liens transversaux", color: "#717680", dash: [6, 5], kind: 1 },
  { key: "redirect", label: "Redirections", color: "#D9822B", dash: [2, 4], kind: 2 },
  { key: "form", label: "Formulaires", color: "#1F7A4D", dash: [9, 3, 2, 3], kind: 3 },
  { key: "external", label: "Liens externes", color: "#2D7DD2", dash: [1, 5], kind: 4 },
  { key: "new_window", label: "Nouvelle fenêtre", color: "#C23B8A", dash: [12, 4], kind: 5 }
];
const LAYER = Object.fromEntries(LAYERS.map(l => [l.key, l]));
const AGG = ["redirect", "form", "external", "new_window"];
const LIMIT_LINKS = 3000;
const FOCUS_CAP = 700;
const FONT = 'system-ui, -apple-system, "Segoe UI", sans-serif';
const ZOOM_MIN = 0.02, ZOOM_MAX = 3;
const CELL = 320;
const ANIM_MS = 250;
const READABLE_K = 0.7;
const BIG_SITE = 150;
const INK = "#0A0D12", LINE = "#E9EAEB", LINE2 = "#D5D7DA", MUTED = "#717680";

const clamp = (v, a, b) => Math.max(a, Math.min(b, v));

function rr(ctx, x, y, w, h, r) {
  ctx.beginPath();
  if (ctx.roundRect) { ctx.roundRect(x, y, w, h, r); return; }
  ctx.moveTo(x + r, y);
  ctx.arcTo(x + w, y, x + w, y + h, r);
  ctx.arcTo(x + w, y + h, x, y + h, r);
  ctx.arcTo(x, y + h, x, y, r);
  ctx.arcTo(x, y, x + w, y, r);
  ctx.closePath();
}

function ellipsize(ctx, text, maxW) {
  if (ctx.measureText(text).width <= maxW) return text;
  let lo = 0, hi = text.length;
  while (lo < hi) {
    const mid = (lo + hi + 1) >> 1;
    if (ctx.measureText(`${text.slice(0, mid)}…`).width <= maxW) lo = mid; else hi = mid - 1;
  }
  return `${text.slice(0, lo)}…`;
}

function wrapLines(ctx, text, maxW, maxLines) {
  const words = String(text).split(/\s+/).filter(Boolean);
  const lines = [];
  let cur = "";
  let i = 0;
  for (; i < words.length; i++) {
    const trial = cur ? `${cur} ${words[i]}` : words[i];
    if (ctx.measureText(trial).width <= maxW) { cur = trial; continue; }
    if (cur) {
      lines.push(cur);
      cur = "";
      if (lines.length === maxLines) break;
      i--;
      continue;
    }
    // mot plus large que la ligne : coupe
    lines.push(ellipsize(ctx, words[i], maxW));
    if (lines.length === maxLines) { i++; break; }
  }
  if (lines.length < maxLines && cur) { lines.push(cur); i = words.length; }
  if (i < words.length && lines.length) {
    const last = lines.length - 1;
    lines[last] = ellipsize(ctx, `${lines[last]} ${words.slice(i).join(" ")}`, maxW);
  }
  return lines.length ? lines : [""];
}

export class MapEngine {
  constructor({ canvas, mini, onSelect, onStatus }) {
    this.canvas = canvas;
    this.ctx = canvas.getContext("2d");
    this.mini = mini;
    this.mctx = mini ? mini.getContext("2d") : null;
    this.onSelect = onSelect || (() => {});
    this.onStatus = onStatus || (() => {});
    this.W = 0; this.H = 0; this.dpr = 1;
    this.t = { k: 1, x: 0, y: 0 };
    this.cfg = {
      levels: new Set(), mode: "clusters", L: 0, H: 0,
      layers: { tree: true }, showMenu: false, showHidden: false,
      selected: -1, matches: new Set(), hasQuery: false, statusOk: null
    };
    this.layout = null;
    this.cur = null;
    this.anim = null;
    this.memo = new Map();
    this.grid = new Map();
    this.hover = -1;
    this.pointer = null;
    this.stats = { nodes: 0, edges: 0, exits: 0 };
    this.fitted = false;
    this.pendingFocus = -1;
    this.store = new ImageStore(() => this.schedule());
    this.ld = { limited: {}, total: 0, lists: {}, crossList: null, nwCross: null, counts: {} };
    this.exitActive = new Uint8Array(EXITS.length);
    this.status = { limited: false, total: 0 };
    this.raf = 0;
    this.configured = false;
    this.relayoutTimer = 0;
    this.miniLayer = null;
    this.frames = 0;
    this.textCache = new Map();

    this.sel = select(canvas);
    this.zoom = zoom()
      .scaleExtent([ZOOM_MIN, ZOOM_MAX])
      .on("zoom", ev => {
        this.t = { k: ev.transform.k, x: ev.transform.x, y: ev.transform.y };
        this.schedule();
      });
    this.sel.call(this.zoom).on("dblclick.zoom", null);
    canvas.addEventListener("mousemove", this._move = e => this.onMove(e));
    canvas.addEventListener("mouseleave", this._leave = () => {
      this.pointer = null;
      if (this.hover !== -1) { this.hover = -1; this.rebuildExitActive(); this.schedule(); }
      canvas.style.cursor = "default";
    });
    canvas.addEventListener("click", this._click = e => this.onClick(e));
    canvas.addEventListener("dblclick", this._dbl = e => this.onDouble(e));
    if (mini) {
      let down = false;
      const go = e => {
        const r = mini.getBoundingClientRect();
        this.centerFromMini(e.clientX - r.left, e.clientY - r.top);
      };
      mini.addEventListener("pointerdown", this._md = e => {
        down = true; mini.setPointerCapture(e.pointerId); go(e);
      });
      mini.addEventListener("pointermove", this._mm = e => { if (down) go(e); });
      mini.addEventListener("pointerup", this._mu = () => { down = false; });
    }
    this.ro = new ResizeObserver(() => this.resize());
    this.ro.observe(canvas.parentElement);
    this.resize(true);
  }

  destroy() {
    cancelAnimationFrame(this.raf);
    clearTimeout(this.relayoutTimer);
    this.ro.disconnect();
    this.sel.on(".zoom", null).interrupt();
    this.canvas.removeEventListener("mousemove", this._move);
    this.canvas.removeEventListener("mouseleave", this._leave);
    this.canvas.removeEventListener("click", this._click);
    this.canvas.removeEventListener("dblclick", this._dbl);
    this.store.clear();
  }

  /* liens transversaux chargés : recalcule les listes éligibles */
  linksChanged() { this.updateLinks(); this.schedule(); }

  /* ---------- configuration ---------- */
  setConfig(patch) {
    const prev = this.cfg;
    this.configured = true;
    const next = { ...prev, ...patch };
    this.cfg = next;
    const layoutChanged = !this.layout || this.layoutKeyOf(next) !== this.layout.key;
    if (layoutChanged) this.relayout(!!this.layout);
    else if (patch.layers || "showMenu" in patch || "showHidden" in patch) this.updateLinks();
    if ("selected" in patch && patch.selected !== prev.selected) this.rebuildExitActive();
    this.schedule();
  }

  layoutKeyOf(c) {
    return layoutKey({
      levels: c.levels, mode: c.mode, L: c.L, H: c.H,
      aspect: this.aspect()
    });
  }

  aspect() { return this.W && this.H ? this.W / this.H : 1.6; }

  /* ---------- disposition ---------- */
  relayout(animate) {
    if (!this.W) return; // attend la taille
    const c = this.cfg;
    const o = { levels: c.levels, mode: c.mode, L: c.L, H: c.H, aspect: this.aspect() };
    const key = layoutKey(o);
    let layout = this.memo.get(key);
    if (!layout) {
      layout = computeLayout(o);
      this.memo.set(key, layout);
      if (this.memo.size > 8) this.memo.delete(this.memo.keys().next().value);
    }
    const old = this.layout;
    if (old && animate && old !== layout) {
      const fx = this.cur.x.slice(), fy = this.cur.y.slice();
      this.anim = { t0: performance.now(), fx, fy, oldVis: old.vis };
    } else if (!animate) this.anim = null;
    this.layout = layout;
    this.cur = { x: new Float32Array(layout.x), y: new Float32Array(layout.y) };
    if (this.anim) this.applyAnim(0);
    this.buildGrid();
    this.buildMiniLayer();
    this.updateLinks();
    if (!old || !this.fitted) { this.initialView(); this.fitted = true; }
    else if (!this.centerInBounds()) this.fit(300);
    if (this.pendingFocus >= 0 && layout.vis[this.pendingFocus]) {
      const i = this.pendingFocus; this.pendingFocus = -1; this.focusNode(i);
    }
    this.schedule();
  }

  centerInBounds() {
    const b = this.pagesBounds(true);
    const { k, x, y } = this.t;
    const cx = (this.W / 2 - x) / k, cy = (this.H / 2 - y) / k;
    const mx = b.w * 0.3 + 300, my = b.h * 0.3 + 300;
    return cx > b.x - mx && cx < b.x + b.w + mx && cy > b.y - my && cy < b.y + b.h + my;
  }

  applyAnim(now) {
    const a = this.anim, L = this.layout;
    const p = clamp((now - a.t0) / ANIM_MS, 0, 1);
    const e = 1 - Math.pow(1 - p, 3);
    const cx = this.cur.x, cy = this.cur.y;
    for (let i = 0; i < N; i++) {
      if (!L.vis[i]) continue;
      if (a.oldVis[i] && p < 1) {
        cx[i] = a.fx[i] + (L.x[i] - a.fx[i]) * e;
        cy[i] = a.fy[i] + (L.y[i] - a.fy[i]) * e;
      } else { cx[i] = L.x[i]; cy[i] = L.y[i]; }
    }
    return p >= 1;
  }

  pagesBounds(withExits) {
    const L = this.layout;
    if (!L) return { x: 0, y: 0, w: 1, h: 1 };
    const b = L.bounds;
    if (withExits && L.exitBounds && this.exitsShown()) {
      const e = L.exitBounds;
      const x0 = Math.min(b.x, e.x), y0 = Math.min(b.y, e.y);
      return {
        x: x0, y: y0,
        w: Math.max(b.x + b.w, e.x + e.w) - x0, h: Math.max(b.y + b.h, e.y + e.h) - y0
      };
    }
    return b;
  }

  exitsShown() {
    for (let i = 0; i < this.exitActive.length; i++) if (this.exitActive[i]) return true;
    return false;
  }

  buildGrid() {
    const g = new Map();
    const L = this.layout;
    const add = (i, w, h) => {
      const x0 = Math.floor(L.x[i] / CELL), x1 = Math.floor((L.x[i] + w) / CELL);
      const y0 = Math.floor(L.y[i] / CELL), y1 = Math.floor((L.y[i] + h) / CELL);
      for (let cx = x0; cx <= x1; cx++) {
        for (let cy = y0; cy <= y1; cy++) {
          const key = cx * 100003 + cy;
          const cell = g.get(key);
          if (cell) cell.push(i); else g.set(key, [i]);
        }
      }
    };
    for (const i of L.visList) add(i, CARD_W, CARD_H);
    for (let k = 0; k < EXITS.length; k++) add(N + k, EXIT_W, EXIT_H);
    this.grid = g;
  }

  hitTest(wx, wy) {
    const cell = this.grid.get(Math.floor(wx / CELL) * 100003 + Math.floor(wy / CELL));
    if (!cell) return -1;
    const L = this.layout;
    for (let j = cell.length - 1; j >= 0; j--) {
      const i = cell[j];
      if (i >= N) {
        if (!this.exitActive[i - N]) continue;
        if (wx >= L.x[i] && wx <= L.x[i] + EXIT_W && wy >= L.y[i] && wy <= L.y[i] + EXIT_H) return i;
      } else if (wx >= L.x[i] && wx <= L.x[i] + CARD_W && wy >= L.y[i] && wy <= L.y[i] + CARD_H) {
        return i;
      }
    }
    return -1;
  }

  /* ---------- liens ---------- */
  crossAllowed(flags) {
    if ((flags & 1) && !this.cfg.showMenu) return false;
    if ((flags & 2) && !this.cfg.showHidden) return false;
    return true;
  }

  /* recalcule les listes de liens éligibles (couches, niveaux, options) */
  updateLinks() {
    const L = this.layout;
    if (!L) return;
    const { layers } = this.cfg;
    const vis = L.vis;
    const ld = { limited: {}, total: 0, lists: {}, crossList: null, nwCross: null, counts: {} };
    for (const key of AGG) {
      if (!layers[key]) continue;
      const kind = LAYER[key].kind;
      const list = [];
      for (let g = 0; g < GROUPS; g++) {
        if (EDGES[g * 5 + 2] !== kind) continue;
        const s = EDGES[g * 5], t = EDGES[g * 5 + 1];
        if (!vis[s] || (t < N && !vis[t])) continue;
        list.push(g);
      }
      ld.counts[key] = list.length;
      ld.lists[key] = list;
    }
    if (links.cross && (layers.cross || layers.new_window)) {
      const c = links.cross, m = c.length / 3;
      let nCross = 0, nNw = 0;
      const crossIdx = [], nwIdx = [];
      for (let i = 0; i < m; i++) {
        const s = c[i * 3], t = c[i * 3 + 1], f = c[i * 3 + 2];
        if (s >= N || t >= N || !vis[s] || !vis[t] || !this.crossAllowed(f)) continue;
        nCross++;
        if (nCross <= LIMIT_LINKS) crossIdx.push(i);
        if (f & 8) { nNw++; if (nNw <= LIMIT_LINKS) nwIdx.push(i); }
      }
      if (layers.cross) { ld.counts.cross = nCross; ld.crossList = crossIdx; }
      if (layers.new_window) {
        ld.counts.new_window = (ld.counts.new_window || 0) + nNw;
        ld.nwCross = { list: nwIdx, n: nNw };
      }
    }
    let total = 0;
    for (const key of Object.keys(ld.counts)) {
      if (ld.counts[key] > LIMIT_LINKS) { ld.limited[key] = true; total += ld.counts[key]; }
    }
    ld.total = total;
    this.ld = ld;
    this.rebuildExitActive();
    const limited = total > 0;
    if (limited !== this.status.limited || total !== this.status.total) {
      this.status = { limited, total };
      this.onStatus(this.status);
    }
  }

  rebuildExitActive() {
    const act = new Uint8Array(EXITS.length);
    for (const key of AGG) {
      const list = this.ld.lists[key];
      if (!list || this.ld.limited[key]) continue;
      for (const g of list) {
        const t = EDGES[g * 5 + 1];
        if (t >= N) act[t - N] = 1;
      }
    }
    for (const item of this.focusLinks()) {
      if (item[1] >= N) act[item[1] - N] = 1;
    }
    this.exitActive = act;
  }

  focusNodes() {
    const out = [];
    if (this.cfg.selected >= 0) out.push(this.cfg.selected);
    if (this.hover >= 0 && this.hover < N && this.hover !== this.cfg.selected) out.push(this.hover);
    return out;
  }

  /* liens (couches actives) d'une page : [s, t, couche, menu] */
  linksOfNode(v, out) {
    const L = this.layout, vis = L.vis, layers = this.cfg.layers;
    for (const key of AGG) {
      if (!layers[key]) continue;
      const kind = LAYER[key].kind;
      for (const list of [OUT_GROUPS.get(v), IN_GROUPS.get(v)]) {
        if (!list) continue;
        for (const g of list) {
          if (EDGES[g * 5 + 2] !== kind) continue;
          const s = EDGES[g * 5], t = EDGES[g * 5 + 1];
          if (!vis[s] || (t < N && !vis[t])) continue;
          if (out.length < FOCUS_CAP) out.push([s, t, key, 0]);
        }
      }
    }
    if (links.cross && (layers.cross || layers.new_window)) {
      const adj = adjacency(), c = links.cross;
      const scan = (list, a, b) => {
        for (let j = a; j < b; j++) {
          const i = list[j];
          const s = c[i * 3], t = c[i * 3 + 1], f = c[i * 3 + 2];
          if (!vis[s] || !vis[t] || !this.crossAllowed(f)) continue;
          if (layers.cross && out.length < FOCUS_CAP) out.push([s, t, "cross", f & 1]);
          if (layers.new_window && (f & 8) && out.length < FOCUS_CAP) out.push([s, t, "new_window", 0]);
        }
      };
      scan(adj.outList, adj.outStart[v], adj.outStart[v + 1]);
      scan(adj.inList, adj.inStart[v], adj.inStart[v + 1]);
    }
    return out;
  }

  focusLinks() {
    const out = [];
    for (const v of this.focusNodes()) if (v < N && this.layout.vis[v]) this.linksOfNode(v, out);
    return out;
  }

  /* ---------- tailles, vue ---------- */
  resize(first) {
    const wrap = this.canvas.parentElement;
    const w = wrap.clientWidth, h = wrap.clientHeight;
    if (!w || !h) return;
    if (w === this.W && h === this.H && !first) return;
    const dw = w - this.W, dh = h - this.H;
    const had = this.W > 0;
    this.W = w; this.H = h;
    this.zoom.extent([[0, 0], [w, h]]);
    if (had && this.fitted) {
      // conserve le centre de la vue
      const t = zoomIdentity.translate(this.t.x + dw / 2, this.t.y + dh / 2).scale(this.t.k);
      this.sel.call(this.zoom.transform, t);
    }
    this.sizeCanvas();
    if (!this.layout) { if (this.configured) this.relayout(false); return; }
    clearTimeout(this.relayoutTimer);
    this.relayoutTimer = setTimeout(() => {
      if (this.layoutKeyOf(this.cfg) !== this.layout.key) this.relayout(true);
    }, 150);
    this.schedule();
  }

  sizeCanvas() {
    const dpr = window.devicePixelRatio || 1;
    this.dpr = dpr;
    const cw = Math.round(this.W * dpr), ch = Math.round(this.H * dpr);
    if (this.canvas.width !== cw || this.canvas.height !== ch) {
      this.canvas.width = cw; this.canvas.height = ch;
    }
    if (this.mini) {
      const mw = this.mini.clientWidth, mh = this.mini.clientHeight;
      if (mw && (this.mini.width !== Math.round(mw * dpr))) {
        this.mini.width = Math.round(mw * dpr); this.mini.height = Math.round(mh * dpr);
        this.buildMiniLayer();
      }
    }
  }

  setTransform(t, duration) {
    const target = zoomIdentity.translate(t.x, t.y).scale(clamp(t.k, ZOOM_MIN, ZOOM_MAX));
    if (duration > 0) this.sel.transition().duration(duration).call(this.zoom.transform, target);
    else { this.sel.interrupt(); this.sel.call(this.zoom.transform, target); }
  }

  fitTransform(pad = 0.12) {
    const b = this.pagesBounds(true);
    const k = clamp(Math.min(this.W / (b.w * (1 + 2 * pad)), this.H / (b.h * (1 + 2 * pad)), 1),
      ZOOM_MIN, ZOOM_MAX);
    return {
      k, x: this.W / 2 - (b.x + b.w / 2) * k, y: this.H / 2 - (b.y + b.h / 2) * k
    };
  }

  readableTransform() {
    const L = this.layout;
    const b = this.pagesBounds(false);
    let first = L.visList.length ? L.visList[0] : -1;
    if (ROOT >= 0 && L.vis[ROOT]) first = ROOT;
    const cx = first >= 0 ? L.x[first] + CARD_W / 2 : b.x + b.w / 2;
    const top = first >= 0 ? L.y[first] : b.y;
    const k = READABLE_K;
    // sans jamais rogner le bord gauche de la disposition
    const x = Math.max(this.W / 2 - cx * k, 24 - b.x * k);
    return { k, x, y: 40 - top * k };
  }

  initialView() {
    const fit = this.fitTransform();
    if (fit.k >= READABLE_K || this.layout.visList.length >= BIG_SITE) this.setTransform(fit, 0);
    else this.setTransform(this.readableTransform(), 0);
  }

  fit(duration = 300) { this.setTransform(this.fitTransform(), duration); }
  readable(duration = 300) { this.setTransform(this.readableTransform(), duration); }
  zoomBy(f) { this.sel.transition().duration(200).call(this.zoom.scaleBy, f); }

  focusNode(i, duration = 350) {
    if (i < 0 || i >= N) return;
    if (!this.layout.vis[i]) { this.pendingFocus = i; return; }
    const k = Math.max(this.t.k, 0.8);
    const cx = this.layout.x[i] + CARD_W / 2, cy = this.layout.y[i] + CARD_H / 2;
    this.setTransform({ k, x: this.W / 2 - cx * k, y: this.H / 2 - cy * k }, duration);
  }

  centerFromMini(mx, my) {
    const m = this.miniMap;
    if (!m) return;
    const wx = m.bx + (mx - m.ox) / m.s, wy = m.by + (my - m.oy) / m.s;
    this.sel.interrupt();
    this.sel.call(this.zoom.translateTo, wx, wy);
  }

  /* ---------- pointeur ---------- */
  eventPoint(e) {
    const r = this.canvas.getBoundingClientRect();
    return [e.clientX - r.left, e.clientY - r.top];
  }

  toWorld(px, py) { return [(px - this.t.x) / this.t.k, (py - this.t.y) / this.t.k]; }

  onMove(e) {
    if (e.buttons) return;
    const [px, py] = this.eventPoint(e);
    this.pointer = [px, py];
    const [wx, wy] = this.toWorld(px, py);
    const h = this.hitTest(wx, wy);
    if (h !== this.hover) {
      this.hover = h;
      this.canvas.style.cursor = h >= 0 && h < N ? "pointer" : "default";
      this.rebuildExitActive();
    }
    if (this.t.k < 0.6 || h !== -1) this.schedule();
  }

  onClick(e) {
    const [px, py] = this.eventPoint(e);
    const [wx, wy] = this.toWorld(px, py);
    const h = this.hitTest(wx, wy);
    if (h >= N) return;
    this.onSelect(h);
  }

  onDouble(e) {
    const [px, py] = this.eventPoint(e);
    const [wx, wy] = this.toWorld(px, py);
    const h = this.hitTest(wx, wy);
    if (h >= 0 && h < N) { this.onSelect(h); this.focusNode(h, 300); return; }
    this.sel.transition().duration(250).call(this.zoom.scaleBy, 2, [px, py]);
  }

  /* ---------- rendu ---------- */
  schedule() {
    if (this.raf) return;
    this.raf = requestAnimationFrame(() => this.render());
  }

  render() {
    this.raf = 0;
    if (!this.layout || !this.W) return;
    const now = performance.now();
    let animating = false;
    if (this.anim) {
      if (this.applyAnim(now)) {
        this.anim = null;
        this.cur.x.set(this.layout.x); this.cur.y.set(this.layout.y);
      } else animating = true;
    }
    this.sizeCanvas();
    const ctx = this.ctx, dpr = this.dpr, { k, x, y } = this.t;
    ctx.setTransform(1, 0, 0, 1, 0, 0);
    ctx.fillStyle = "#F5F5F6";
    ctx.fillRect(0, 0, this.canvas.width, this.canvas.height);
    ctx.setTransform(dpr * k, 0, 0, dpr * k, dpr * x, dpr * y);
    ctx.textBaseline = "alphabetic";
    ctx.lineJoin = "round";
    const view = {
      x0: -x / k - 40, y0: -y / k - 40,
      x1: (this.W - x) / k + 40, y1: (this.H - y) / k + 40
    };
    this.view = view;
    this.stats = { nodes: 0, edges: 0, exits: 0 };
    const lod = k < 0.25 ? 0 : k < 0.6 ? 1 : 2;
    this.lod = lod;
    if (this.layout.mode === "clusters") this.drawBlocks(ctx, view, k);
    if (this.cfg.layers.tree) this.drawTree(ctx, view, k);
    this.drawLinks(ctx, view, k);
    const visible = this.drawNodes(ctx, view, k, lod);
    this.drawFocus(ctx, view, k);
    this.drawOverlays(ctx);
    this.drawMini();
    this.requestImages(visible, lod, view);
    this.frames++;
    this.lastMs = performance.now() - now;
    if (animating) this.schedule();
  }

  drawBlocks(ctx, view, k) {
    const { blocks, labels } = this.layout;
    for (const b of blocks) {
      if (b.x > view.x1 || b.y > view.y1 || b.x + b.w < view.x0 || b.y + b.h < view.y0) continue;
      rr(ctx, b.x, b.y, b.w, b.h, 16);
      ctx.fillStyle = "rgba(255,255,255,0.62)";
      ctx.fill();
      ctx.lineWidth = 1 / k;
      ctx.strokeStyle = LINE;
      ctx.stroke();
      const size = clamp(15 / k, 18, 40);
      ctx.font = `600 ${size}px ${FONT}`;
      ctx.fillStyle = b.color;
      ctx.fillRect(b.x + 20, b.y + 16, 8, size);
      ctx.fillStyle = INK;
      const meta = ` · ${b.count} page${b.count > 1 ? "s" : ""}`;
      const maxW = b.w - 80;
      const title = ellipsize(ctx, b.title, Math.max(60, maxW * 0.8));
      ctx.fillText(title, b.x + 36, b.y + 16 + size * 0.86);
      const tw = ctx.measureText(title).width;
      ctx.font = `400 ${size * 0.72}px ${FONT}`;
      ctx.fillStyle = MUTED;
      if (36 + tw + ctx.measureText(meta).width < b.w - 16) {
        ctx.fillText(meta, b.x + 36 + tw, b.y + 16 + size * 0.86);
      }
    }
    if (k > 0.1) {
      const size = clamp(12 / k, 12, 26);
      ctx.font = `600 ${size}px ${FONT}`;
      ctx.fillStyle = MUTED;
      for (const l of labels) {
        if (l.x > view.x1 || l.y > view.y1 || l.x + 200 < view.x0 || l.y + 30 < view.y0) continue;
        ctx.fillText(l.text, l.x, l.y + size);
      }
    }
  }

  drawTree(ctx, view, k) {
    const L = this.layout, cx = this.cur.x, cy = this.cur.y;
    const vp = L.vparent;
    ctx.lineWidth = Math.max(1, 1.3 / k);
    for (let pass = 0; pass < 2; pass++) {
      const dashed = pass === 1;
      ctx.beginPath();
      let n = 0;
      for (const v of L.visList) {
        const p = vp[v];
        if (p < 0 || (PARENT[v] !== p) !== dashed) continue;
        const x1 = cx[p] + CARD_W / 2, y1 = cy[p] + CARD_H;
        const x2 = cx[v] + CARD_W / 2, y2 = cy[v];
        if (Math.max(x1, x2) < view.x0 || Math.min(x1, x2) > view.x1
          || Math.max(y1, y2) < view.y0 || Math.min(y1, y2) > view.y1) continue;
        const my = Math.max(y1 + 8, y2 - 18);
        ctx.moveTo(x1, y1); ctx.lineTo(x1, my); ctx.lineTo(x2, my); ctx.lineTo(x2, y2);
        n++;
      }
      if (!n) continue;
      ctx.strokeStyle = dashed ? "rgba(113,118,128,0.7)" : "rgba(127,86,217,0.42)";
      ctx.setLineDash(dashed ? [6 / k, 5 / k] : []);
      ctx.stroke();
      this.stats.edges += n;
    }
    ctx.setLineDash([]);
  }

  anchors(s, t) {
    const cx = this.cur.x, cy = this.cur.y;
    const sw = CARD_W, sh = CARD_H;
    const tw = t >= N ? EXIT_W : CARD_W, th = t >= N ? EXIT_H : CARD_H;
    const sx = cx[s], sy = cy[s], tx = cx[t], ty = cy[t];
    const dx = tx + tw / 2 - (sx + sw / 2), dy = ty + th / 2 - (sy + sh / 2);
    if (Math.abs(dy) >= Math.abs(dx) * 0.25) {
      return dy >= 0
        ? [sx + sw / 2, sy + sh, tx + tw / 2, ty]
        : [sx + sw / 2, sy, tx + tw / 2, ty + th];
    }
    return dx >= 0
      ? [sx + sw, sy + sh / 2, tx, ty + th / 2]
      : [sx, sy + sh / 2, tx + tw, ty + th / 2];
  }

  addSegment(ctx, s, t, view, arrow, k) {
    const a = this.anchors(s, t);
    if (Math.max(a[0], a[2]) < view.x0 || Math.min(a[0], a[2]) > view.x1
      || Math.max(a[1], a[3]) < view.y0 || Math.min(a[1], a[3]) > view.y1) return false;
    ctx.moveTo(a[0], a[1]); ctx.lineTo(a[2], a[3]);
    if (arrow) {
      const ang = Math.atan2(a[3] - a[1], a[2] - a[0]), len = 11;
      ctx.moveTo(a[2] - len * Math.cos(ang - 0.45), a[3] - len * Math.sin(ang - 0.45));
      ctx.lineTo(a[2], a[3]);
      ctx.lineTo(a[2] - len * Math.cos(ang + 0.45), a[3] - len * Math.sin(ang + 0.45));
    }
    return true;
  }

  strokeBatch(ctx, layer, color, alpha, k, width) {
    ctx.globalAlpha = alpha;
    ctx.strokeStyle = color;
    ctx.lineWidth = width / k;
    ctx.setLineDash(layer.dash.map(d => d / k));
    ctx.stroke();
    ctx.setLineDash([]);
    ctx.globalAlpha = 1;
  }

  drawLinks(ctx, view, k) {
    const { lists, limited, crossList, nwCross } = this.ld;
    const c = links.cross;
    const hasFocus = this.focusNodes().length > 0;
    const base = hasFocus ? 0.35 : 0.7;
    for (const key of AGG) {
      const list = lists[key];
      if (!list || limited[key]) continue;
      const layer = LAYER[key];
      ctx.beginPath();
      let n = 0;
      const arrow = k > 0.6 && list.length < 400;
      for (const g of list) if (this.addSegment(ctx, EDGES[g * 5], EDGES[g * 5 + 1], view, arrow, k)) n++;
      if (n) { this.strokeBatch(ctx, layer, layer.color, base, k, 1.4); this.stats.edges += n; }
    }
    if (crossList && !limited.cross && c) {
      const layer = LAYER.cross;
      const arrow = k > 0.6 && crossList.length < 400;
      for (const menu of [0, 1]) {
        ctx.beginPath();
        let n = 0;
        for (const i of crossList) {
          if ((c[i * 3 + 2] & 1) !== menu) continue;
          if (this.addSegment(ctx, c[i * 3], c[i * 3 + 1], view, arrow, k)) n++;
        }
        if (n) {
          this.strokeBatch(ctx, layer, layer.color, menu ? base * 0.45 : base, k, 1.2);
          this.stats.edges += n;
        }
      }
    }
    if (nwCross && !limited.new_window && c) {
      const layer = LAYER.new_window;
      ctx.beginPath();
      let n = 0;
      for (const i of nwCross.list) if (this.addSegment(ctx, c[i * 3], c[i * 3 + 1], view, false, k)) n++;
      if (n) { this.strokeBatch(ctx, layer, layer.color, base, k, 1.4); this.stats.edges += n; }
    }
  }

  isDim(i) {
    const c = this.cfg;
    return (c.hasQuery && !c.matches.has(i)) || (c.statusOk && !c.statusOk[i]);
  }

  drawNodes(ctx, view, k, lod) {
    const L = this.layout, cx = this.cur.x, cy = this.cur.y;
    const visible = [];
    for (const i of L.visList) {
      const x = cx[i], y = cy[i];
      if (x > view.x1 || y > view.y1 || x + CARD_W < view.x0 || y + CARD_H < view.y0) continue;
      visible.push(i);
    }
    this.stats.nodes = visible.length;
    if (lod === 0) {
      for (const i of visible) {
        const dim = this.isDim(i);
        ctx.globalAlpha = dim ? 0.25 : 1;
        ctx.fillStyle = NODES[i].color || "#7562E8";
        ctx.fillRect(cx[i], cy[i], CARD_W, CARD_H);
        if (PROBLEMSET.has(NODES[i].status)) {
          ctx.fillStyle = "#B42318";
          ctx.fillRect(cx[i], cy[i] + CARD_H - 40, CARD_W, 40);
        }
      }
      ctx.globalAlpha = 1;
    } else if (lod === 1) {
      for (const i of visible) this.drawMid(ctx, i, cx[i], cy[i], k);
    } else {
      for (const i of visible) this.drawCard(ctx, i, cx[i], cy[i], k);
    }
    // sorties actives
    if (this.exitsShown()) {
      for (let e = 0; e < EXITS.length; e++) {
        if (!this.exitActive[e]) continue;
        const x = cx[N + e], y = cy[N + e];
        if (x > view.x1 || y > view.y1 || x + EXIT_W < view.x0 || y + EXIT_H < view.y0) continue;
        this.drawExit(ctx, e, x, y, k, lod);
        this.stats.exits++;
      }
    }
    return visible;
  }

  drawExit(ctx, e, x, y, k, lod) {
    if (lod === 0) {
      ctx.fillStyle = "#175CD3";
      ctx.fillRect(x, y, EXIT_W, EXIT_H);
      return;
    }
    rr(ctx, x, y, EXIT_W, EXIT_H, EXIT_H / 2);
    ctx.fillStyle = "#fff"; ctx.fill();
    ctx.setLineDash([4 / k, 3 / k]);
    ctx.lineWidth = 1 / k; ctx.strokeStyle = LINE2; ctx.stroke();
    ctx.setLineDash([]);
    ctx.font = `600 11px ${FONT}`;
    ctx.fillStyle = "#175CD3";
    ctx.fillText("Sortie", x + 14, y + 21);
    const w = ctx.measureText("Sortie ").width;
    ctx.font = `400 11px ${FONT}`;
    ctx.fillStyle = INK;
    let text = this.textCache.get(`x${e}`);
    if (!text) {
      text = ellipsize(ctx, EXITS[e].host, EXIT_W - 28 - w);
      this.textCache.set(`x${e}`, text);
    }
    ctx.fillText(text, x + 14 + w, y + 21);
  }

  nodeOutline(ctx, i, x, y, k, color, width, pad) {
    rr(ctx, x - pad / k, y - pad / k, CARD_W + 2 * pad / k, CARD_H + 2 * pad / k, 12 + pad / k);
    ctx.lineWidth = width / k;
    ctx.strokeStyle = color;
    ctx.stroke();
  }

  drawMid(ctx, i, x, y, k) {
    const n = NODES[i];
    const dim = this.isDim(i);
    ctx.globalAlpha = dim ? 0.3 : 1;
    rr(ctx, x, y, CARD_W, CARD_H, 14);
    ctx.fillStyle = "#fff"; ctx.fill();
    ctx.lineWidth = 1 / k; ctx.strokeStyle = LINE2; ctx.stroke();
    ctx.save();
    rr(ctx, x, y, CARD_W, CARD_H, 14); ctx.clip();
    ctx.fillStyle = n.color || "#7562E8";
    ctx.fillRect(x, y, CARD_W, 14);
    ctx.restore();
    const size = clamp(Math.round(13 / k / 4) * 4, 16, 36);
    ctx.font = `600 ${size}px ${FONT}`;
    const key = `m${i}:${size}`;
    let lines = this.textCache.get(key);
    if (!lines) {
      lines = wrapLines(ctx, n.title, CARD_W - 28, Math.max(2, Math.floor((CARD_H - 70) / (size * 1.2))));
      this.textCache.set(key, lines);
      if (this.textCache.size > 6000) this.textCache.clear();
    }
    ctx.fillStyle = INK;
    lines.forEach((ln, j) => ctx.fillText(ln, x + 14, y + 40 + size + j * size * 1.2));
    const [label, color] = statusInfo(n.status);
    const fs = Math.round(size * 0.72);
    ctx.font = `500 ${fs}px ${FONT}`;
    ctx.fillStyle = color;
    ctx.fillText(ellipsize(ctx, n.http ? `${label} · ${n.http}` : label, CARD_W - 28),
      x + 14, y + CARD_H - 16);
    ctx.globalAlpha = 1;
  }

  drawCard(ctx, i, x, y, k) {
    const n = NODES[i];
    ctx.globalAlpha = this.isDim(i) ? 0.3 : 1;
    rr(ctx, x, y, CARD_W, CARD_H, 12);
    ctx.fillStyle = "#fff"; ctx.fill();
    ctx.save();
    rr(ctx, x, y, CARD_W, CARD_H, 12); ctx.clip();
    ctx.fillStyle = n.color || "#7562E8";
    ctx.fillRect(x, y, CARD_W, 4);
    const iy = y + 4;
    const bmp = n.card ? this.store.get(n.card) : null;
    ctx.fillStyle = "#F5F5F5";
    ctx.fillRect(x, iy, CARD_W, 160);
    if (bmp) {
      const bw = bmp.width || bmp.naturalWidth, bh = bmp.height || bmp.naturalHeight;
      const s = Math.max(CARD_W / bw, 160 / bh);
      ctx.beginPath(); ctx.rect(x, iy, CARD_W, 160); ctx.clip();
      ctx.drawImage(bmp, x, iy, bw * s, bh * s);
    } else if (!n.card || this.store.hasFailed(n.card)) {
      ctx.font = `400 11px ${FONT}`;
      ctx.fillStyle = MUTED;
      ctx.textAlign = "center";
      ctx.fillText("Aucune capture", x + CARD_W / 2, iy + 84);
      ctx.textAlign = "left";
    }
    ctx.restore();
    ctx.lineWidth = 1 / k; ctx.strokeStyle = LINE;
    rr(ctx, x, y, CARD_W, CARD_H, 12); ctx.stroke();
    ctx.beginPath(); ctx.moveTo(x, y + 164); ctx.lineTo(x + CARD_W, y + 164); ctx.stroke();
    // titre, URL
    ctx.font = `600 14px ${FONT}`;
    ctx.fillStyle = INK;
    let lines = this.textCache.get(`t${i}`);
    if (!lines) {
      lines = wrapLines(ctx, n.title, CARD_W - 24, 2);
      this.textCache.set(`t${i}`, lines);
    }
    lines.forEach((ln, j) => ctx.fillText(ln, x + 12, y + 185 + j * 18));
    ctx.font = `400 11px ${FONT}`;
    ctx.fillStyle = MUTED;
    let url = this.textCache.get(`u${i}`);
    if (!url) {
      url = ellipsize(ctx, n.url, CARD_W - 24);
      this.textCache.set(`u${i}`, url);
    }
    ctx.fillText(url, x + 12, y + 221);
    // pastilles : statut, niveau, extras
    let px = x + 12;
    const py = y + 228;
    const [label, color, bg] = statusInfo(n.status);
    ctx.font = `500 11px ${FONT}`;
    const text = n.http ? `${label} · ${n.http}` : label;
    const sw = ctx.measureText(text).width + 26;
    px = this.pill(ctx, px, py, sw, bg, null, color, text, color) + 6;
    const lvl = `Niveau ${n.depth}`;
    const lw = ctx.measureText(lvl).width + 16;
    if (px + lw < x + CARD_W - 8) {
      px = this.pill(ctx, px, py, lw, "#F4F3FF", "#D9D6FE", "#7F56D9", lvl, null) + 6;
    }
    const extras = [];
    if (isMasked(n.url)) extras.push("URL masquée");
    if (n.forms && n.forms.length) extras.push(`Formulaire ×${n.forms.length}`);
    if (n.chain && n.chain.length > 1) extras.push("Redirigée");
    for (const ex of extras) {
      const ew = ctx.measureText(ex).width + 16;
      if (px + ew > x + CARD_W - 8) break;
      px = this.pill(ctx, px, py, ew, "#F5F5F5", LINE, "#535862", ex, null) + 6;
    }
    ctx.globalAlpha = 1;
  }

  /* pastille : retourne le x de fin */
  pill(ctx, x, y, w, bg, border, fg, text, dot) {
    rr(ctx, x, y, w, 20, 10);
    ctx.fillStyle = bg; ctx.fill();
    if (border) { ctx.lineWidth = 1; ctx.strokeStyle = border; ctx.stroke(); }
    let tx = x + 8;
    if (dot) {
      ctx.fillStyle = dot;
      ctx.beginPath(); ctx.arc(x + 11, y + 10, 3, 0, Math.PI * 2); ctx.fill();
      tx = x + 19;
    }
    ctx.fillStyle = fg;
    ctx.fillText(text, tx, y + 14);
    return x + w;
  }

  drawFocus(ctx, view, k) {
    const c = this.cfg;
    // liens de la page sélectionnée / survolée, au-dessus des cartes
    const items = this.focusLinks();
    if (items.length) {
      const byKey = new Map();
      for (const it of items) {
        if (!byKey.has(it[2])) byKey.set(it[2], []);
        byKey.get(it[2]).push(it);
      }
      for (const [key, list] of byKey) {
        const layer = LAYER[key];
        ctx.beginPath();
        let n = 0;
        for (const it of list) if (this.addSegment(ctx, it[0], it[1], view, k > 0.35, k)) n++;
        if (n) {
          this.strokeBatch(ctx, layer, layer.color, 1, k, 2);
          this.stats.edges += n;
        }
      }
      // exits touchées par ces liens : déjà dessinées (exitActive)
    }
    // arbre de la page sélectionnée
    const sel = c.selected;
    if (sel >= 0 && this.layout.vis[sel] && c.layers.tree) {
      const L = this.layout;
      ctx.beginPath();
      const seg = (p, v) => {
        const x1 = this.cur.x[p] + CARD_W / 2, y1 = this.cur.y[p] + CARD_H;
        const x2 = this.cur.x[v] + CARD_W / 2, y2 = this.cur.y[v];
        const my = Math.max(y1 + 8, y2 - 18);
        ctx.moveTo(x1, y1); ctx.lineTo(x1, my); ctx.lineTo(x2, my); ctx.lineTo(x2, y2);
      };
      if (L.vparent[sel] >= 0) seg(L.vparent[sel], sel);
      for (const v of L.visList) if (L.vparent[v] === sel) seg(sel, v);
      ctx.strokeStyle = "#7F56D9";
      ctx.lineWidth = 2 / k;
      ctx.setLineDash([]);
      ctx.stroke();
    }
    const cx = this.cur.x, cy = this.cur.y;
    if (c.hasQuery) {
      ctx.beginPath();
      for (const i of c.matches) {
        if (!this.layout.vis[i]) continue;
        const x = cx[i], y = cy[i];
        if (x > view.x1 || y > view.y1 || x + CARD_W < view.x0 || y + CARD_H < view.y0) continue;
        rr(ctx, x - 3 / k, y - 3 / k, CARD_W + 6 / k, CARD_H + 6 / k, 14);
      }
      ctx.lineWidth = 3 / k; ctx.strokeStyle = "#F79009"; ctx.stroke();
    }
    if (this.hover >= 0 && this.hover < N && this.hover !== sel && this.layout.vis[this.hover]) {
      this.nodeOutline(ctx, this.hover, cx[this.hover], cy[this.hover], k, "#7F56D9", 2, 2);
    }
    if (sel >= 0 && this.layout.vis[sel]) {
      this.nodeOutline(ctx, sel, cx[sel], cy[sel], k, INK, 2.5, 3);
    }
    ctx.setLineDash([]);
  }

  drawOverlays(ctx) {
    // info-bulle à bas niveau de détail (titre de la page survolée)
    const h = this.hover;
    if (this.lod >= 2 || h < 0 || !this.pointer) return;
    const dpr = this.dpr;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    const text = h < N ? NODES[h].title : EXITS[h - N].host;
    ctx.font = `500 13px ${FONT}`;
    const w = Math.min(320, ctx.measureText(text).width + 20);
    let tx = this.pointer[0] + 14, ty = this.pointer[1] + 18;
    if (tx + w > this.W - 8) tx = this.pointer[0] - w - 14;
    if (ty + 30 > this.H - 8) ty = this.pointer[1] - 40;
    rr(ctx, tx, ty, w, 28, 8);
    ctx.fillStyle = INK; ctx.fill();
    ctx.fillStyle = "#fff";
    ctx.fillText(ellipsize(ctx, text, w - 20), tx + 10, ty + 18);
  }

  /* ---------- images ---------- */
  requestImages(visible, lod, view) {
    if (lod < 2) { this.store.want([]); return; }
    const mx = (view.x0 + view.x1) / 2, my = (view.y0 + view.y1) / 2;
    const cx = this.cur.x, cy = this.cur.y;
    const wanted = [];
    for (const i of visible) {
      if (!NODES[i].card) continue;
      const dx = cx[i] + CARD_W / 2 - mx, dy = cy[i] + CARD_H / 2 - my;
      wanted.push([dx * dx + dy * dy, NODES[i].card]);
    }
    wanted.sort((a, b) => a[0] - b[0]);
    this.store.want(wanted.slice(0, 90).map(w => w[1]));
  }

  /* ---------- mini-carte ---------- */
  buildMiniLayer() {
    const m = this.mini;
    if (!m || !this.layout || !m.width) { this.miniMap = null; return; }
    const b = this.layout.bounds;
    const pad = 6 * this.dpr;
    const s = Math.min((m.width - 2 * pad) / b.w, (m.height - 2 * pad) / b.h);
    const ox = (m.width - b.w * s) / 2, oy = (m.height - b.h * s) / 2;
    const off = document.createElement("canvas");
    off.width = m.width; off.height = m.height;
    const g = off.getContext("2d");
    const L = this.layout;
    for (const i of L.visList) {
      g.fillStyle = NODES[i].color || "#7562E8";
      g.fillRect(ox + (L.x[i] - b.x) * s, oy + (L.y[i] - b.y) * s,
        Math.max(2, CARD_W * s), Math.max(2, CARD_H * s));
    }
    this.miniLayer = off;
    const d = this.dpr;
    // paramètres en pixels CSS pour la conversion souris -> monde
    this.miniMap = {
      s: s / d, bx: b.x, by: b.y, ox: ox / d, oy: oy / d, rawS: s, rawOx: ox, rawOy: oy
    };
  }

  drawMini() {
    const m = this.mini, g = this.mctx, mm = this.miniMap;
    if (!m || !g || !this.miniLayer || !mm) return;
    g.setTransform(1, 0, 0, 1, 0, 0);
    g.clearRect(0, 0, m.width, m.height);
    g.drawImage(this.miniLayer, 0, 0);
    const { k, x, y } = this.t;
    const wx = -x / k, wy = -y / k, ww = this.W / k, wh = this.H / k;
    const rx = mm.rawOx + (wx - mm.bx) * mm.rawS, ry = mm.rawOy + (wy - mm.by) * mm.rawS;
    g.fillStyle = "rgba(127,86,217,0.10)";
    g.strokeStyle = "#7F56D9";
    g.lineWidth = this.dpr;
    g.fillRect(rx, ry, ww * mm.rawS, wh * mm.rawS);
    g.strokeRect(rx, ry, ww * mm.rawS, wh * mm.rawS);
  }

  /* ---------- export / tests ---------- */
  positions() {
    const L = this.layout;
    const out = [];
    for (const i of L.visList) out.push({ index: i, type: "page", x: Math.round(L.x[i]), y: Math.round(L.y[i]) });
    for (let e = 0; e < EXITS.length; e++) {
      if (this.exitActive[e]) {
        out.push({ index: N + e, type: "exit", x: Math.round(L.x[N + e]), y: Math.round(L.y[N + e]) });
      }
    }
    return out;
  }

  goToWorld(wx, wy, k) {
    this.setTransform({ k, x: this.W / 2 - wx * k, y: this.H / 2 - wy * k }, 0);
  }

  debugState(boxes) {
    const L = this.layout;
    const out = {
      k: this.t.k, x: this.t.x, y: this.t.y, width: this.W, height: this.H,
      dpr: this.dpr, lod: this.lod, mode: this.cfg.mode,
      L: this.cfg.L, H: this.cfg.H, levels: [...this.cfg.levels].sort((a, b) => a - b),
      layers: { ...this.cfg.layers }, selected: this.cfg.selected, hover: this.hover,
      visibleNodes: L ? L.visList.length : 0, limited: this.status.limited,
      linksTotal: this.status.total, linksState: links.state,
      exits: this.stats.exits, frames: this.frames, animating: !!this.anim,
      loading: this.store.inflight.size, queued: this.store.queue.length,
      lastFrameMs: this.lastMs || 0
    };
    if (boxes && L) {
      out.boxes = {};
      for (const i of L.visList) out.boxes[i] = [L.x[i], L.y[i], CARD_W, CARD_H];
      for (let e = 0; e < EXITS.length; e++) {
        if (this.exitActive[e]) out.boxes[N + e] = [L.x[N + e], L.y[N + e], EXIT_W, EXIT_H];
      }
    }
    return out;
  }

  nodeBox(i) {
    const L = this.layout;
    if (!L || i < 0 || i >= N + EXITS.length) return null;
    return { x: L.x[i], y: L.y[i], w: i >= N ? EXIT_W : CARD_W, h: i >= N ? EXIT_H : CARD_H };
  }
}

const PROBLEMSET = new Set(["error", "capture_error", "degraded", "blocked"]);
