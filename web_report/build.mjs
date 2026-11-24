import { build } from "esbuild";
import {
  readFile, writeFile, mkdir, copyFile, access
} from "node:fs/promises";
import path from "node:path";
import { fileURLToPath } from "node:url";

const directory = path.dirname(fileURLToPath(import.meta.url));
const root = path.resolve(directory, "..");
const target = path.join(root, "templates", "site_report.html");

async function buildReport() {
const result = await build({
  entryPoints: [path.join(directory, "report.jsx")],
  bundle: true,
  write: false,
  outdir: path.join(directory, "dist"),
  format: "iife",
  platform: "browser",
  target: ["es2020"],
  minify: true,
  define: { "process.env.NODE_ENV": '"production"' }
});

const javascript = result.outputFiles.find(file =>
  file.path.endsWith(".js")
).text;
const css = result.outputFiles.find(file =>
  file.path.endsWith(".css")
)?.text || "";

try {
  await access(target);
  let number = 1;
  let checkpoint;

  while (true) {
    checkpoint = path.join(
      root, "data", "saves",
      `SAUVEGARDE_${String(number).padStart(3, "0")}`
    );
    try {
      await mkdir(checkpoint, { recursive: false });
      break;
    } catch (error) {
      if (error.code !== "EEXIST" && error.code !== "ENOENT") throw error;
      if (error.code === "ENOENT") {
        await mkdir(path.dirname(checkpoint), { recursive: true });
        continue;
      }
      number += 1;
    }
  }

  await copyFile(target, path.join(checkpoint, "site_report.html"));
  await writeFile(
    path.join(checkpoint, "metadata.json"),
    JSON.stringify({
      reason: "Avant remplacement du template par React Flow",
      created_at: new Date().toISOString(),
      tests: "non exécutés par le build"
    }, null, 2)
  );
} catch (error) {
  if (error.code !== "ENOENT") throw error;
}

await mkdir(path.dirname(target), { recursive: true });

const html = `<!doctype html>
<html lang="fr">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy"
content="default-src 'none'; img-src 'self' file: data:;
style-src 'unsafe-inline'; script-src 'unsafe-inline';
base-uri 'none'; object-src 'none'; form-action 'none'">
<title>Web Capture — React Flow</title>
<style>${css.replace(/<\/style/gi, "<\\/style")}</style>
</head>
<body>
<div id="root"></div>
<script type="application/json" id="report-data">__WEB_CAPTURE_DATA__</script>
<script>${javascript.replace(/<\/script/gi, "<\\/script")}</script>
</body>
</html>`;

await writeFile(target, html, "utf8");
console.log(`Template React Flow créé : ${target}`);
}

// Cible « web_map » : assets livrés dans templates/web_map (aucun effet de bord
// hors de ce dossier, pas de sauvegarde dans data/saves).
async function buildWebMap() {
  const out = path.join(root, "templates", "web_map");
  const built = await build({
    entryPoints: [path.join(directory, "webmap.jsx")],
    bundle: true,
    write: false,
    outdir: path.join(directory, "dist-webmap"),
    format: "iife",
    platform: "browser",
    target: ["es2020"],
    minify: true,
    legalComments: "none",
    define: { "process.env.NODE_ENV": '"production"' }
  });
  const pick = ext => built.outputFiles.find(f => f.path.endsWith(ext));
  const js = pick(".js");
  const style = pick(".css");
  if (!js || !style) throw new Error("Build web_map incomplet (js/css)");
  await mkdir(out, { recursive: true });
  await writeFile(path.join(out, "app.js"), js.text, "utf8");
  await writeFile(path.join(out, "app.css"), style.text, "utf8");
  console.log(`Assets web_map créés : ${out}`);
}

// Usage : node build.mjs [report] [webmap] ; sans argument : les deux cibles.
const requested = process.argv.slice(2);
const targets = requested.length ? requested : ["report", "webmap"];
for (const name of targets) {
  if (name !== "report" && name !== "webmap") {
    throw new Error(`Cible inconnue : ${name}`);
  }
}
if (targets.includes("report")) await buildReport();
if (targets.includes("webmap")) await buildWebMap();
