/* Plugin local Web Capture — import de paquets (architecture + lots).
 * Contrat : docs/FIGMA_CONTRACT.md. Testé contre un simulateur
 * (tests/figma_harness.mjs), pas dans Figma réel. */

figma.showUI(__html__, {
  width: 430,
  height: 520,
  themeColors: true
});

const FONT = { family: "Inter", style: "Regular" };
const SUPPORTED_SCHEMAS = [1];
const SUPPORTED_GRAPH_SCHEMAS = [1];
const LIMITS = {
  nodes: 5000,
  edges: 50000,
  pages: 5000,
  tilesPerPage: 2000,
  title: 300,
  url: 2048,
  id: 2300,
  image: 60 * 1024 * 1024,
  coordinate: 1e6,
  tileSize: 20000,
  maxLots: 10000
};
const CARD_W = 260;
const CARD_H = 184;
const PREVIEW = { x: 12, y: 10, w: 236, h: 118 };
const DEFAULT_COLOR = "#7461df";
const STATUS_LABELS = {
  success: ["Capturée", "#1f8a5b"],
  capture_error: ["Capture en erreur", "#c2570c"],
  error: ["Erreur", "#c0392b"],
  duplicate: ["Doublon (redirection)", "#77768a"],
  pending: ["En attente", "#77768a"],
  not_analyzed: ["Non analysée", "#77768a"]
};

/* ------------------------------------------------------------ utilitaires */

function color(hex) {
  const value = String(hex).replace("#", "");
  return {
    r: parseInt(value.slice(0, 2), 16) / 255,
    g: parseInt(value.slice(2, 4), 16) / 255,
    b: parseInt(value.slice(4, 6), 16) / 255
  };
}

function validColor(value) {
  return typeof value === "string" && /^#[0-9a-fA-F]{6}$/.test(value)
    ? value : DEFAULT_COLOR;
}

function cleanText(value, max) {
  if (value === null || value === undefined) return "";
  return String(value).replace(/[\u0000-\u001f\u007f]/g, " ").slice(0, max);
}

/* Seules les destinations http(s) sont cliquables : jamais javascript:,
 * data:, file:, ni identifiants dans l'URL. */
