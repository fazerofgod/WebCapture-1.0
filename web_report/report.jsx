import React, { useMemo, useState } from "react";
import { createRoot } from "react-dom/client";
import {
  ReactFlow, Background, Controls, MiniMap,
  Handle, Position, useNodesState
} from "@xyflow/react";
import "@xyflow/react/dist/style.css";

const report = JSON.parse(
  document.getElementById("report-data").textContent
);

const styles = `
*{box-sizing:border-box}
body{margin:0;background:#f6f5f1;color:#29253b;
font-family:system-ui,-apple-system,sans-serif}
button,input,select{font:inherit}
button,a.button{padding:10px 14px;border:1px solid #dfdbea;
border-radius:10px;background:white;color:#514584;cursor:pointer;
text-decoration:none}
header{padding:24px 30px;background:white;border-bottom:1px solid #e6e1ee}
h1{font-size:27px;letter-spacing:-1px;margin:7px 0}
small,.muted{color:#797286}
.toolbar{display:flex;gap:9px;padding:16px 30px;flex-wrap:wrap}
input,select{padding:10px;border:1px solid #dfdbea;border-radius:9px}
input[type=search]{flex:1;min-width:210px}
.workspace{display:grid;grid-template-columns:minmax(0,1fr) 300px;
height:72vh;min-height:500px}
aside{padding:20px;background:white;overflow:auto;border-left:1px solid #e6e1ee}
aside p,aside li{font-size:12px;line-height:1.6;overflow-wrap:anywhere}
a{color:#6954cc;overflow-wrap:anywhere}
.card{width:260px;min-height:184px;padding:13px;background:white;
border:1px solid #e0dbea;border-top:5px solid var(--branch);
border-radius:13px;box-shadow:0 7px 20px #2820360c}
.card img{width:100%;height:65px;object-fit:cover;object-position:top;border-radius:5px}
.card h3{font-size:12px;line-height:1.4;margin:8px 0;
display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}
.card a{font-size:9px;display:block;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.badge{font-size:10px;color:#77658b;margin-top:8px}
.gallery{display:grid;grid-template-columns:repeat(auto-fill,minmax(250px,1fr));
gap:20px;padding:24px 30px}
.gallery article{background:white;border:1px solid #e4deeb;border-radius:14px;overflow:hidden}
.gallery img{width:100%;height:220px;object-fit:cover;object-position:top}
.gallery .body{padding:16px}
.gallery h2{font-size:16px}
.gallery p{font-size:12px;overflow-wrap:anywhere}
.notice{margin:10px 30px;padding:12px;background:#fff3d5;
border-radius:10px;font-size:12px;line-height:1.6}
pre{white-space:pre-wrap;overflow-wrap:anywhere;font-size:11px}
@media(max-width:850px){.workspace{grid-template-columns:1fr}aside{max-height:300px}}
`;

const names = {
  success: "Analysée", error: "Erreur", capture_error: "Capture en erreur",
  blocked: "Bloquée", external: "Redirection externe",
  resource: "Ressource non HTML", pending: "En attente",
  duplicate: "Redirection", not_analyzed: "Non analysée"
};

function label(item) {
  return item.screenshot || item.screenshot_href
    ? "Capturée"
    : names[item.status] || item.status;
}

function Card({ data }) {
  return <div className="card" style={{ "--branch": data.color }}>
    <Handle type="target" position={Position.Top} />
    {data.thumbnail && <img src={data.thumbnail} alt="" />}
    <h3>{data.title}</h3>
    <a className="nodrag" href={data.url} target="_blank" rel="noreferrer">
      {data.url}
    </a>
    <div className="badge">{label(data)}</div>
    <Handle type="source" position={Position.Bottom} />
  </div>;
}

const nodeTypes = { page: Card };

