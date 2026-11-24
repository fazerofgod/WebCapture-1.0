// Harnais Node : charge figma_plugin/code.js dans un vm avec un FAUX objet
// `figma`. Ne prouve PAS le comportement du vrai Figma (rendu, connecteurs
// attachés, polices) : simulateur uniquement.
//
// Usage : node figma_harness.mjs <code.js> <dossier_export> [full|perf] [bundle.json]
// Mode « bridge » (variables WC_UI_PATH, WC_BRIDGE_OK=1 si un FigmaBridge
// Python sert le paquet) : exécute le <script> de ui.html dans un vm avec un
// faux DOM et un vrai fetch vers le pont.
// Sortie : JSON {"results":[{name, ok, detail}], "elapsed_ms"} sur stdout.
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";

const [pluginPath, exportDir, mode = "full", bundleArg] = process.argv.slice(2);
const code = fs.readFileSync(pluginPath, "utf8");
const readJson = name =>
  JSON.parse(fs.readFileSync(path.resolve(exportDir, name), "utf8"));

class FakeNode {
  constructor(type, world) {
    this.type = type;
    this.world = world;
    this.id = `${world.nextId++}:1`;
    this.name = type;
    this.children = [];
    this.parent = null;
    this.x = 0; this.y = 0; this.width = 100; this.height = 100;
    this.pluginData = {};
    this.hyperlinks = [];
    this.fills = []; this.strokes = [];
    this._characters = "";
    this.removed = false;
  }
  get characters() { return this._characters; }
  set characters(value) {
    if (!this.world.fontLoaded) {
      throw new Error("Cannot write to node with unloaded font");
    }
    this._characters = value;
  }
  appendChild(node) {
    if (node.parent) node.parent.children = node.parent.children.filter(c => c !== node);
    node.parent = this;
    this.children.push(node);
  }
  insertChild(index, node) {
    if (node.parent) node.parent.children = node.parent.children.filter(c => c !== node);
    node.parent = this;
    this.children.splice(index, 0, node);
  }
  remove() {
    if (this.parent) this.parent.children = this.parent.children.filter(c => c !== this);
    this.removed = true;
  }
  resize(w, h) { this.width = w; this.height = h; }
  setPluginData(k, v) { this.pluginData[k] = String(v); }
  getPluginData(k) { return this.pluginData[k] || ""; }
  setRangeHyperlink(start, end, link) {
    this.hyperlinks.push({ start, end, link });
  }
}

function walk(node, visit) {
  visit(node);
  for (const child of node.children) walk(child, visit);
}

function createWorld(options = {}) {
  const world = { nextId: 1, fontLoaded: false, images: 0, notified: [] };
  const page = new FakeNode("PAGE", world);
  page.selection = [];
  const messages = [];
  let api = null;
  const figma = {
    editorType: "figma",
    currentPage: page,
    viewport: { scrollAndZoomIntoView() {} },
    showUI() {},
    notify(text) { world.notified.push(text); },
    async loadFontAsync() { world.fontLoaded = true; },
    createFrame: () => new FakeNode("FRAME", world),
    createText: () => new FakeNode("TEXT", world),
    createRectangle: () => new FakeNode("RECTANGLE", world),
    createVector: () => new FakeNode("VECTOR", world),
    createImage(bytes) {
      if (!(bytes instanceof Uint8Array) || !bytes.length) {
        throw new Error("Invalid image");
      }
      world.images++;
      return { hash: `hash${world.images}` };
    },
    ui: {
      postMessage(m) { messages.push(m); if (api && api.relay) api.relay(m); },
      onmessage: null
    }
  };
  if (options.connectors) {
    figma.createConnector = () => {
      if (options.connectors === "throw") throw new Error("not available");
      return new FakeNode("CONNECTOR", world);
    };
  }
  const context = vm.createContext({
    figma, __html__: "", setTimeout, console, Uint8Array, Int16Array
  });
  vm.runInContext(code, context, { filename: pluginPath });
  api = {
    figma, world, page, messages, relay: null,
    async send(message) {
      const before = messages.length;
      await figma.ui.onmessage(message);
      return messages.slice(before).filter(m => m.type !== "progress").pop();
    },
    all(predicate) {
      const found = [];
      walk(page, node => { if (predicate(node)) found.push(node); });
      return found;
    }
  };
  return api;
}