function isHttpUrl(value) {
  return (
    typeof value === "string" &&
    value.length <= LIMITS.url &&
    !/[\u0000-\u001f\u007f]/.test(value) &&
    /^https?:\/\/[^\s\/?#@\\<>"'`]+(?:[\/?#][^\s<>"'`]*)?$/i.test(value)
  );
}

function isNumber(value) {
  return typeof value === "number" && isFinite(value);
}

function isCount(value) {
  return Number.isInteger(value) && value >= 1;
}

const B64 = (() => {
  const alphabet =
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
  const table = new Int16Array(128).fill(-1);
  for (let i = 0; i < alphabet.length; i++) {
    table[alphabet.charCodeAt(i)] = i;
  }
  return table;
})();

function decodeBase64(value) {
  if (typeof value !== "string" || value.length > LIMITS.image) {
    throw new Error("Image base64 invalide.");
  }
  const clean = value.replace(/=+$/, "");
  const output = new Uint8Array(Math.floor(clean.length * 6 / 8));
  let buffer = 0;
  let bits = 0;
  let index = 0;

  for (let i = 0; i < clean.length; i++) {
    const code = clean.charCodeAt(i);
    const digit = code < 128 ? B64[code] : -1;
    if (digit < 0) throw new Error("Image base64 invalide.");
    buffer = ((buffer << 6) | digit) & 0xffffff;
    bits += 6;
    if (bits >= 8) {
      bits -= 8;
      output[index++] = (buffer >> bits) & 255;
    }
  }
  return output;
}

function signature(value) {
  return `${value.length}:${value.slice(0, 24)}:${value.slice(-24)}`;
}

const pause = () => new Promise(resolve => setTimeout(resolve, 0));

/* ------------------------------------------------------------- validation */

/* Valide et normalise le paquet. Ne lève jamais : retourne {error} ou
 * {bundle}. Les éléments invalides sont ignorés et comptés. */
function validatePackage(raw) {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) {
    return { error: "Paquet Web Capture non reconnu (objet JSON attendu)." };
  }
  if (!Number.isInteger(raw.schema)) {
    return {
      error: "Paquet Web Capture non reconnu (champ schema absent)."
    };
  }
  if (!SUPPORTED_SCHEMAS.includes(raw.schema)) {
    return {
      error:
        `Version de paquet non prise en charge : schéma ${raw.schema}. ` +
        `Ce plugin gère le schéma ${SUPPORTED_SCHEMAS.join(", ")}. ` +
        "Mettez à jour le plugin Web Capture ou régénérez le paquet."
    };
  }
  if (
    raw.graph_schema !== undefined &&
    !SUPPORTED_GRAPH_SCHEMAS.includes(raw.graph_schema)
  ) {
    return {
      error:
        `Version de graphe non prise en charge : graph_schema ` +
        `${raw.graph_schema}. Ce plugin gère ` +
        `${SUPPORTED_GRAPH_SCHEMAS.join(", ")}.`
    };
  }

  const graph = raw.graph;
  if (!graph || typeof graph !== "object" || !Array.isArray(graph.nodes)) {
    return { error: "Paquet invalide : graph.nodes absent." };
  }
  if (!Array.isArray(raw.pages)) {
    return { error: "Paquet invalide : pages absent." };
  }
  if (graph.edges !== undefined && !Array.isArray(graph.edges)) {
    return { error: "Paquet invalide : graph.edges n'est pas une liste." };
  }
  const edges = graph.edges || [];
  if (graph.nodes.length > LIMITS.nodes) {
    return { error: `Trop de cartes (${graph.nodes.length}).` };
  }
  if (edges.length > LIMITS.edges) {
    return {
      error: `Trop de liens (${edges.length}) : ce paquet a été produit par ` +
        "une ancienne version de Web Capture. Régénérez le paquet avec la " +
        "version actuelle de Web Capture (les liens de menu y sont comptés " +
        "au lieu d'être dessinés), puis réimportez-le."
    };
  }
  if (raw.pages.length > LIMITS.pages) {
    return { error: `Trop de planches (${raw.pages.length}).` };
  }

  let bundleId = { index: 1, total: 1, kind: "single" };
  if (raw.bundle_id !== undefined) {
    const b = raw.bundle_id;
    if (
      !b || typeof b !== "object" || !isCount(b.index) ||
      !isCount(b.total) || b.index > b.total || b.total > LIMITS.maxLots
    ) {
      return { error: "Paquet invalide : bundle_id incohérent." };
    }
    bundleId = {
      index: b.index,
      total: b.total,
      kind: cleanText(b.kind, 20)
    };
  }
  for (const key of ["export_id", "site_id"]) {
    if (
      raw[key] !== undefined &&
      !(typeof raw[key] === "string" && /^[\w.\-]{1,100}$/.test(raw[key]))
    ) {
      return { error: `Paquet invalide : ${key} incorrect.` };
    }
  }

  const stats = {
    nodes_invalid: 0,
    nodes_repositioned: 0,
    edges_invalid: 0,
    tiles_invalid: 0,
    pages_invalid: 0
  };

  const nodes = [];
  const seen = new Set();
  graph.nodes.forEach((node, position) => {
    if (
      !node || typeof node !== "object" ||
      typeof node.id !== "string" || !node.id ||
      node.id.length > LIMITS.id || seen.has(node.id)
    ) {
      stats.nodes_invalid++;
      return;
    }
    seen.add(node.id);
    let x = node.x;
    let y = node.y;
    if (
      !isNumber(x) || !isNumber(y) ||
      Math.abs(x) > LIMITS.coordinate || Math.abs(y) > LIMITS.coordinate
    ) {
      stats.nodes_repositioned++;
      x = 40 + (position % 10) * 310;
      y = 40 + Math.floor(position / 10) * 260;
    }
    nodes.push({
      id: node.id,
      title: cleanText(node.title, LIMITS.title) ||
        cleanText(node.url, LIMITS.title) || "Sans titre",
      url: cleanText(node.url, LIMITS.url),
      status: cleanText(node.status, 40),
      color: validColor(node.color),
      x, y,
      links: cleanLinks(node.links),
      source: node // porte preview_base64, libéré après usage
    });
  });

  const cleanEdges = [];
  const seenEdges = new Set();
  for (const edge of edges) {
    if (
      !edge || typeof edge !== "object" ||
      typeof edge.source !== "string" || typeof edge.target !== "string" ||
      (edge.kind !== "tree" && edge.kind !== "cross") ||
      edge.source === edge.target
    ) {
      stats.edges_invalid++;
      continue;
    }
    const key = `${edge.kind}|${edge.source}|${edge.target}`;
    if (seenEdges.has(key)) continue;
    seenEdges.add(key);
    cleanEdges.push({
      source: edge.source,
      target: edge.target,
      kind: edge.kind,
      key
    });
  }

  const pages = [];
  for (const page of raw.pages) {
    if (!page || typeof page !== "object" || !Array.isArray(page.tiles)) {
      stats.pages_invalid++;
      continue;
    }
    const id = typeof page.id === "string" && page.id
      ? page.id.slice(0, LIMITS.id)
      : (typeof page.url === "string" ? page.url.slice(0, LIMITS.id) : "");
    if (
      !id || !isNumber(page.width) || !isNumber(page.height) ||
      page.width <= 0 || page.height <= 0 ||
      page.width > LIMITS.coordinate || page.height > LIMITS.coordinate ||
      page.tiles.length > LIMITS.tilesPerPage
    ) {
      stats.pages_invalid++;
      continue;
    }
    const tiles = [];
    for (const tile of page.tiles) {
      if (
        !tile || typeof tile !== "object" ||
        !isNumber(tile.x) || !isNumber(tile.y) ||
        !isNumber(tile.width) || !isNumber(tile.height) ||
        tile.x < 0 || tile.y < 0 ||
        tile.width <= 0 || tile.height <= 0 ||
        tile.width > LIMITS.tileSize || tile.height > LIMITS.tileSize
      ) {
        stats.tiles_invalid++;
        continue;
      }
      tiles.push(tile);
    }
    pages.push({
      id,
      title: cleanText(page.title, LIMITS.title) || "Sans titre",
      url: cleanText(page.url, LIMITS.url),
      width: page.width,
      height: page.height,
      sheetX: isNumber(page.sheet_x) && page.sheet_x >= 0 &&
        page.sheet_x <= LIMITS.coordinate ? page.sheet_x : null,
      tiles
    });
  }

  return {
    bundle: {
      exportId: raw.export_id || null,
      siteId: raw.site_id ||
        (typeof graph.root === "string" && graph.root
          ? "root-" + graph.root.slice(0, 80).replace(/[^\w.\-]/g, "_")
          : "legacy"),
      bundleId,
      width: isNumber(graph.width) ? graph.width : 1000,
      height: isNumber(graph.height) ? graph.height : 500,
      nodes,
      edges: cleanEdges,
      pages
    },
    stats
  };
}

