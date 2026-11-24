/* Modèle de données (assets/data.js) et chargement paresseux de links.js. */
import { safeExcel } from "./util.js";

export const DATA = window.__WEB_MAP__ || {};
export const META = DATA.meta || {};
export const NODES = DATA.nodes || [];
export const EXITS = DATA.exits || [];
export const N = NODES.length;
export const EDGES = Int32Array.from(DATA.edges || []);
export const EDGE_ITEMS = DATA.edge_items || {};
export const GROUPS = Math.floor(EDGES.length / 5);
export const ROOT = Number.isInteger(META.root) ? META.root : -1;
export const COUNTS = META.counts || {};
export const EXCEL = safeExcel(META.excel);

export const PARENT = new Int32Array(N);
export const BRANCH = new Int32Array(N);
export const DEPTH = new Int32Array(N);
export const CHILDREN = Array.from({ length: N }, () => []);
for (let i = 0; i < N; i++) {
  const n = NODES[i];
  PARENT[i] = Number.isInteger(n.parent) && n.parent >= 0 && n.parent < N
    && n.parent !== i ? n.parent : -1;
  BRANCH[i] = Number.isInteger(n.branch) ? n.branch : -1;
  DEPTH[i] = Math.max(0, n.depth | 0);
  n._t = `${n.title} ${n.url}`.toLowerCase();
}
for (let i = 0; i < N; i++) if (PARENT[i] >= 0) CHILDREN[PARENT[i]].push(i);

/* ordre de l'arbre (préordre) : racine, puis forêts orphelines, sans cycle */
export const ORDER = new Int32Array(N).fill(-1);
{
  let next = 0;
  const seeds = [];
  if (ROOT >= 0 && ROOT < N) seeds.push(ROOT);
  for (let i = 0; i < N; i++) if (PARENT[i] < 0) seeds.push(i);
  for (let i = 0; i < N; i++) seeds.push(i);
  for (const seed of seeds) {
    if (ORDER[seed] >= 0) continue;
    const stack = [seed];
    while (stack.length) {
      const v = stack.pop();
      if (ORDER[v] >= 0) continue;
      ORDER[v] = next++;
      const ch = CHILDREN[v];
      for (let k = ch.length - 1; k >= 0; k--) stack.push(ch[k]);
    }
  }
}

export const MAX_LEVEL = NODES.reduce((m, n) => Math.max(m, n.depth | 0), 0);
export const LEVELS = N ? Array.from({ length: MAX_LEVEL + 1 }, (_, i) => i) : [];
export const LEVEL_COUNT = LEVELS.map(lv => NODES.reduce((c, n) => c + ((n.depth | 0) === lv), 0));

/* arêtes légères (redirections, formulaires, externes, nouvelle fenêtre) */
export const OUT_GROUPS = new Map();
export const IN_GROUPS = new Map();
for (let g = 0; g < GROUPS; g++) {
  const s = EDGES[g * 5], t = EDGES[g * 5 + 1];
  if (!OUT_GROUPS.has(s)) OUT_GROUPS.set(s, []);
  OUT_GROUPS.get(s).push(g);
  if (t < N) {
    if (!IN_GROUPS.has(t)) IN_GROUPS.set(t, []);
    IN_GROUPS.get(t).push(g);
  }
}

/* liens transversaux : chargés à la première activation d'une couche */
export const links = {
  state: "idle", // idle | loading | ready | error
  cross: null,   // Int32Array [s, t, flags, ...]
  _adj: null,
  _waiters: []
};

export function loadLinks() {
  if (links.state === "ready") return Promise.resolve(links);
  return new Promise((resolve, reject) => {
    links._waiters.push({ resolve, reject });
    if (links.state === "loading") return;
    links.state = "loading";
    const finish = ok => {
      const waiters = links._waiters.splice(0);
      for (const w of waiters) ok ? w.resolve(links) : w.reject(new Error("links"));
      links.onChange && links.onChange();
    };
    const src = typeof META.links_file === "string" && META.links_file
      && !/^[a-z]+:|^\/|\.\./i.test(META.links_file)
      ? META.links_file : "assets/links.js";
    const el = document.createElement("script");
    el.src = src;
    el.async = true;
    el.onload = () => {
      const raw = window.__WEB_MAP_LINKS__;
      links.cross = Int32Array.from((raw && raw.cross) || []);
      try { delete window.__WEB_MAP_LINKS__; } catch (_) { window.__WEB_MAP_LINKS__ = null; }
      links.state = "ready";
      el.remove();
      finish(true);
    };
    el.onerror = () => {
      links.state = "error";
      el.remove();
      finish(false);
    };
    document.head.appendChild(el);
  });
}

/* adjacence (CSR) des liens transversaux : indices de liens par source / cible */
export function adjacency() {
  if (links._adj || !links.cross) return links._adj;
  const c = links.cross;
  const m = Math.floor(c.length / 3);
  const outStart = new Int32Array(N + 1), inStart = new Int32Array(N + 1);
  for (let i = 0; i < m; i++) {
    const s = c[i * 3], t = c[i * 3 + 1];
    if (s < N && t < N) { outStart[s + 1]++; inStart[t + 1]++; }
  }
  for (let i = 0; i < N; i++) { outStart[i + 1] += outStart[i]; inStart[i + 1] += inStart[i]; }
  const outList = new Int32Array(outStart[N]), inList = new Int32Array(inStart[N]);
  const oc = outStart.slice(0, N), ic = inStart.slice(0, N);
  for (let i = 0; i < m; i++) {
    const s = c[i * 3], t = c[i * 3 + 1];
    if (s < N && t < N) { outList[oc[s]++] = i; inList[ic[t]++] = i; }
  }
  links._adj = { outStart, outList, inStart, inList, m };
  return links._adj;
}