const results = [];
function check(name, ok, detail = "") {
  results.push({ name, ok: Boolean(ok), detail: ok ? "" : String(detail) });
}
const cards = w => w.all(n => n.getPluginData("wc_node_id") !== "");
const edgesOf = w => w.all(n => n.getPluginData("wc_edge_key") !== "");
const clone = value => JSON.parse(JSON.stringify(value));
const started = Date.now();

async function scenarioReal() {
  const manifest = readJson("export_manifest.json");
  const arch = readJson(bundleArg || "bundle.json");
  const nodes = arch.graph.nodes;
  const tree = arch.graph.edges.filter(e => e.kind === "tree").length;
  const cross = arch.graph.edges.filter(e => e.kind === "cross").length;
  check("bundle contient des arêtes cross", cross > 0, cross);

  // 1. Import frais.
  let w = createWorld();
  let reply = await w.send({ type: "import", bundle: clone(arch), mode: "new", details: true });
  check("import réussi", reply && reply.type === "success", JSON.stringify(reply));
  check("cartes == nœuds", cards(w).length === nodes.length, `${cards(w).length}/${nodes.length}`);
  const byId = new Map(cards(w).map(c => [c.getPluginData("wc_node_id"), c]));
  check("titres présents", nodes.every(n => {
    const t = byId.get(n.id).children.find(c => c.name === "title");
    return t && t.characters.length > 0;
  }));
  check("URL présentes + hyperlien http", nodes.every(n => {
    const c = byId.get(n.id);
    const u = c.children.find(x => x.name === "url");
    return u.characters === n.url && u.hyperlinks.some(h => h.link && h.link.value === n.url);
  }));
  const edges = edgesOf(w);
  check("arêtes tree créées", edges.filter(e => e.getPluginData("wc_edge_kind") === "tree").length === tree);
  const crossNodes = edges.filter(e => e.getPluginData("wc_edge_kind") === "cross");
  check("arêtes cross créées", crossNodes.length === cross, crossNodes.length);
  check("cross en pointillés", crossNodes.every(e => Array.isArray(e.dashPattern) && e.dashPattern.length > 0));
  check("tree en trait plein", edges.filter(e => e.getPluginData("wc_edge_kind") === "tree").every(e => e.dashPattern.length === 0));
  check("sans connecteur API : vecteurs statiques", reply.stats.vectors_static === edges.length && reply.stats.connectors_attached === 0);
  check("aperçus placés en FIT", w.all(n => n.name === "preview").every(n => n.fills.some(f => f.scaleMode === "FIT")));
  check("stats cartes", reply.stats.cards_created === nodes.length);

  // 2. Même paquet, mode « mettre à jour » : pas de doublon.
  const framesBefore = w.page.children.length;
  const imagesBefore = w.world.images;
  reply = await w.send({ type: "import", bundle: clone(arch), mode: "update", details: true });
  check("update : réussi", reply.type === "success", JSON.stringify(reply));
  check("update : pas de nouveau frame", w.page.children.length === framesBefore, w.page.children.length);
  check("update : mêmes cartes", cards(w).length === nodes.length, cards(w).length);
  check("update : mêmes arêtes", edgesOf(w).length === edges.length);
  check("update : aucune image réimportée", w.world.images === imagesBefore, `${w.world.images - imagesBefore}`);
  check("update : cartes comptées mises à jour", reply.stats.cards_updated === nodes.length);

  // 3. Texte édité par l'utilisateur : conservé ; nœud absent : jamais supprimé.
  const first = nodes[0];
  const title = byId.get(first.id).children.find(c => c.name === "title");
  title.characters = "MON TITRE EDITE";
  const changed = clone(arch);
  changed.graph.nodes[0].title = "Nouveau titre importé";
  changed.graph.nodes[1].title = "Titre mis à jour";
  changed.graph.nodes = changed.graph.nodes.slice(0, nodes.length - 1);
  reply = await w.send({ type: "import", bundle: changed, mode: "update", details: true });
  check("titre édité conservé", title.characters === "MON TITRE EDITE", title.characters);
  check("titre non édité mis à jour", byId.get(nodes[1].id).children.find(c => c.name === "title").characters === "Titre mis à jour");
  check("aucune carte supprimée", cards(w).length === nodes.length, cards(w).length);

  // 4. Nouvelle version : second frame.
  reply = await w.send({ type: "import", bundle: clone(arch), mode: "new", details: false });
  check("new : second conteneur", w.page.children.length === framesBefore + 1, w.page.children.length);

  // 5. Arête orpheline / invalide : aucun crash.
  w = createWorld();
  const orphan = clone(arch);
  orphan.graph.edges.push(
    { source: "inconnu://a", target: nodes[0].id, kind: "cross", observed: true },
    { source: nodes[0].id, target: "inconnu://b", kind: "tree", observed: true },
    null, { kind: "tree" }, { source: nodes[0].id, target: nodes[0].id, kind: "tree" }
  );
  reply = await w.send({ type: "import", bundle: orphan, mode: "new" });
  check("orphelines : pas de crash", reply.type === "success", JSON.stringify(reply));
  check("orphelines comptées", reply.stats.edges_orphan === 2 && reply.stats.edges_invalid === 3, JSON.stringify(reply.stats));
  check("orphelines : cartes intactes", cards(w).length === nodes.length);

  // 6. Schéma inconnu refusé proprement.
  w = createWorld();
  for (const bad of [99, 2, "1", null]) {
    const unknown = clone(arch);
    unknown.schema = bad;
    reply = await w.send({ type: "import", bundle: unknown, mode: "new" });
    check(`schéma ${JSON.stringify(bad)} refusé`, reply.type === "error" && /schéma|schema/.test(reply.message), JSON.stringify(reply));
  }
  const unknownGraph = clone(arch);
  unknownGraph.graph_schema = 7;
  reply = await w.send({ type: "import", bundle: unknownGraph, mode: "new" });
  check("graph_schema inconnu refusé", reply.type === "error" && /graph_schema/.test(reply.message));
  for (const garbage of [null, 5, [], { schema: 1 }, { schema: 1, graph: {}, pages: [] }]) {
    reply = await w.send({ type: "import", bundle: garbage, mode: "new" });
    check("paquet bancal refusé", reply.type === "error", JSON.stringify(garbage));
  }
  check("rien créé après refus", w.page.children.length === 0, w.page.children.length);
  reply = await w.send({ type: "import", bundle: clone(arch), mode: "new" });
  check("plugin utilisable après erreurs", reply.type === "success");

  // 7. URL javascript:/data: non cliquables.
  w = createWorld();
  const evil = clone(arch);
  evil.graph.nodes[0].url = "javascript:alert(1)";
  evil.graph.nodes[1].url = "data:text/html,<script>1</script>";
  evil.graph.nodes[2].url = "JaVaScRiPt:alert(2)";
  evil.graph.nodes[3].url = "https://user:pw@evil.example/";
  reply = await w.send({ type: "import", bundle: evil, mode: "new" });
  check("urls dangereuses : import ok", reply.type === "success", JSON.stringify(reply));
  const links = w.all(n => n.hyperlinks.length > 0)
    .flatMap(n => n.hyperlinks.map(h => h.link && h.link.value).filter(Boolean));
  check("aucun lien javascript:/data:/identifiants", links.every(v => /^https?:\/\//i.test(v) && !/@/.test(v)), links.filter(v => !/^https?:/i.test(v)));
  check("javascript: absent des liens", !links.some(v => /javascript|data:/i.test(v)));
  check("pluginData url dangereuse vidée", cards(w).filter(c => /javascript|data:/i.test(c.getPluginData("url"))).length === 0);

  // 8. Connecteurs : attachés si l'API existe, repli vectoriel si elle échoue.
  w = createWorld({ connectors: true });
  reply = await w.send({ type: "import", bundle: clone(arch), mode: "new" });
  const connectors = w.all(n => n.type === "CONNECTOR");
  check("connecteurs créés (API simulée)", connectors.length === arch.graph.edges.length, connectors.length);
  check("connecteurs attachés aux cartes", connectors.every(c => c.connectorStart && c.connectorStart.endpointNodeId && c.connectorEnd.endpointNodeId));
  check("connecteurs cross en pointillés", connectors.filter(c => c.getPluginData("wc_edge_kind") === "cross").every(c => c.dashPattern.length > 0));
  w = createWorld({ connectors: "throw" });
  reply = await w.send({ type: "import", bundle: clone(arch), mode: "new" });
  check("connecteur en échec : repli vectoriel", reply.type === "success" && reply.stats.vectors_static === arch.graph.edges.length, JSON.stringify(reply));

  // 9. Lots (fichiers réels) : ordre normal puis inverse, répétés.
  const lots = manifest.import_order;
  if (lots.length > 1) {
    const files = lots.map(readJson);
    const expectedTiles = files.reduce((s, f) => s + f.pages.reduce((t, p) => t + p.tiles.length, 0), 0);
    const expectedSheets = new Set(files.flatMap(f => f.pages.map(p => p.id))).size;
    for (const order of [files, [...files].reverse()]) {
      w = createWorld();
      for (const f of order) {
        reply = await w.send({ type: "import", bundle: clone(f), mode: "update", details: true });
        check(`lot ${f.bundle_id.index}/${f.bundle_id.total} importé`, reply.type === "success", JSON.stringify(reply));
      }
      check("lots : un seul conteneur", w.page.children.length === 1, w.page.children.length);
      check("lots : cartes sans doublon", cards(w).length === nodes.length, cards(w).length);
      check("lots : planches == pages", w.all(n => n.getPluginData("wc_role") === "sheet").length === expectedSheets);
      const tiles = w.all(n => n.getPluginData("wc_tile_key") !== "");
      check("lots : tuiles == attendues", tiles.length === expectedTiles, `${tiles.length}/${expectedTiles}`);
      const images = w.world.images;
      for (const f of order) await w.send({ type: "import", bundle: clone(f), mode: "update", details: true });
      check("lots répétés : aucune tuile en double", w.all(n => n.getPluginData("wc_tile_key") !== "").length === expectedTiles && w.world.images === images);
      check("lots répétés : un seul conteneur", w.page.children.length === 1);
    }
    // Mémoire : le base64 est libéré après import.
    w = createWorld();
    const lot = clone(files[1]);
    await w.send({ type: "import", bundle: lot, mode: "new", details: true });
    check("base64 des tuiles libéré", lot.pages.every(p => p.tiles.every(t => t.base64 === null)));
    const archCopy = clone(arch);
    await w.send({ type: "import", bundle: archCopy, mode: "update" });
    check("base64 des aperçus libéré", archCopy.graph.nodes.every(n => !n.preview_base64));
  }
}

async function scenarioPerf() {
  const arch = readJson("bundle.json");
  const w = createWorld();
  const t0 = Date.now();
  const reply = await w.send({ type: "import", bundle: arch, mode: "new" });
  check("gros paquet importé", reply.type === "success", JSON.stringify(reply));
  check("gros paquet : cartes == nœuds", cards(w).length === arch.graph.nodes.length);
  check("gros paquet : pas de doublon d'id", new Set(cards(w).map(c => c.getPluginData("wc_node_id"))).size === arch.graph.nodes.length);
  check("gros paquet : temps raisonnable", Date.now() - t0 < 20000, Date.now() - t0);
  const manifest = readJson("export_manifest.json");
  if (manifest.import_order.length > 1) {
    for (const name of manifest.import_order.slice(1)) {
      const r = await w.send({ type: "import", bundle: readJson(name), mode: "update" });
      check(`gros paquet : lot ${name}`, r.type === "success", JSON.stringify(r));
    }
    check("gros paquet : un conteneur", w.page.children.length === 1);
  }
}

async function scenarioLinks() {
  const arch = readJson("bundle.json");
  const info = arch.export_info.links;
  const w = createWorld({ connectors: true });
  const reply = await w.send({ type: "import", bundle: clone(arch), mode: "new" });
  check("liens : import réussi", reply.type === "success", JSON.stringify(reply));
  const connectors = w.all(n => n.type === "CONNECTOR");
  check("liens : connecteurs == arbre + inclus",
    connectors.length === info.tree + info.cross_included,
    `${connectors.length} vs ${info.tree}+${info.cross_included}`);
  const sizes = cards(w).map(c => JSON.parse(c.getPluginData("relations")).length);
  check("liens : relations <= 50 par carte", Math.max(...sizes) <= 50, Math.max(...sizes));
  check("liens : compteurs link_counts par carte", cards(w).every(c => {
    const v = c.getPluginData("link_counts");
    return v && typeof JSON.parse(v).menu_in === "number";
  }));
  // Paquet externe artificiel : trop d'arêtes -> rejet propre.
  const big = clone(arch);
  const [first, second] = big.graph.nodes;
  big.graph.edges = Array.from({ length: 60000 }, () => (
    { source: first.id, target: second.id, kind: "cross" }));
  const w2 = createWorld();
  const rejected = await w2.send({ type: "import", bundle: big, mode: "new" });
  check("liens : 60000 arêtes rejetées", rejected.type === "error" &&
    /Trop de liens \(60000\)/.test(rejected.message) &&
    /Régénérez le paquet/.test(rejected.message) &&
    /version actuelle de Web Capture/.test(rejected.message), JSON.stringify(rejected));
  check("liens : rien créé après rejet", w2.page.children.length === 0);
}

/* ------------------------------------------------ ui.html + pont local */

function loadUi(world, { fetchImpl, onPost }) {
  const html = fs.readFileSync(process.env.WC_UI_PATH, "utf8");
  const script = html.match(/<script>([\s\S]*)<\/script>/)[1];
  const elements = {};
  const el = id => elements[id] || (elements[id] = {
    id, textContent: "", hidden: false, disabled: false, checked: true,
    value: "", className: "", files: [], addEventListener() {}
  });
  const window = {};
  const context = vm.createContext({
    window, document: {
      getElementById: el,
      querySelector: () => ({ value: "update" })
    },
    parent: {
      postMessage(data) {
        onPost(JSON.parse(JSON.stringify(data.pluginMessage)));
        Promise.resolve(world.figma.ui.onmessage(data.pluginMessage));
      }
    },
    fetch: fetchImpl, AbortController, setTimeout, clearTimeout, console
  });
  world.relay = m => window.onmessage && window.onmessage({ data: { pluginMessage: m } });
  const vmWindow = window;
  vm.runInContext(script, context, { filename: "ui.html" });
  return { window, el };
}

async function runUi(world, fetchImpl, posts = []) {
  const ui = loadUi(world, { fetchImpl, onPost: m => posts.push(m) });
  const ok = await ui.window.WebCaptureUI.ready;
  world.relay = null;
  return { ok, ui, world };
}

async function scenarioBridge() {
  const names = readJson("export_manifest.json").import_order;
  const expected = names.map(readJson);
  const nodes = expected[0].graph.nodes;
  const cache = {};
  const realFetch = async (url, init) => {
    const response = await fetch(url, init);
    const text = await response.text();
    cache[new URL(url).pathname] = { status: response.status, text };
    return new Response(text, { status: response.status });
  };
  // Réponses mises en cache (le pont s'arrête après service complet).
  const cached = (overrides = {}) => async url => {
    const path = new URL(url).pathname;
    if (overrides[path]) return overrides[path](url);
    const hit = cache[path];
    if (!hit || !url.includes(":47815")) throw new TypeError("connexion refusée");
    return new Response(hit.text, { status: hit.status });
  };
  const refuse = async () => { throw new TypeError("refused"); };

  // 1. Import automatique via le VRAI pont (réseau réel).
  const w = createWorld();
  const posts = [];
  let r = await runUi(w, realFetch, posts);
  const text = () => r.ui.el("status").textContent;
  check("session lue", cache["/session"] && JSON.parse(cache["/session"].text).schema === 1);
  check("auto-import : terminé", r.ok === true, text());
  check("auto-import : message final clair", /Import terminé/.test(text()), text());
  check("auto-import : messages = import fichier", posts.length === names.length &&
    posts.every((m, i) => m.type === "import" && m.mode === "update" && m.details === true &&
      JSON.stringify(m.bundle) === JSON.stringify(expected[i])), `${posts.length}/${names.length}`);
  check("auto-import : cartes créées", cards(w).length === nodes.length, cards(w).length);
  check("auto-import : un seul conteneur", w.page.children.length === 1, w.page.children.length);
  check("auto-import : choix de fichier masqué", r.ui.el("manual").hidden === true);

  const ref = createWorld();
  for (const f of expected) await ref.send({ type: "import", bundle: clone(f), mode: "update", details: true });
  check("== import fichier (cartes)", cards(w).length === cards(ref).length);
  check("== import fichier (arêtes)", edgesOf(w).length === edgesOf(ref).length);
  check("== import fichier (images)", w.world.images === ref.world.images, `${w.world.images}/${ref.world.images}`);
  check("== import fichier (tuiles)",
    w.all(n => n.getPluginData("wc_tile_key") !== "").length === ref.all(n => n.getPluginData("wc_tile_key") !== "").length);

  // 2. Réimport : détecté comme mise à jour, aucun doublon.
  r = await runUi(w, cached());
  check("réimport auto : pas de doublon", r.ok === true && w.page.children.length === 1 && cards(w).length === nodes.length);

  // 3. Rien trouvé : interface manuelle inchangée.
  const w3 = createWorld();
  r = await runUi(w3, refuse);
  check("sans pont : pas d'auto-import", r.ok === false);
  check("sans pont : choix de fichier visible", r.ui.el("manual").hidden === false && r.ui.el("status").textContent === "");
  check("sans pont : rien créé", w3.page.children.length === 0);

  // 4. Pont expiré avant le dernier fichier.
  const last = `/files/${names[names.length - 1]}`;
  const w4 = createWorld();
  r = await runUi(w4, cached({ [last]: refuse }));
  check("pont expiré : repli manuel + message", r.ok === false && r.ui.el("manual").hidden === false &&
    /expiré/.test(text()), text());

  // 5. Mêmes contrôles qu'un fichier choisi.
  const bad = clone(expected[0]); bad.schema = 2;
  const w5 = createWorld();
  r = await runUi(w5, cached({ "/files/bundle.json": async () => new Response(JSON.stringify(bad)) }));
  check("schéma inconnu refusé", r.ok === false && /schéma/.test(text()) && w5.page.children.length === 0, text());
  const w6 = createWorld();
  r = await runUi(w6, cached({ "/files/bundle.json": async () => new Response("x", { status: 404 }) }));
  check("fichier refusé (404) : repli manuel", r.ok === false && r.ui.el("manual").hidden === false && w6.page.children.length === 0, text());
  const w7 = createWorld();
  r = await runUi(w7, cached({ "/session": async () => new Response(JSON.stringify({ schema: 1, site: "x", pages: 1, files: [{ name: "../manifest.json", bytes: 1 }] })) }));
  check("session aux noms hors liste ignorée", r.ok === false && w7.page.children.length === 0);
}

try {
  if (mode === "bridge") await scenarioBridge(); else if (mode === "perf") await scenarioPerf(); else if (mode === "links") await scenarioLinks(); else await scenarioReal();
} catch (error) {
  check("exception inattendue du harnais", false, error && error.stack);
}
process.stdout.write(JSON.stringify({
  results, elapsed_ms: Date.now() - started
}));
process.exit(results.every(r => r.ok) ? 0 : 1);