/* --------------------------------------------------------------- dessin */

function setFill(node, hex) {
  node.fills = [{ type: "SOLID", color: color(hex) }];
}

function setHyperlink(node, value) {
  const length = node.characters.length;
  if (!length) return;
  try {
    node.setRangeHyperlink(
      0, length, isHttpUrl(value) ? { type: "URL", value } : null
    );
  } catch (error) { /* API absente : le texte reste éditable */ }
}

function makeText(parent, name, value, x, y, width, size, options = {}) {
  const node = figma.createText();
  node.name = name;
  node.fontName = FONT;
  node.fontSize = size;
  node.characters = String(value || "");
  node.resize(width, Math.max(12, size * 1.4));
  node.textAutoResize = "HEIGHT";
  try {
    node.textTruncation = "ENDING";
    node.maxLines = options.maxLines || 1;
  } catch (error) { /* ancienne API : pas de troncature */ }
  node.x = x;
  node.y = y;
  setFill(node, options.color || "#26253b");
  if (options.href !== undefined) setHyperlink(node, options.href);
  parent.appendChild(node);
  return node;
}

function makeFrame(parent, name, x, y, width, height, fill = "#ffffff") {
  const node = figma.createFrame();
  node.name = name;
  node.x = x;
  node.y = y;
  node.resize(width, height);
  setFill(node, fill);
  node.clipsContent = false;
  parent.appendChild(node);
  return node;
}

