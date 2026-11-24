import React, {
  memo, useCallback, useEffect, useMemo, useRef, useState
} from "react";
import { createRoot } from "react-dom/client";
import "./webmap.css";
import {
  META, NODES, EXITS, N, EDGES, EDGE_ITEMS, COUNTS, EXCEL, LEVELS, LEVEL_COUNT,
  CHILDREN, PARENT, OUT_GROUPS, IN_GROUPS, ROOT, links, loadLinks, adjacency
} from "./webmap/model.js";
import { MapEngine, LAYERS } from "./webmap/engine.js";
import {
  statusInfo, PROBLEMS, VIA, safeHref, isMasked, fmt, storeGet, storeSet
} from "./webmap/util.js";

const KIND = [
  "lien (arborescence)", "lien transversal", "redirection", "formulaire",
  "lien externe", "nouvelle fenêtre"
];
const STORE_KEY = `webmap:v2:${META.site || "site"}:layout`;

/* ---------- briques communes ---------- */
function Chip({ status, http }) {
  const [label, color, bg] = statusInfo(status);
  return <span className="chip" style={{ color, background: bg }}>
    <i className="dot" style={{ background: color }} aria-hidden="true" />
    {label}{http ? ` · ${http}` : ""}
  </span>;
}

function MaskNote({ url }) {
  return isMasked(url)
    ? <small className="masked"> · URL partiellement masquée</small> : null;
}

function Ext({ url, children }) {
  const href = isMasked(url) ? null : safeHref(url);
  if (href) {
    return <a href={href} target="_blank" rel="noopener noreferrer">
      {children || url}
    </a>;
  }
  return <span>{isMasked(url) ? url : (children || url)}<MaskNote url={url} /></span>;
}

function Thumb({ src, cls }) {
  const [bad, setBad] = useState(false);
  if (!src || bad) return <div className="noimg">Aucune capture</div>;
  return <img className={cls} src={src} alt="" loading="lazy"
    decoding="async" onError={() => setBad(true)} />;
}

const tilesOf = n => {
  if (n.tiles && n.tiles.length) return n.tiles;
  const single = n.preview || n.card;
  return single ? [{ src: single, w: n.preview ? 480 : 260, h: null }] : [];
};
const viewable = n => tilesOf(n).length > 0;