function download(value) {
  const blob = new Blob([JSON.stringify(value, null, 2)], {
    type: "application/json"
  });
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = "architecture_positions.json";
  anchor.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

function App() {
  const [view, setView] = useState("map");
  const [query, setQuery] = useState("");
  const [status, setStatus] = useState("all");
  const [cross, setCross] = useState(false);
  const [selected, setSelected] = useState(null);
  const [nodes, , onNodesChange] = useNodesState(
    report.nodes.map(node => ({
      id: node.id,
      type: "page",
      position: { x: node.x, y: node.y },
      data: node
    }))
  );

  function matches(item) {
    const problem = ["error", "capture_error", "blocked"].includes(item.status);
    if (status === "problems" && !problem) return false;
    if (status === "captures" && !(item.screenshot || item.screenshot_href)) {
      return false;
    }
    return `${item.title} ${item.url} ${item.error || ""} ${label(item)}`
      .toLowerCase().includes(query.toLowerCase());
  }

  const visibleNodes = useMemo(() => nodes.map(node => ({
    ...node,
    style: { opacity: matches(node.data) ? 1 : 0.18 }
  })), [nodes, query, status]);

  const edges = report.edges
    .filter(edge => edge.kind === "tree" || cross)
    .map((edge, index) => ({
      id: `edge-${index}`,
      source: edge.source,
      target: edge.target,
      type: "smoothstep",
      style: {
        stroke: edge.kind === "tree" ? "#b9b0cf" : "#c8bedb",
        strokeDasharray: edge.kind === "tree" ? undefined : "5 6",
        opacity: edge.kind === "tree" ? 1 : 0.5
      }
    }));

  const related = selected
    ? report.edges.filter(edge =>
        edge.source === selected.id || edge.target === selected.id
      )
    : [];

  const records = report.records.filter(matches);
  const captures = report.records.filter(record => record.screenshot).length;

  return <>
    <style>{styles}</style>
    <header>
      <small>WEB CAPTURE / SITE MAPPING STUDIO</small>
      <h1>Chaque page. Chaque connexion.</h1>
      <div className="muted">
        {report.nodes.length} pages représentées · {captures} captures ·{" "}
        {report.edges.filter(edge => edge.observed).length} relations observées
      </div>
    </header>

    <div className="notice">
      {report.metadata.scope}{" "}
      {report.metadata.not_analyzed} destination(s) non analysée(s).{" "}
      {report.metadata.historical_sources_without_links} page(s) historique(s)
      sans collecte complète de leurs liens.
    </div>

    <nav className="toolbar">
      <button onClick={() => setView("map")}>Cartographie</button>
      <button onClick={() => setView("gallery")}>Galerie complète</button>
      <input type="search" placeholder="Titre, URL, erreur…"
        value={query} onChange={event => setQuery(event.target.value)} />
      <select value={status} onChange={event => setStatus(event.target.value)}>
        <option value="all">Tout</option>
        <option value="problems">Erreurs + bloquées</option>
        <option value="captures">Avec capture</option>
      </select>
      <label>
        <input type="checkbox" checked={cross}
          onChange={event => setCross(event.target.checked)} />
        Liens transversaux
      </label>
      <button onClick={() => download({
        ...report,
        nodes: nodes.map(node => ({
          ...node.data, x: node.position.x, y: node.position.y
        }))
      })}>Exporter les positions</button>
      <a className="button" href="architecture.svg" download>SVG</a>
    </nav>

    {view === "map" ? <section className="workspace">
      <ReactFlow
        nodes={visibleNodes}
        edges={edges}
        nodeTypes={nodeTypes}
        onNodesChange={onNodesChange}
        onNodeClick={(_, node) => setSelected(node.data)}
        nodesConnectable={false}
        fitView
        minZoom={0.02}
        maxZoom={2}
      >
        <Background color="#d8d0e5" gap={22} />
        <Controls />
        <MiniMap pannable zoomable nodeColor={node => node.data.color} />
      </ReactFlow>
      <aside>
        {selected ? <>
          <small>PAGE SÉLECTIONNÉE</small>
          <h2>{selected.title}</h2>
          <p><a href={selected.url} target="_blank" rel="noreferrer">
            {selected.url}
          </a></p>
          <p>{label(selected)}</p>
          {selected.screenshot && <p>
            <a href={selected.screenshot} target="_blank" rel="noreferrer">
              Ouvrir le screenshot
            </a>
          </p>}
          {selected.error && <pre>{selected.error}</pre>}
          <h3>Relations</h3>
          <ul>{related.map((edge, index) => <li key={index}>
            {edge.source === selected.id ? "Vers " : "Depuis "}
            <a href={
              edge.source === selected.id ? edge.target : edge.source
            } target="_blank" rel="noreferrer">
              {edge.source === selected.id ? edge.target : edge.source}
            </a>
          </li>)}</ul>
        </> : <p>Sélectionnez une carte pour consulter sa page et ses relations.</p>}
      </aside>
    </section> : <section className="gallery">
      {records.map((record, index) => <article key={index}>
        {record.thumbnail_href && <a href={record.screenshot_href}
          target="_blank" rel="noreferrer">
          <img src={record.thumbnail_href} alt={record.title} loading="lazy" />
        </a>}
        <div className="body">
          <h2>{record.title}</h2>
          <p>Niveau {record.depth} · {label(record)}</p>
          <p><a href={record.url} target="_blank" rel="noreferrer">
            {record.url}
          </a></p>
          {record.screenshot_href && <p>
            <a href={record.screenshot_href} target="_blank" rel="noreferrer">
              Ouvrir la capture ↗
            </a>
          </p>}
          {record.error && <pre>{record.error}</pre>}
        </div>
      </article>)}
    </section>}
  </>;
}

createRoot(document.getElementById("root")).render(<App />);