function makeImage(parent, base64, x, y, width, height, mode, backdrop) {
  const hash = figma.createImage(decodeBase64(base64)).hash;
  const rectangle = figma.createRectangle();
  rectangle.x = x;
  rectangle.y = y;
  rectangle.resize(width, height);
  const fills = [];
  if (backdrop) fills.push({ type: "SOLID", color: color(backdrop) });
  fills.push({ type: "IMAGE", imageHash: hash, scaleMode: mode });
  rectangle.fills = fills;
  parent.appendChild(rectangle);
  return rectangle;
}

function childNamed(node, name) {
  return (node.children || []).find(child => child.name === name) || null;
}

function statusInfo(status) {
  return STATUS_LABELS[status] || [status || "Statut inconnu", "#77768a"];
}

/* Texte éditable : mis à jour seulement s'il n'a pas été modifié par
 * l'utilisateur depuis la dernière importation : valeur stockée en pluginData. */
function syncText(owner, textNode, key, value, stats, withLink) {
  if (!textNode) return;
  const imported = owner.getPluginData(`wc_${key}0`);
  if (imported === value) return;
  if (textNode.characters !== imported) {
    stats.texts_preserved++;
    return;
  }
  textNode.characters = value;
  if (withLink) setHyperlink(textNode, value);
  owner.setPluginData(`wc_${key}0`, value);
  stats.texts_updated++;
}

const MAX_RELATIONS = 50;

function relationsFor(index, id) {
  return JSON.stringify((index.get(id) || []).slice(0, MAX_RELATIONS));
}

/* Compteurs de liens (champ additif node.links), liens de menu inclus. */
function cleanLinks(value) {
  if (!value || typeof value !== "object") return null;
  const out = {};
  for (const key of ["in", "out", "menu_in", "menu_out"]) {
    const n = value[key];
    out[key] = Number.isInteger(n) && n >= 0 && n <= 1e9 ? n : 0;
  }
  return out;
}

function fillCard(card, node, stats, relationIndex, existing) {
  const [label, labelColor] = statusInfo(node.status);
  const preview = node.source.preview_base64;

  if (!existing) {
    card.cornerRadius = 14;
    card.clipsContent = true;
    card.strokes = [{ type: "SOLID", color: color("#e2deed") }];

    const stripe = figma.createRectangle();
    stripe.name = "stripe";
    stripe.resize(CARD_W, 5);
    setFill(stripe, node.color);
    card.appendChild(stripe);

    makeText(card, "title", node.title, 12, 132, 236, 12);
    makeText(card, "url", node.url, 12, 149, 236, 9, {
      href: node.url, color: "#5a54c4"
    });
    makeText(card, "status", "● " + label, 12, 164, 236, 9, {
      color: labelColor
    });
    card.setPluginData("wc_node_id", node.id);
    card.setPluginData("wc_title0", node.title);
    card.setPluginData("wc_url0", node.url);
    card.setPluginData("wc_status0", "● " + label);
    card.setPluginData("wc_color0", node.color);
  } else {
    syncText(card, childNamed(card, "title"), "title", node.title, stats);
    syncText(card, childNamed(card, "url"), "url", node.url, stats, true);
    const statusNode = childNamed(card, "status");
    syncText(card, statusNode, "status", "● " + label, stats);
    if (statusNode) setFill(statusNode, labelColor);
    if (card.getPluginData("wc_color0") !== node.color) {
      const stripe = childNamed(card, "stripe");
      if (stripe) setFill(stripe, node.color);
      card.setPluginData("wc_color0", node.color);
    }
  }

  if (preview) {
    const current = card.getPluginData("wc_preview_sig");
    const sig = signature(preview);
    if (current !== sig) {
      try {
        const old = childNamed(card, "preview");
        if (old) old.remove();
        const picture = makeImage(
          card, preview, PREVIEW.x, PREVIEW.y, PREVIEW.w, PREVIEW.h,
          "FIT", "#f1eff8"
        );
        picture.name = "preview";
        card.insertChild(1, picture);
        card.setPluginData("wc_preview_sig", sig);
        stats.previews_set++;
      } catch (error) {
        stats.images_failed++;
      }
    }
  }
  node.source.preview_base64 = null; // libérer la mémoire
  card.setPluginData("url", isHttpUrl(node.url) ? node.url : "");
  card.setPluginData("relations", relationsFor(relationIndex, node.id));
  card.setPluginData("relations_more", String(Math.max(
    0, (relationIndex.get(node.id) || []).length - MAX_RELATIONS
  )));
  if (node.links) card.setPluginData("link_counts", JSON.stringify(node.links));
}