function download(payload) {
  const blob = new Blob([JSON.stringify(payload, null, 2)], { type: "application/json" });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = "web_map_positions.json";
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

/* ---------- carte ---------- */
function MapPanel({ engineRef, cfg, focus, linksTick, onSelect, status, loadingLinks }) {
  const canvasRef = useRef(null);
  const miniRef = useRef(null);
  const [limited, setLimited] = useState(status);
  const cfgRef = useRef(cfg);
  cfgRef.current = cfg;
  const selectRef = useRef(onSelect);
  selectRef.current = onSelect;

  useEffect(() => {
    const engine = new MapEngine({
      canvas: canvasRef.current, mini: miniRef.current,
      onSelect: i => selectRef.current(i, false),
      onStatus: s => setLimited(s)
    });
    engineRef.current = engine;
    engine.setConfig(cfgRef.current);
    return () => { engine.destroy(); engineRef.current = null; };
  }, []);

  useEffect(() => { engineRef.current && engineRef.current.setConfig(cfg); }, [cfg]);
  useEffect(() => { engineRef.current && engineRef.current.linksChanged(); }, [linksTick]);
  useEffect(() => {
    if (focus && focus.i >= 0 && engineRef.current) {
      engineRef.current.focusNode(focus.i, focus.instant ? 0 : 350);
    }
  }, [focus && focus.tick]);

  const e = () => engineRef.current;
  return <div className="canvas">
    <canvas ref={canvasRef} className="mapcanvas" role="img"
      aria-label="Carte du site" />
    <div className="toolbar">
      <button className="tbtn" aria-label="Zoom arrière" title="Zoom arrière"
        onClick={() => e() && e().zoomBy(1 / 1.5)}>−</button>
      <button className="tbtn" aria-label="Zoom avant" title="Zoom avant"
        onClick={() => e() && e().zoomBy(1.5)}>+</button>
      <button className="tbtn wide" title="Zoom lisible centré sur l'accueil"
        onClick={() => e() && e().readable(300)}>Vue lisible</button>
      <button className="tbtn wide" title="Afficher toute la carte"
        onClick={() => e() && e().fit(300)}>Tout voir</button>
    </div>
    <div className="notes" aria-live="polite">
      {loadingLinks && <div className="banner">Chargement des liens…</div>}
      {limited.limited && <div className="banner warn" data-banner="limited">
        {fmt(limited.total)} liens : sélectionnez une page pour voir les siens
      </div>}
      {links.state === "error" && <div className="banner warn">
        Liens indisponibles (assets/links.js introuvable).
      </div>}
    </div>
    <canvas ref={miniRef} className="minimap" aria-label="Mini-carte" />
  </div>;
}

/* ---------- inspecteur ---------- */
function relations(i) {
  const out = [], inc = [];
  const seenOut = new Set(), seenIn = new Set();
  const addOut = (o, kind, menu) => {
    const key = `${o}:${kind}`;
    if (!seenOut.has(key)) { seenOut.add(key); out.push({ i: o, kind, menu }); }
  };
  const addIn = (o, kind, menu) => {
    const key = `${o}:${kind}`;
    if (!seenIn.has(key)) { seenIn.add(key); inc.push({ i: o, kind, menu }); }
  };
  for (const c of CHILDREN[i]) addOut(c, 0, false);
  if (PARENT[i] >= 0) addIn(PARENT[i], 0, false);
  const exits = [];
  for (const g of OUT_GROUPS.get(i) || []) {
    const t = EDGES[g * 5 + 1];
    if (t >= N) exits.push(g); else addOut(t, EDGES[g * 5 + 2], false);
  }
  for (const g of IN_GROUPS.get(i) || []) addIn(EDGES[g * 5], EDGES[g * 5 + 2], false);
  if (links.cross) {
    const adj = adjacency(), c = links.cross;
    for (let j = adj.outStart[i]; j < adj.outStart[i + 1]; j++) {
      const l = adj.outList[j];
      addOut(c[l * 3 + 1], 1, !!(c[l * 3 + 2] & 1));
    }
    for (let j = adj.inStart[i]; j < adj.inStart[i + 1]; j++) {
      const l = adj.inList[j];
      addIn(c[l * 3], 1, !!(c[l * 3 + 2] & 1));
    }
  }
  return { out, inc, exits };
}

function Inspector({ index, onSelect, onOpenImage, linksTick, onLoadLinks }) {
  const n = index >= 0 ? NODES[index] : null;
  const rel = useMemo(() => (n ? relations(index) : null), [index, linksTick]);
  if (!n) {
    return <p className="notice">
      Cliquez sur une page de la carte pour afficher son détail.
    </p>;
  }
  const LIMIT = 80;
  const item = (o, key) => <li key={key}>
    <button className="linkbtn" onClick={() => onSelect(o.i, true)}>
      {NODES[o.i].title}
    </button>
    <span className="muted"> · {KIND[o.kind]}{o.menu ? " (menu)" : ""}</span>
  </li>;
  const img = n.preview || n.card;
  return <div className="insp">
    <h2 className="sec">Page sélectionnée</h2>
    {img
      ? <img className="insp-img" src={img} alt={`Capture : ${n.title}`}
          tabIndex={0} title="Agrandir" decoding="async"
          onClick={() => viewable(n) && onOpenImage(index)}
          onKeyDown={e => { if (e.key === "Enter" && viewable(n)) onOpenImage(index); }} />
      : <div className="noimg" style={{ height: 90 }}>Aucune capture</div>}
    <h3>{n.title}</h3>
    <p className="urlline"><span className="muted">{n.url}<MaskNote url={n.url} /></span></p>
    <p>{isMasked(n.url)
      ? <span className="muted">Ouverture indisponible</span>
      : <Ext url={n.url}>Ouvrir la page ↗</Ext>}</p>
    <div className="chips">
      <Chip status={n.status} http={n.http} />
      <span className="badge brand">Niveau {n.depth}</span>
    </div>
    <h4 className="sec">Détails</h4>
    <dl className="kv">
      <dt>Statut</dt>
      <dd>{statusInfo(n.status)[0]}{n.http ? ` (HTTP ${n.http})` : ""}</dd>
      <dt>Niveau</dt><dd>{n.depth}</dd>
      <dt>Découverte</dt>
      <dd>{n.via.length ? n.via.map(v => VIA[v] || v).join(", ") : "—"}</dd>
    </dl>
    {n.error && <pre className="err">{n.error}</pre>}
    {n.chain.length > 0 && <>
      <h4 className="sec">Chaîne de redirection</h4>
      <ol className="chain">
        {n.chain.map((h, i) => <li key={i}>
          <span className="muted">{h.status == null ? "non suivie" : h.status}</span>{" "}
          <Ext url={h.url} />
        </li>)}
      </ol>
    </>}
    {n.forms.length > 0 && <>
      <h4 className="sec">Formulaires ({n.forms.length})</h4>
      <ul>{n.forms.map((f, i) => <li key={i}>
        <b>{f.method}</b> · {f.field_count} champ(s) · mot de passe :{" "}
        {f.has_password ? "oui" : "non"}<br />
        <span className="muted">{f.action}<MaskNote url={f.action} /></span>
      </li>)}</ul>
    </>}
    {rel.exits.length > 0 && <>
      <h4 className="sec">Sorties</h4>
      <ul>{rel.exits.map(g => {
        const t = EDGES[g * 5 + 1], cnt = EDGES[g * 5 + 4];
        const items = EDGE_ITEMS[String(g)] || [];
        return <li key={g}>
          <b>{KIND[EDGES[g * 5 + 2]]}</b> → {EXITS[t - N].host}
          {cnt > 1 ? ` (×${cnt})` : ""}
          {items.slice(0, 3).map((it, j) => <div key={j}>
            <Ext url={it.u} /> {it.l && <span className="muted">· {it.l}</span>}
          </div>)}
        </li>;
      })}</ul>
    </>}
    {links.state !== "ready" && <p>
      <button className="btn small" onClick={onLoadLinks}
        disabled={links.state === "loading"}>
        {links.state === "loading" ? "Chargement des liens…" : "Charger les liens"}
      </button>
      <span className="muted"> liens transversaux non chargés</span>
    </p>}
    <h4 className="sec">Liens sortants <span className="count-pill">{rel.out.length}</span></h4>
    <ul>{rel.out.slice(0, LIMIT).map(o => item(o, `${o.i}:${o.kind}`))}</ul>
    {rel.out.length > LIMIT && <p className="muted">… +{rel.out.length - LIMIT}</p>}
    <h4 className="sec">Liens entrants <span className="count-pill">{rel.inc.length}</span></h4>
    <ul>{rel.inc.slice(0, LIMIT).map(o => item(o, `${o.i}:${o.kind}`))}</ul>
    {rel.inc.length > LIMIT && <p className="muted">… +{rel.inc.length - LIMIT}</p>}
  </div>;
}

/* ---------- visionneuse (pile de tranches, chargement paresseux) ---------- */
function Tile({ tile, width, root }) {
  const ref = useRef(null);
  const h = tile.h ? Math.round(tile.h * width / tile.w) : null;
  useEffect(() => {
    const el = ref.current;
    if (!el || !tile.h) { if (el) el.src = tile.src; return undefined; }
    const io = new IntersectionObserver(entries => {
      for (const en of entries) {
        if (en.isIntersecting) {
          if (el.getAttribute("src") !== tile.src) el.src = tile.src;
        } else if (el.hasAttribute("src")) el.removeAttribute("src");
      }
    }, { root: root.current, rootMargin: "1400px 0px" });
    io.observe(el);
    return () => { io.disconnect(); el.removeAttribute("src"); };
  }, [tile.src, tile.h, root]);
  return <img ref={ref} className="tile" alt="" decoding="async"
    style={{ width, height: h || undefined }} />;
}

function Viewer({ list, index, setIndex, onClose }) {
  const item = NODES[list[index]];
  const scroll = useRef(null);
  const [vw, setVw] = useState(window.innerWidth);
  useEffect(() => {
    const onResize = () => setVw(window.innerWidth);
    window.addEventListener("resize", onResize);
    return () => window.removeEventListener("resize", onResize);
  }, []);
  useEffect(() => {
    const onKey = e => {
      if (e.key === "Escape") onClose();
      else if (e.key === "ArrowLeft") setIndex(i => Math.max(0, i - 1));
      else if (e.key === "ArrowRight") setIndex(i => Math.min(list.length - 1, i + 1));
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [list.length, onClose, setIndex]);
  useEffect(() => { if (scroll.current) scroll.current.scrollTop = 0; }, [index]);
  if (!item) return null;
  const tiles = tilesOf(item);
  const fit = Math.max(200, Math.min(1400, vw - 48));
  const width = Math.min(fit, tiles[0].w);
  return <div className="overlay" role="dialog" aria-modal="true" aria-label="Visionneuse">
    <div className="bar">
      <button className="btn" onClick={() => setIndex(i => Math.max(0, i - 1))}
        disabled={index === 0} aria-label="Précédent">←</button>
      <button className="btn"
        onClick={() => setIndex(i => Math.min(list.length - 1, i + 1))}
        disabled={index >= list.length - 1} aria-label="Suivant">→</button>
      <span className="grow"><b>{item.title}</b>{" "}
        <span className="muted">{item.url}<MaskNote url={item.url} /></span></span>
      <span className="count">{index + 1} / {list.length}</span>
      <button className="btn" onClick={onClose}>Fermer (Échap)</button>
    </div>
    <div className="scroll" ref={scroll}>
      <div className="stack" style={{ width }}>
        {tiles.map(t => <Tile key={`${item.id}:${t.src}`} tile={t} width={width} root={scroll} />)}
      </div>
    </div>
  </div>;
}

/* ---------- galerie virtualisée ---------- */
const G_MIN = 280, G_GAP = 16, G_PAD = 24, G_ROW = 336;

function Gallery({ items, onOpen, onShow }) {
  const box = useRef(null);
  const [view, setView] = useState({ w: 1000, h: 600, top: 0 });
  useEffect(() => {
    const el = box.current;
    const measure = () => setView(v => ({ ...v, w: el.clientWidth, h: el.clientHeight }));
    measure();
    const ro = new ResizeObserver(measure);
    ro.observe(el);
    return () => ro.disconnect();
  }, []);
  const raf = useRef(0);
  const onScroll = () => {
    if (raf.current) return;
    raf.current = requestAnimationFrame(() => {
      raf.current = 0;
      setView(v => ({ ...v, top: box.current.scrollTop }));
    });
  };
  useEffect(() => { if (box.current) box.current.scrollTop = 0; }, [items]);
  const inner = Math.max(G_MIN, view.w - 2 * G_PAD);
  const cols = Math.max(1, Math.floor((inner + G_GAP) / (G_MIN + G_GAP)));
  const cw = (inner - (cols - 1) * G_GAP) / cols;
  const rows = Math.ceil(items.length / cols);
  const total = rows ? rows * (G_ROW + G_GAP) - G_GAP + 2 * G_PAD : 0;
  const first = Math.max(0, Math.floor((view.top - G_PAD) / (G_ROW + G_GAP)) - 1);
  const last = Math.min(rows - 1, Math.floor((view.top + view.h - G_PAD) / (G_ROW + G_GAP)) + 1);
  const cards = [];
  for (let r = first; r <= last; r++) {
    for (let c = 0; c < cols; c++) {
      const pos = r * cols + c;
      if (pos >= items.length) break;
      const idx = items[pos];
      const n = NODES[idx];
      cards.push(<article className="gcard" key={idx} data-index={idx} style={{
        left: G_PAD + c * (cw + G_GAP), top: G_PAD + r * (G_ROW + G_GAP),
        width: cw, height: G_ROW
      }}>
        <button className="gimg" onClick={() => viewable(n) && onOpen(idx)}
          aria-label={`Agrandir : ${n.title}`} disabled={!viewable(n)}>
          <Thumb src={n.card || n.preview} />
        </button>
        <div className="body">
          <div className="chips">
            <Chip status={n.status} http={n.http} />
            <span className="badge brand">Niveau {n.depth}</span>
          </div>
          <h2>{n.title}</h2>
          <p className="muted url">{n.url}<MaskNote url={n.url} /></p>
          <div className="actions">
            <button className="act" disabled={!viewable(n)}
              onClick={() => viewable(n) && onOpen(idx)}>Ouvrir l'image</button>
            {isMasked(n.url)
              ? <span className="act off">Ouverture indisponible</span>
              : <Ext url={n.url}><span className="act">Ouvrir la page ↗</span></Ext>}
            <button className="act" onClick={() => onShow(idx)}>Voir sur la carte</button>
          </div>
        </div>
      </article>);
    }
  }
  return <div className="gallery" ref={box} onScroll={onScroll}>
    {items.length === 0
      ? <div className="empty">Aucune page ne correspond.</div>
      : <div className="gspace" style={{ height: total }}>{cards}</div>}
  </div>;
}

/* ---------- application ---------- */
function loadLayoutPrefs() {
  try {
    const p = JSON.parse(storeGet(STORE_KEY) || "{}");
    const num = v => (Number.isInteger(v) && v >= 1 && v <= 30 ? v : 0);
    return {
      mode: p.mode === "tree" ? "tree" : "clusters", L: num(p.L), H: num(p.H)
    };
  } catch (_) { return { mode: "clusters", L: 0, H: 0 }; }
}

const parseDim = s => {
  const v = parseInt(s, 10);
  return Number.isFinite(v) ? Math.max(1, Math.min(30, v)) : 0;
};

function App() {
  const prefs = useMemo(loadLayoutPrefs, []);
  const [tab, setTab] = useState("map");
  const [query, setQuery] = useState("");
  const [statusKey, setStatusKey] = useState("all");
  const [levels, setLevels] = useState(() => new Set(LEVELS));
  const [layers, setLayers] = useState({
    tree: true, cross: false, redirect: false, form: false,
    external: false, new_window: false
  });
  const [showMenu, setShowMenu] = useState(false);
  const [showHidden, setShowHidden] = useState(false);
  const [mode, setMode] = useState(prefs.mode);
  const [lText, setLText] = useState(prefs.L ? String(prefs.L) : "");
  const [hText, setHText] = useState(prefs.H ? String(prefs.H) : "");
  const [selected, setSelected] = useState(-1);
  const [focus, setFocus] = useState(null);
  const [viewer, setViewer] = useState(null);
  const [linksTick, setLinksTick] = useState(0);
  const [status] = useState({ limited: false, total: 0 });
  const engineRef = useRef(null);
  const cursor = useRef(0);
  useEffect(() => {
    const e = () => engineRef.current;
    window.__webmapDebug = {
      decoded: () => (e() ? e().store.size() : 0),
      drawnNodes: () => (e() ? e().stats.nodes : 0),
      drawnEdges: () => (e() ? e().stats.edges : 0),
      layoutBounds: () => (e() && e().layout ? { ...e().layout.bounds } : null),
      state: boxes => (e() ? e().debugState(boxes) : null),
      nodeBox: i => (e() ? e().nodeBox(i) : null),
      goTo: (x, y, k) => e() && e().goToWorld(x, y, k)
    };
  }, []);
  const L = parseDim(lText), H = parseDim(hText);

  useEffect(() => {
    storeSet(STORE_KEY, JSON.stringify({ mode, L, H }));
  }, [mode, L, H]);

  // liens transversaux : chargés à la première activation d'une couche concernée
  useEffect(() => {
    links.onChange = () => setLinksTick(t => t + 1);
    return () => { links.onChange = null; };
  }, []);
  const needLinks = layers.cross || layers.new_window;
  useEffect(() => {
    if (needLinks && links.state === "idle") {
      loadLinks().catch(() => { /* état « error » affiché */ });
      setLinksTick(t => t + 1);
    }
  }, [needLinks]);
  const onLoadLinks = useCallback(() => {
    loadLinks().catch(() => { /* état « error » affiché */ });
    setLinksTick(t => t + 1);
  }, []);

  const q = query.trim().toLowerCase();
  const matches = useMemo(() => {
    const s = new Set();
    if (q) for (let i = 0; i < N; i++) if (NODES[i]._t.includes(q)) s.add(i);
    return s;
  }, [q]);
  const statusOkArr = useMemo(() => {
    const a = new Uint8Array(N);
    for (let i = 0; i < N; i++) {
      const n = NODES[i];
      a[i] = statusKey === "all" ? 1
        : statusKey === "problems" ? +PROBLEMS.has(n.status)
        : statusKey === "captures" ? +!!(n.card || n.preview)
        : +(n.status === statusKey);
    }
    return a;
  }, [statusKey]);
  const present = useMemo(() => [...new Set(NODES.map(n => n.status))].sort(), []);

  const jump = useCallback((i, instant) =>
    setFocus(f => ({ i, tick: (f ? f.tick : 0) + 1, instant: !!instant })), []);

  const select = useCallback((i, center) => {
    setSelected(i);
    if (i >= 0 && center) {
      // un niveau masqué doit réapparaître pour que la page soit visible
      const d = NODES[i].depth;
      setLevels(prev => prev.has(d) ? prev : new Set(prev).add(d));
      jump(i);
    }
  }, [jump]);

  useEffect(() => {
    cursor.current = 0;
    if (!q || tab !== "map") return undefined;
    let first = -1;
    for (let i = 0; i < N; i++) if (matches.has(i)) { first = i; break; }
    if (first < 0) return undefined;
    const timer = setTimeout(() => {
      const d = NODES[first].depth;
      setLevels(prev => prev.has(d) ? prev : new Set(prev).add(d));
      jump(first);
    }, 300);
    return () => clearTimeout(timer);
  }, [q, tab]);

  const onSearchKey = e => {
    if (e.key !== "Enter" || !matches.size) return;
    const ids = [...matches];
    cursor.current = (cursor.current + 1) % ids.length;
    if (tab === "map") select(ids[cursor.current], true);
  };

  const galleryItems = useMemo(() => {
    const out = [];
    for (let i = 0; i < N; i++) {
      if (NODES[i].analyzed && statusOkArr[i] && (!q || matches.has(i))) out.push(i);
    }
    return out;
  }, [statusOkArr, q, matches]);

  const openFromGallery = idx => {
    const list = galleryItems.filter(i => viewable(NODES[i]));
    setViewer({ list, index: list.indexOf(idx) });
  };
  const openFromInspector = idx => {
    const list = [];
    for (let i = 0; i < N; i++) if (viewable(NODES[i])) list.push(i);
    setViewer({ list, index: list.indexOf(idx) });
  };
  const setViewerIndex = useCallback(fn => setViewer(v => v && ({
    ...v, index: typeof fn === "function" ? fn(v.index) : fn
  })), []);
  const closeViewer = useCallback(() => setViewer(null), []);

  const toggleLevel = lv => setLevels(prev => {
    const next = new Set(prev);
    if (next.has(lv)) next.delete(lv); else next.add(lv);
    return next;
  });
  const allLevels = levels.size === LEVELS.length;

  const searchRef = useRef(null);
  useEffect(() => {
    const onKey = e => {
      if ((e.metaKey || e.ctrlKey) && !e.altKey && e.key.toLowerCase() === "f") {
        e.preventDefault();
        if (searchRef.current) {
          searchRef.current.focus();
          searchRef.current.select();
        }
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);
  const showOnMap = idx => {
    setTab("map");
    setSelected(idx);
    const d = NODES[idx].depth;
    setLevels(prev => prev.has(d) ? prev : new Set(prev).add(d));
    jump(idx, true);
  };

  const statusCount = useMemo(() => {
    const c = { all: N, problems: 0, captures: 0 };
    for (const n of NODES) {
      c[n.status] = (c[n.status] || 0) + 1;
      if (PROBLEMS.has(n.status)) c.problems += 1;
      if (n.card || n.preview) c.captures += 1;
    }
    return c;
  }, []);
  const statusChoices = [
    ["all", "Toutes les pages"], ["problems", "Erreurs + bloquées"],
    ["captures", "Avec capture"],
    ...present.map(s => [s, statusInfo(s)[0]])
  ];
  const mac = /Mac|iPhone|iPad/i.test(navigator.platform || navigator.userAgent || "");
  let host = "";
  try { host = new URL(NODES[ROOT >= 0 ? ROOT : 0].url).host; } catch (_) { host = META.site || ""; }
  const exported = META.generated_at ? `Exporté le ${META.generated_at}` : "";

  const cfg = useMemo(() => ({
    levels, mode, L, H, layers, showMenu, showHidden, selected,
    matches, hasQuery: !!q, statusOk: statusOkArr
  }), [levels, mode, L, H, layers, showMenu, showHidden, selected, matches, q, statusOkArr]);

  const exportPositions = () => {
    const engine = engineRef.current;
    if (!engine) return;
    download({
      schema: 2, site: META.site, root: ROOT, generated_at: META.generated_at,
      mode, L: L || "auto", H: H || "auto",
      levels: [...levels].sort((a, b) => a - b),
      nodes: engine.positions().map(p => ({
        id: p.type === "page" ? NODES[p.index].id : `x${p.index - N}`,
        url: p.type === "page" ? NODES[p.index].url : EXITS[p.index - N].host,
        title: p.type === "page" ? NODES[p.index].title : "",
        type: p.type, x: p.x, y: p.y
      }))
    });
  };

  const hiddenDisabled = !META.link_context || !showMenu;
  return <div className="app">
    <aside className="side left" aria-label="Filtres">
      <div className="brand-row">
        <span className="logo" aria-hidden="true">W</span>
        <span className="brand-name">Web Map</span>
        <span className="vbadge">hors ligne</span>
      </div>
      {tab === "map" && <>
        <h2 className="sec">Niveaux</h2>
        <label className="row">
          <input type="checkbox" className="check" data-level="all" checked={allLevels}
            onChange={() => setLevels(allLevels ? new Set() : new Set(LEVELS))} />
          <span className="grow">Tout</span>
          <span className="count-pill">{N}</span>
        </label>
        {LEVELS.map(lv => <label className="row" key={lv}>
          <input type="checkbox" className="check" data-level={lv}
            checked={levels.has(lv)} onChange={() => toggleLevel(lv)} />
          <span className="grow">Niveau {lv}</span>
          <span className="count-pill">{fmt(LEVEL_COUNT[lv])}</span>
        </label>)}
        <h2 className="sec">Disposition</h2>
        <div className="segmented small" role="radiogroup" aria-label="Mode de disposition">
          <button className="tab" role="radio" data-mode="clusters"
            aria-checked={mode === "clusters"} aria-selected={mode === "clusters"}
            onClick={() => setMode("clusters")}>Clusters</button>
          <button className="tab" role="radio" data-mode="tree"
            aria-checked={mode === "tree"} aria-selected={mode === "tree"}
            onClick={() => setMode("tree")}>Arbre</button>
        </div>
        <label className="field">
          <span className="grow">Cartes par ligne (L)</span>
          <input type="number" min="1" max="30" step="1" id="opt-L"
            aria-label="Cartes par ligne (L)" placeholder="Auto" value={lText}
            onChange={e => setLText(e.target.value)} />
        </label>
        <label className="field">
          <span className="grow">Rangées par bloc (H)</span>
          <input type="number" min="1" max="30" step="1" id="opt-H"
            aria-label="Rangées par bloc (H)" placeholder="Auto" value={hText}
            disabled={mode === "tree"} onChange={e => setHText(e.target.value)} />
        </label>
        <h2 className="sec">Relations</h2>
        {LAYERS.map(l => <label className="row" key={l.key}>
          <input type="checkbox" className="switch" data-layer={l.key}
            checked={!!layers[l.key]}
            onChange={() => setLayers(p => ({ ...p, [l.key]: !p[l.key] }))} />
          <svg className="legend" viewBox="0 0 34 8" aria-hidden="true">
            <line x1="0" y1="4" x2="34" y2="4" stroke={l.color}
              strokeWidth="2.5" strokeDasharray={l.dash.length ? l.dash.join(" ") : undefined} />
          </svg>
          <span className="grow">{l.label}</span>
          <span className="count-pill">{fmt(COUNTS[l.key] || 0)}</span>
        </label>)}
        <label className="row sub">
          <input type="checkbox" className="check" data-option="menu"
            checked={showMenu} onChange={() => setShowMenu(v => !v)} />
          <span className="grow">Afficher les liens de menu</span>
          <span className="count-pill">{fmt(COUNTS.menu || 0)}</span>
        </label>
        <label className={`row sub${hiddenDisabled ? " off" : ""}`}>
          <input type="checkbox" className="check" data-option="menu-hidden"
            checked={showHidden && !hiddenDisabled} disabled={hiddenDisabled}
            onChange={() => setShowHidden(v => !v)} />
          <span className="grow">Inclure les liens de menu masqués (mega menu)</span>
          <span className="count-pill">{fmt(COUNTS.menu_hidden || 0)}</span>
        </label>
        {!META.link_context && <p className="notice tight">
          Nouvelle exploration nécessaire : cette exploration n'a pas enregistré
          la zone ni la visibilité des liens.
        </p>}
      </>}
      <h2 className="sec">Statuts</h2>
      <div role="radiogroup" aria-label="Filtre de statut">
        {statusChoices.map(([key, label]) => <label className="row" key={key}>
          <input type="radio" name="status" className="radio" value={key}
            checked={statusKey === key} onChange={() => setStatusKey(key)} />
          <span className="grow">{label}</span>
          <span className="count-pill">{fmt(statusCount[key] || 0)}</span>
        </label>)}
      </div>
      {tab === "map" && <p className="notice">
        Les destinations externes sont regroupées par domaine et n'apparaissent
        qu'avec une couche externe. Les liens de menu sont masqués par défaut.
      </p>}
    </aside>

    <div className="content">
      <nav className="crumbs" aria-label="Fil d'Ariane">
        <svg viewBox="0 0 20 20" width="16" height="16" fill="none"
          stroke="currentColor" strokeWidth="1.5" strokeLinecap="round"
          strokeLinejoin="round" aria-hidden="true">
          <path d="M3 9.5 10 3l7 6.5M5 8.5V16h10V8.5M8.5 16v-4h3v4" />
        </svg>
        <span className="sepc">›</span><span>Web Map</span>
        {host && <><span className="sepc">›</span>
          <span className="cur">{host}</span></>}
      </nav>
      <header className="top">
        <div className="titles">
          <h1>{META.title || "Web Map"}</h1>
          <p className="sub">{fmt(N)} page(s){exported ? ` · ${exported}` : ""}</p>
        </div>
        <div className="tools">
          <div className="search">
            <svg viewBox="0 0 20 20" width="16" height="16" fill="none"
              stroke="currentColor" strokeWidth="1.5" strokeLinecap="round"
              aria-hidden="true"><circle cx="9" cy="9" r="5.5" />
              <path d="m13.5 13.5 3.5 3.5" /></svg>
            <input type="search" ref={searchRef}
              placeholder="Rechercher (titre, URL)…"
              aria-label="Recherche" value={query}
              onChange={e => setQuery(e.target.value)} onKeyDown={onSearchKey} />
            <kbd>{mac ? "⌘F" : "Ctrl F"}</kbd>
          </div>
          <div className="segmented" role="tablist">
            <button className="tab" role="tab" aria-selected={tab === "map"}
              onClick={() => setTab("map")}>Carte
              <span className="count-pill">{fmt(N)}</span></button>
            <button className="tab" role="tab" aria-selected={tab === "gallery"}
              onClick={() => setTab("gallery")}>Galerie
              <span className="count-pill">{fmt(galleryItems.length)}</span></button>
          </div>
          {tab === "map" && <button className="btn"
            onClick={exportPositions}>Exporter les positions</button>}
          {EXCEL && <a className="btn" href={EXCEL} download>Exporter en Excel</a>}
        </div>
        <span className="count" aria-live="polite">
          {q ? `${matches.size} résultat(s)` : ""}
        </span>
      </header>

      {tab === "map" ? <div className="main">
        <MapPanel engineRef={engineRef} cfg={cfg} focus={focus}
          linksTick={linksTick} onSelect={select} status={status}
          loadingLinks={links.state === "loading"} />
        <aside className="side right" aria-label="Inspecteur">
          <Inspector index={selected} onSelect={select}
            onOpenImage={openFromInspector} linksTick={linksTick}
            onLoadLinks={onLoadLinks} />
        </aside>
      </div> : <Gallery items={galleryItems} onOpen={openFromGallery}
        onShow={showOnMap} />}
    </div>

    {viewer && <Viewer list={viewer.list} index={viewer.index}
      setIndex={setViewerIndex} onClose={closeViewer} />}
  </div>;
}

createRoot(document.getElementById("root")).render(<App />);