function drawEdge(map, a, b, edge, stats) {
  const cross = edge.kind === "cross";
  const stroke = [{
    type: "SOLID", color: color(cross ? "#8f7fd9" : "#c8c2dc")
  }];
  const name = `${cross ? "Lien transversal" : "Lien"} : ` +
    `${a.name} → ${b.name}`;
  let drawn = null;

  if (typeof figma.createConnector === "function") {
    let connector = null;
    try {
      connector = figma.createConnector();
      connector.name = name;
      connector.connectorStart = { endpointNodeId: a.id, magnet: "AUTO" };
      connector.connectorEnd = { endpointNodeId: b.id, magnet: "AUTO" };
      connector.connectorLineType = cross ? "STRAIGHT" : "ELBOWED";
      connector.connectorEndStrokeCap = "ARROW_LINES";
      connector.strokes = stroke;
      connector.strokeWeight = 2;
      connector.dashPattern = cross ? [8, 6] : [];
      map.appendChild(connector);
      drawn = connector;
      stats.connectors_attached++;
    } catch (error) {
      try { if (connector) connector.remove(); } catch (ignored) { /* */ }
      drawn = null;
    }
  }

  if (!drawn) {
    const x1 = a.x + CARD_W / 2;
    const y1 = a.y + CARD_H;
    const x2 = b.x + CARD_W / 2;
    const y2 = b.y;
    const middle = (y1 + y2) / 2;
    const line = figma.createVector();
    line.name = name;
    line.vectorPaths = [{
      windingRule: "NONE",
      data: `M ${x1} ${y1} C ${x1} ${middle} ${x2} ${middle} ${x2} ${y2}`
    }];
    line.fills = [];
    line.strokes = stroke;
    line.strokeWeight = 2;
    line.dashPattern = cross ? [8, 6] : [];
    map.appendChild(line);
    drawn = line;
    stats.vectors_static++;
  }

  drawn.setPluginData("wc_edge_key", edge.key);
  drawn.setPluginData("wc_edge_kind", edge.kind);
  stats[cross ? "edges_cross" : "edges_tree"]++;
}

/* ------------------------------------------------------------- conteneur */

function importFrames() {
  return figma.currentPage.children.filter(node =>
    node.type === "FRAME" && node.getPluginData("wc_kind") === "import"
  );
}

function lastWhere(list, predicate) {
  for (let i = list.length - 1; i >= 0; i--) {
    if (predicate(list[i])) return list[i];
  }
  return null;
}

function findContainer(bundle, mode) {
  const frames = importFrames();
  const byExport = bundle.exportId
    ? lastWhere(frames, f => f.getPluginData("wc_export_id") === bundle.exportId)
    : null;
  const bySite = lastWhere(
    frames, f => f.getPluginData("wc_site_id") === bundle.siteId
  );
  if (bundle.bundleId.index > 1) {
    return byExport || (mode === "update" ? bySite : null);
  }
  return mode === "update" ? (byExport || bySite) : null;
}

function getOrCreateChild(container, role, id, create) {
  const found = (container.children || []).find(child =>
    child.getPluginData("wc_role") === role &&
    child.getPluginData("wc_sheet_id") === id
  );
  if (found) return found;
  const created = create();
  created.setPluginData("wc_role", role);
  created.setPluginData("wc_sheet_id", id);
  return created;
}

/* --------------------------------------------------------------- import */

function emptyStats(extra) {
  return Object.assign({
    cards_created: 0, cards_updated: 0, cards_kept: 0,
    texts_updated: 0, texts_preserved: 0, previews_set: 0,
    edges_tree: 0, edges_cross: 0, edges_existing: 0, edges_orphan: 0,
    connectors_attached: 0, vectors_static: 0,
    sheets_created: 0, tiles_created: 0, tiles_existing: 0,
    tiles_missing: 0, images_failed: 0
  }, extra);
}

function progress(text, bundle, current, total) {
  figma.ui.postMessage({
    type: "progress",
    message: text,
    current,
    total,
    lot: { index: bundle.bundleId.index, total: bundle.bundleId.total }
  });
}

async function importBundle(message, state) {
  const checked = validatePackage(message.bundle);
  if (checked.error) throw new Error(checked.error);
  const bundle = checked.bundle;
  const stats = emptyStats(checked.stats);
  const mode = message.mode === "update" ? "update" : "new";
  const wantDetails = message.details !== false;

  await figma.loadFontAsync(FONT);

  let container = findContainer(bundle, mode);
  if (!container) {
    const stamp = new Date().toLocaleDateString();
    container = makeFrame(
      figma.currentPage,
      `Web Capture — ${stamp}` +
        (bundle.exportId ? ` — ${bundle.exportId.slice(-8)}` : ""),
      0, 0,
      Math.max(1000, bundle.width),
      Math.max(500, bundle.height),
      "#f5f4f0"
    );
    container.setPluginData("wc_kind", "import");
    state.created = container;
  }
  container.setPluginData("wc_site_id", bundle.siteId);
  if (bundle.exportId) container.setPluginData("wc_export_id", bundle.exportId);

  const map = getOrCreateChild(container, "map", "architecture", () =>
    makeFrame(
      container, "01 — Architecture", 0, 0,
      Math.max(1000, bundle.width), Math.max(500, bundle.height), "#f5f4f0"
    )
  );

  // Cartes et liens déjà présents (clé = id de nœud / clé d'arête).
  const cards = new Map();
  const edgeKeys = new Set();
  for (const child of map.children) {
    const nodeId = child.getPluginData("wc_node_id");
    if (nodeId) cards.set(nodeId, child);
    const edgeKey = child.getPluginData("wc_edge_key");
    if (edgeKey) edgeKeys.add(edgeKey);
  }

  const relationIndex = new Map();
  for (const edge of bundle.edges) {
    for (const id of [edge.source, edge.target]) {
      if (!relationIndex.has(id)) relationIndex.set(id, []);
      relationIndex.get(id).push({
        source: edge.source, target: edge.target, kind: edge.kind
      });
    }
  }

  const total = bundle.nodes.length;
  for (let i = 0; i < total; i++) {
    const node = bundle.nodes[i];
    let card = cards.get(node.id);
    if (card) {
      fillCard(card, node, stats, relationIndex, true);
      stats.cards_updated++;
    } else {
      card = makeFrame(
        map, node.title.slice(0, 80), node.x, node.y, CARD_W, CARD_H
      );
      fillCard(card, node, stats, relationIndex, false);
      cards.set(node.id, card);
      stats.cards_created++;
    }
    if (i % 20 === 19 || i === total - 1) {
      progress(`Cartes ${i + 1}/${total}`, bundle, i + 1, total);
      await pause();
    }
  }

  // Liens : arbre ET transversaux ; extrémités inconnues ignorées.
  for (const edge of bundle.edges) {
    const a = cards.get(edge.source);
    const b = cards.get(edge.target);
    if (!a || !b) {
      stats.edges_orphan++;
      continue;
    }
    if (edgeKeys.has(edge.key)) {
      stats.edges_existing++;
      continue;
    }
    try {
      drawEdge(map, a, b, edge, stats);
      edgeKeys.add(edge.key);
    } catch (error) {
      stats.edges_orphan++;
    }
  }

  if (wantDetails && bundle.pages.length) {
    const detailsY = bundle.height + 180;
    let done = 0;
    for (const page of bundle.pages) {
      let created = false;
      const sheet = getOrCreateChild(container, "sheet", page.id, () => {
        created = true;
        let x = page.sheetX;
        if (x === null) {
          x = 0;
          for (const other of container.children) {
            if (other.getPluginData("wc_role") === "sheet") {
              x = Math.max(x, other.x + other.width + 100);
            }
          }
        }
        const frameNode = makeFrame(
          container, `02 — ${page.title.slice(0, 80)}`, x, detailsY,
          Math.max(500, page.width), page.height + 120
        );
        makeText(frameNode, "title", page.title, 20, 18,
          Math.max(100, frameNode.width - 40), 20, { maxLines: 2 });
        makeText(frameNode, "url", page.url, 20, 62,
          Math.max(100, frameNode.width - 40), 12, {
            href: page.url, color: "#5a54c4"
          });
        frameNode.setPluginData("wc_title0", page.title);
        frameNode.setPluginData("wc_url0", page.url);
        return frameNode;
      });
      if (created) stats.sheets_created++;
      else {
        syncText(sheet, childNamed(sheet, "title"), "title", page.title, stats);
        syncText(sheet, childNamed(sheet, "url"), "url", page.url, stats, true);
      }

      const tileKeys = new Set();
      for (const child of sheet.children) {
        const key = child.getPluginData("wc_tile_key");
        if (key) tileKeys.add(key);
      }

      for (const tile of page.tiles) {
        const key = `${tile.x}:${tile.y}`;
        if (tileKeys.has(key)) {
          stats.tiles_existing++;
        } else if (typeof tile.base64 !== "string" || !tile.base64) {
          stats.tiles_missing++;
        } else {
          try {
            const rectangle = makeImage(
              sheet, tile.base64, tile.x, tile.y + 120,
              tile.width, tile.height, "FILL", null
            );
            rectangle.name = `tuile ${key}`;
            rectangle.setPluginData("wc_tile_key", key);
            tileKeys.add(key);
            stats.tiles_created++;
          } catch (error) {
            stats.images_failed++;
          }
        }
        tile.base64 = null; // une image à la fois, mémoire bornée
        await pause();
      }
      done++;
      progress(
        `Planche ${done}/${bundle.pages.length}`, bundle, done,
        bundle.pages.length
      );
    }
  }

  let right = 0;
  let bottom = 0;
  for (const child of container.children) {
    right = Math.max(right, child.x + child.width);
    bottom = Math.max(bottom, child.y + child.height);
  }
  container.resize(Math.max(1000, right), Math.max(500, bottom));

  figma.currentPage.selection = [map];
  figma.viewport.scrollAndZoomIntoView([map]);

  const last = bundle.bundleId.index >= bundle.bundleId.total;
  const skipped = stats.edges_orphan + stats.nodes_invalid +
    stats.edges_invalid + stats.tiles_invalid;
  return {
    stats,
    last,
    text:
      `Import terminé (fichier ${bundle.bundleId.index}/` +
      `${bundle.bundleId.total}) : ${stats.cards_created} carte(s) créée(s), ` +
      `${stats.cards_updated} mise(s) à jour, ` +
      `${stats.edges_tree} lien(s), ${stats.edges_cross} transversal(aux)` +
      (stats.tiles_created ? `, ${stats.tiles_created} tuile(s)` : "") +
      (skipped ? `, ${skipped} élément(s) ignoré(s)` : "") + "."
  };
}

let running = false;

figma.ui.onmessage = async message => {
  if (!message || message.type !== "import") return;
  if (running) {
    figma.ui.postMessage({
      type: "error", message: "Un import est déjà en cours."
    });
    return;
  }
  running = true;
  const state = { created: null };

  try {
    const result = await importBundle(message, state);
    figma.ui.postMessage({
      type: "success",
      message: result.text,
      stats: result.stats,
      last: result.last
    });
    if (result.last) figma.notify("Web Capture : import terminé.");
  } catch (error) {
    if (state.created) {
      try {
        state.created.name = `IMPORT INCOMPLET — ${state.created.name}`;
      } catch (ignored) { /* */ }
    }
    figma.ui.postMessage({
      type: "error",
      message: String((error && error.message) || error)
    });
  } finally {
    running = false;
  }
};
