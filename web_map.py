"""Export d'un pack portable hors ligne « Web_Map » (HTML + assets).

Le pack contient une application (carte en rendu Canvas 2D, d3-zoom) livrée pré-compilée
(``templates/web_map/app.js`` et ``app.css``), les données dans
``assets/data.js`` (``window.__WEB_MAP__ = {...};`` : compatible ``file://``),
des copies JPG (cartes, aperçus, tranches), ``assets/links.js`` (liens
transversaux) et un classeur Excel. Les PNG sources ne sont jamais
modifiés ; aucune écriture n'est faite dans le dossier du run hors de
``exports/`` (ni du tout si ``destination_root`` est fourni).
"""

from __future__ import annotations

import dataclasses
import hashlib
import html
import json
import re
import shutil
import warnings as pywarnings
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

from PIL import Image

from crawl_assets import safe_path
from crawl_diagnostics import redact_text
from crawl_state import read_manifest
from image_optimize import (
    DEFAULT_QUALITY, CompressionReport, check_quality, thumbnail_derivative,
    tile_derivatives,
)
from link_rules import (  # noqa: F401 - noms ré-exportés
    MENU_MIN_SOURCES, MENU_RATIO, MENU_ZONES, MenuRule, edge_context,
    read_manifest_edges,
)
from site_map import build_site_map, valid_web_url
from xlsx_export import write_site_workbook

TEMPLATE_DIR = Path(__file__).resolve().parent / "templates" / "web_map"
ASSET_FILES = ("app.js", "app.css")
UNANALYZED = {"pending", "not_analyzed"}
EXIT_KINDS = {
    "form": "form",
    "redirect": "redirect",
    "external_link": "external",
    "new_window": "new_window",
}
MAX_ITEMS_PER_EDGE = 10

CSP = (
    "default-src 'none'; img-src 'self'; style-src 'self' 'unsafe-inline'; "
    "script-src 'self'; connect-src 'none'; font-src 'none'; "
    "base-uri 'none'; object-src 'none'; form-action 'none'"
)


@dataclass
class WebMapResult:
    path: Path
    index_html: Path
    report: CompressionReport
    stats: dict
    warnings: list = field(default_factory=list)


def _text(value) -> str:
    """Chaîne affichable : toujours masquée."""
    return redact_text("" if value is None else str(value))


def _fmt_size(n: float) -> str:
    if n < 1024:
        return f"{int(n)} o"
    if n < 1024 ** 2:
        return f"{n / 1024:.1f} Ko".replace(".", ",")
    return f"{n / 1024 ** 2:.2f} Mo".replace(".", ",")


def safe_json_script(value) -> str:
    """JSON incorporable dans un <script> (ou un .js) sans rupture possible."""
    payload = json.dumps(
        value, ensure_ascii=True, allow_nan=False, separators=(",", ":")
    )
    return (
        payload.replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("&", "\\u0026")
        .replace(" ", "\\u2028")
        .replace(" ", "\\u2029")
    )


def _image_id(url: str) -> str:
    return hashlib.sha256(url.encode("utf-8")).hexdigest()[:16]


def _domain(config_url, fallback) -> str:
    for candidate in (config_url, fallback):
        try:
            host = urlsplit(candidate or "").hostname
        except ValueError:
            host = None
        if host:
            slug = re.sub(r"[^a-z0-9.-]+", "_", host.lower()).strip("._-")
            if slug:
                return slug[:60]
    return "site"


def _create_unique_dir(parent: Path, base: str) -> Path:
    parent.mkdir(parents=True, exist_ok=True)
    number = 1
    while True:
        name = base if number == 1 else f"{base}_{number}"
        candidate = parent / name
        try:
            candidate.mkdir(exist_ok=False)
            return candidate
        except FileExistsError:
            number += 1


def _as_dict(record) -> dict:
    if dataclasses.is_dataclass(record) and not isinstance(record, type):
        return dataclasses.asdict(record)
    return dict(record)


def _clean_records(run_dir: Path, records, warnings) -> list:
    """Écarte les enregistrements inutilisables et les chemins douteux."""
    cleaned = []
    for raw in records:
        record = _as_dict(raw)
        if not valid_web_url(str(record.get("url", ""))):
            warnings.append("Enregistrement ignoré : URL non HTTP(S).")
            continue
        record.setdefault("title", "")
        record.setdefault("depth", 0)
        record.setdefault("status", "success")
        for key in ("screenshot", "thumbnail"):
            relative = record.get(key)
            if not relative:
                continue
            try:
                safe_path(run_dir, relative)
            except (ValueError, OSError):
                warnings.append(f"Chemin d'image refusé ({key}).")
                record[key] = None
        cleaned.append(record)
    return cleaned


CARD_SIZE = (260, 160)
PREVIEW_WIDTH = 480
PREVIEW_MAX_HEIGHT = 720
TILE_HEIGHT = 1600
IMAGE_DIRS = ("cards", "previews", "tiles")


def _image_size(path: Path):
    try:
        with pywarnings.catch_warnings():
            pywarnings.simplefilter("ignore", Image.DecompressionBombWarning)
            with Image.open(path) as img:  # en-tête seul, pas de décodage
                return img.size
    except Exception:
        return None


def _convert_images(run_dir, pack, records, quality, include_full,
                    progress, warnings):
    """Crée cartes, aperçus et tranches JPG.

    Retourne ({url: entrée}, rapport, nb pages avec tranches, nb cartes).
    """
    report = CompressionReport(quality=quality)
    jobs = {}
    # Les enregistrements non « duplicate » ont priorité pour une même URL.
    ordered = sorted(records, key=lambda r: r["status"] == "duplicate")
    for record in ordered:
        url = record["url"]
        if url in jobs:
            continue
        relative = record.get("screenshot") or record.get("thumbnail")
        if relative:
            jobs[url] = relative

    assets = pack / "assets"
    images = {}
    total = len(jobs)
    full_count = card_count = 0
    for done, (url, relative) in enumerate(jobs.items(), start=1):
        entry = {"card": None, "preview": None, "tiles": [],
                 "img_w": None, "img_h": None}
        ident = _image_id(url)
        try:
            source = safe_path(run_dir, relative)
            if not source.is_file():
                warnings.append("Capture manquante : vignette de remplacement.")
                source = None
        except (ValueError, OSError):
            warnings.append("Capture refusée (chemin invalide).")
            source = None

        if source is not None:
            card = thumbnail_derivative(
                source, assets / "cards" / f"{ident}.jpg",
                max_width=CARD_SIZE[0], quality=quality,
                max_aspect=CARD_SIZE[1] / CARD_SIZE[0], root=run_dir,
            )
            preview = thumbnail_derivative(
                source, assets / "previews" / f"{ident}.jpg",
                max_width=PREVIEW_WIDTH, quality=quality,
                max_aspect=PREVIEW_MAX_HEIGHT / PREVIEW_WIDTH, root=run_dir,
            )
            if card.status == "failed" or not card.destination:
                warnings.append(f"Vignette impossible ({ident}) : {card.reason}")
            else:
                entry["card"] = _pack_relative(pack, card.destination)
                card_count += entry["card"] is not None
            if preview.status == "failed" or not preview.destination:
                if card.status != "failed":
                    warnings.append(
                        f"Aperçu impossible ({ident}) : {preview.reason}")
            else:
                entry["preview"] = _pack_relative(pack, preview.destination)
                if not include_full:
                    report.add(preview)
            if include_full:
                results = tile_derivatives(
                    source, assets / "tiles", ident, TILE_HEIGHT, quality,
                    root=run_dir,
                )
                if results[0].status == "failed":
                    warnings.append(
                        f"Capture illisible ({ident}) : {results[0].reason}")
                else:
                    height = 0
                    for result in results:
                        report.add(result)
                        size = _image_size(result.destination)
                        rel = _pack_relative(pack, result.destination)
                        if size is None or rel is None:
                            continue
                        entry["tiles"].append(
                            {"src": rel, "w": size[0], "h": size[1]})
                        height += size[1]
                        entry["img_w"] = size[0]
                    entry["img_h"] = height or None
                    full_count += bool(entry["tiles"])
            if entry["img_w"] is None:
                size = _image_size(source)
                if size:
                    entry["img_w"], entry["img_h"] = size
        images[url] = entry
        if progress is not None:
            try:
                progress(done, total)
            except Exception:  # un rappel défaillant ne doit pas casser l'export
                pass
    return images, report, full_count, card_count


def _pack_relative(pack: Path, written) -> str | None:
    """Chemin POSIX relatif au pack, ou None s'il en sortirait."""
    try:
        relative = Path(written).resolve().relative_to(pack.resolve())
        safe_path(pack, relative.as_posix())
    except (ValueError, OSError):
        return None
    return relative.as_posix()


def _http_status(record_chain, error):
    for hop in reversed(record_chain or []):
        status = hop.get("status") if isinstance(hop, dict) else None
        if isinstance(status, int) and not isinstance(status, bool):
            return status
    match = re.search(r"(?i)(?:http|statut|status)\D{0,3}([1-5]\d\d)\b", error)
    return int(match.group(1)) if match else None


F_MENU, F_HIDDEN, F_OBSERVED, F_NEW_WINDOW = 1, 2, 4, 8
KIND_CODES = {"redirect": 2, "form": 3, "external": 4, "new_window": 5}


_read_manifest_edges = read_manifest_edges
_edge_context = edge_context


def _build_data(graph, records, images, quality, stats_hint,
                manifest_edges=()):
    """Données v2 compactes et masquées.

    Retourne (data, cross, links) : ``cross`` = liste plate d'entiers pour
    links.js ; ``links`` = liste de dicts (pour l'export Excel).
    """
    alias = {}
    for record in records:
        requested = record.get("requested_url")
        if requested and record["status"] in {
            "success", "capture_error", "duplicate"
        }:
            for key, value in (
                (requested, record["url"]),
                (_text(requested), _text(record["url"])),
            ):
                alias.setdefault(key, value)

    ids = {}
    for index, node in enumerate(graph["nodes"]):
        ids[node["url"]] = index
        ids.setdefault(_text(node["url"]), index)

    def resolve(url):
        seen = set()
        while url in alias and url not in seen:
            seen.add(url)
            url = alias[url]
        return ids.get(url)

    count = len(graph["nodes"])
    parent = [-1] * count
    pairs = []  # (s, t, tree?, observed?)
    for edge in graph["edges"]:
        s, t = ids.get(edge["source"]), ids.get(edge["target"])
        if s is None or t is None or s == t:
            continue
        is_tree = edge["kind"] == "tree"
        if is_tree:
            parent[t] = s
        pairs.append((s, t, is_tree, bool(edge.get("observed"))))

    root = ids.get(graph.get("root"), 0 if count else -1)

    def branch_of(index):
        if index == root:
            return -1
        current = index
        for _ in range(count + 1):
            up = parent[current]
            if up == root:
                return current
            if up < 0:
                return -1
            current = up
        return -1

    deg_in = [0] * count
    deg_out = [0] * count
    for s, t, _tree, _obs in pairs:
        deg_out[s] += 1
        deg_in[t] += 1

    nodes = []
    for index, node in enumerate(graph["nodes"]):
        image = images.get(node["url"]) or {}
        error = _text(node.get("error"))
        chain = [
            {"url": _text(hop.get("url")),
             "status": hop.get("status")
             if isinstance(hop.get("status"), int) else None}
            for hop in node.get("redirect_chain") or []
            if isinstance(hop, dict)
        ]
        depth = node.get("depth")
        if not isinstance(depth, int) or isinstance(depth, bool):
            depth = node.get("layout_depth", 0)
        nodes.append({
            "id": f"n{index}",
            "url": _text(node["url"]),
            "title": _text(node.get("title") or node["url"]),
            "status": str(node.get("status", "")),
            "http": _http_status(node.get("redirect_chain"), error),
            "depth": max(0, int(depth)),
            "parent": parent[index],
            "branch": branch_of(index),
            "color": node.get("color", "#7562e8"),
            "card": image.get("card"),
            "preview": image.get("preview"),
            "tiles": image.get("tiles") or [],
            "img_w": image.get("img_w"),
            "img_h": image.get("img_h"),
            "error": error,
            "analyzed": node.get("status") not in UNANALYZED,
            "via": [str(v) for v in node.get("discovered_via") or []],
            "chain": chain,
            "forms": [
                {
                    "method": str(form.get("method", "GET")),
                    "action": _text(form.get("action")),
                    "field_count": int(form.get("field_count") or 0),
                    "has_password": bool(form.get("has_password")),
                    "internal": bool(form.get("internal")),
                }
                for form in node.get("forms") or []
                if isinstance(form, dict)
            ],
            "deg_in": deg_in[index],
            "deg_out": deg_out[index],
        })

    context = _edge_context(manifest_edges, resolve)
    link_context = any(
        c["zones"] is not None or c["visible"] is not None
        for c in context.values()
    )

    menu_rule = MenuRule(pairs, count)

    cross, cross_links = [], []
    counts = {"tree": 0, "cross": 0, "menu": 0, "menu_hidden": 0,
              "redirect": 0, "form": 0, "external": 0, "new_window": 0}
    tree_links = []
    for s, t, is_tree, observed in pairs:
        if is_tree:
            counts["tree"] += 1
            tree_links.append({"source": s, "target": t, "kind": "tree"})
            continue
        info = context.get((s, t)) or {}
        zones = info.get("zones")
        visible = info.get("visible")
        menu, hidden = menu_rule.classify(s, t, info)
        new_window = bool(info.get("new_window"))
        flags = ((F_MENU if menu else 0) | (F_HIDDEN if hidden else 0)
                 | (F_OBSERVED if observed else 0)
                 | (F_NEW_WINDOW if new_window else 0))
        cross.extend((s, t, flags))
        counts["cross"] += 1
        counts["menu"] += menu
        counts["menu_hidden"] += hidden
        cross_links.append({
            "source": s, "target": t, "kind": "cross", "menu": menu,
            "menu_hidden": hidden, "new_window": new_window,
            "zones": sorted(zones) if zones else [], "visible": visible,
        })

    exit_ids = {}
    aggregated = {}
    for item in graph.get("exits", []):
        kind = EXIT_KINDS.get(item.get("kind"))
        source = resolve(item.get("source", ""))
        if kind is None or source is None:
            continue
        target_url = item.get("target", "")
        target = None if kind == "external" else resolve(target_url)
        if target == source:
            continue
        if target is None:
            try:
                host = urlsplit(target_url).hostname or "(inconnu)"
            except ValueError:
                host = "(inconnu)"
            target = count + exit_ids.setdefault(host, len(exit_ids))
        entry = aggregated.setdefault(
            (source, target, kind),
            {"s": source, "t": target, "k": kind, "n": 0, "items": []},
        )
        entry["n"] += 1
        pair = {"u": _text(target_url), "l": _text(item.get("label"))}
        if (len(entry["items"]) < MAX_ITEMS_PER_EDGE
                and pair not in entry["items"]):
            entry["items"].append(pair)

    edges, edge_items, light_links = [], {}, []
    exit_counts = {}
    for group, entry in enumerate(aggregated.values()):
        edges.extend((entry["s"], entry["t"], KIND_CODES[entry["k"]], 0,
                      entry["n"]))
        edge_items[str(group)] = entry["items"]
        counts[entry["k"]] += 1
        if entry["t"] >= count:
            exit_counts[entry["t"]] = exit_counts.get(entry["t"], 0) + entry["n"]
        light_links.append({
            "source": entry["s"], "target": entry["t"], "kind": entry["k"],
            "target_url": entry["items"][0]["u"] if entry["items"] else "",
        })
    exits = [
        {"host": _text(host), "n": exit_counts.get(count + i, 0)}
        for host, i in exit_ids.items()
    ]

    data = {
        "meta": {
            "format": 2,
            "site": stats_hint["domain"],
            "root": root,
            "generated_at": stats_hint["generated_at"],
            "pages": count,
            "quality": quality,
            "link_context": link_context,
            "counts": counts,
            "excel": None,
            "links_file": "assets/links.js",
        },
        "nodes": nodes,
        "exits": exits,
        "edges": edges,
        "edge_items": edge_items,
    }
    return data, cross, tree_links + cross_links + light_links


def _index_html(title: str) -> str:
    return f"""<!doctype html>
<html lang="fr">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="{CSP}">
<title>{html.escape(title)}</title>
<link rel="stylesheet" href="assets/app.css">
</head>
<body>
<div id="root"></div>
<noscript>Cette carte nécessite JavaScript (aucun serveur ni connexion requis).</noscript>
<script src="assets/data.js"></script>
<script src="assets/app.js"></script>
</body>
</html>
"""


def _readme(domain, generated_at, quality, include_full, stats, report) -> str:
    images = (
        "cartes (assets/cards), aperçus (assets/previews) et captures "
        "complètes en tranches JPG (assets/tiles)"
        if include_full else
        "cartes (assets/cards) et aperçus (assets/previews) uniquement"
    )
    excel = (
        f"- {stats['excel']} : classeur Excel (3 feuilles : Arborescence, Pages, Liens)\n"
        if stats.get("excel") else ""
    )
    return f"""WEB MAP — {domain}
Généré le : {generated_at}
Qualité JPEG : {quality}

COMMENT OUVRIR
Double-cliquez sur index.html (navigateur récent : Chrome, Edge, Firefox,
Safari). Aucun serveur, aucune installation, aucune connexion requise : tout
fonctionne hors ligne depuis ce dossier. Conservez le dossier assets/ à côté
de index.html.

CONTENU
- index.html : page d'ouverture (onglets Carte et Galerie)
- assets/app.js, assets/app.css : application (carte Canvas 2D, d3-zoom ; interface React), sans dépendance externe
- assets/data.js : données du site (pages, relations, sorties)
- assets/links.js : liens transversaux (chargé à la demande)
- {images}
{excel}
- compression_report.txt : détail de la compression
- LISEZMOI.txt : ce fichier

CHIFFRES
Pages représentées : {stats['pages']}
Images : {stats['images']} (cartes : {stats['thumbnails']})
Poids des captures avant (PNG) : {_fmt_size(stats['images_before'])}
Poids des captures après (JPG) : {_fmt_size(stats['images_after'])}
Gain : {stats['saved_percent']:.1f} %
Poids total du pack (environ) : {_fmt_size(stats['pack_bytes'])}

RAPPORT DE COMPRESSION
{report.format_report()}

LIMITES
- La carte montre les pages et liens effectivement découverts : elle ne
  garantit pas l'exhaustivité du site.
- Les images sont des COPIES JPG : les captures PNG d'origine ne sont pas
  modifiées. Une capture manquante ou illisible est remplacée par un cadre vide.
- Les valeurs de formulaires ne sont jamais enregistrées ; les en-têtes, jetons
  et paramètres sensibles connus sont masqués. Un lien masqué peut ne plus
  ouvrir la page exacte.
- Les liens « Ouvrir la page » pointent vers le site en ligne (connexion
  nécessaire) et s'ouvrent dans un nouvel onglet ; seuls les liens http(s)
  sont cliquables.
- Les positions déplacées dans la carte ne sont pas sauvegardées dans le pack :
  utilisez « Exporter les positions » (fichier JSON téléchargé).
"""


def _pack_bytes(pack: Path) -> int:
    return sum(p.stat().st_size for p in pack.rglob("*") if p.is_file())


def create_web_map(run_dir, records=None, destination_root=None,
                   quality=DEFAULT_QUALITY, include_full_images=True,
                   progress=None, include_excel=True) -> WebMapResult:
    """Crée un pack Web_Map portable et retourne un ``WebMapResult``.

    ``records`` : liste de dicts (ou PageRecord) ; sinon lecture du manifeste en
    lecture seule. ``progress(done, total)`` est appelé après chaque page
    traitée (utilisable depuis un thread de travail). Le dossier créé est
    toujours nouveau (suffixe ``_2``, ``_3``... en cas de collision).
    ``include_excel`` ajoute ``Web_Map_<site>.xlsx`` à la racine du pack.
    Format des données : ``docs/WEB_MAP_FORMAT.md`` (v2).
    """
    check_quality(quality)
    run_dir = Path(run_dir)
    for name in ASSET_FILES:
        if not (TEMPLATE_DIR / name).is_file():
            raise FileNotFoundError(
                f"Asset manquant : {TEMPLATE_DIR / name} "
                "(exécuter `node web_report/build.mjs webmap`)."
            )

    warnings: list = []
    config_url = None
    if records is None:
        manifest = read_manifest(run_dir, read_only=True)
        records = manifest["pages"]
        config_url = manifest.get("config", {}).get("url")
    records = _clean_records(run_dir, records, warnings)
    graph = build_site_map(run_dir, records)

    now = datetime.now()
    domain = _domain(config_url or graph.get("root"), graph.get("root"))
    generated_at = now.strftime("%Y-%m-%d %H:%M:%S")
    root = Path(destination_root) if destination_root else run_dir / "exports"
    pack = _create_unique_dir(
        root, f"Web_Map_{domain}_{now.strftime('%Y%m%d-%H%M%S')}"
    )

    try:
        assets = pack / "assets"
        for name in IMAGE_DIRS:
            (assets / name).mkdir(parents=True)
        images, report, full_count, card_count = _convert_images(
            run_dir, pack, records, quality, include_full_images,
            progress, warnings,
        )
        data, cross, links = _build_data(
            graph, records, images, quality,
            {"domain": domain, "generated_at": generated_at},
            _read_manifest_edges(run_dir),
        )
        if include_excel:
            excel_name = f"Web_Map_{domain}.xlsx"
            try:
                write_site_workbook(pack / excel_name, data, links=links)
                data["meta"]["excel"] = excel_name
            except Exception as exc:  # l'Excel est un bonus : le pack reste valide
                warnings.append(f"Export Excel impossible : {type(exc).__name__}")
        for name in ASSET_FILES:
            shutil.copyfile(TEMPLATE_DIR / name, assets / name)
        (assets / "data.js").write_text(
            f"window.__WEB_MAP__ = {safe_json_script(data)};\n",
            encoding="utf-8",
        )
        (assets / "links.js").write_text(
            f"window.__WEB_MAP_LINKS__ = {safe_json_script({'cross': cross})};\n",
            encoding="utf-8",
        )
        (pack / "index.html").write_text(
            _index_html(f"Web Map — {domain}"), encoding="utf-8"
        )
        (pack / "compression_report.txt").write_text(
            f"Web Map {domain} - {generated_at}\n"
            f"{report.format_report()}\n", encoding="utf-8",
        )

        stats = {
            "pages": len(data["nodes"]),
            "images": full_count,
            "thumbnails": card_count,
            "excel": data["meta"]["excel"],
            "images_before": report.total_before,
            "images_after": report.total_after,
            "saved_percent": round(report.saved_percent, 1),
            "pack_bytes": 0,
            "quality": quality,
        }
        readme = pack / "LISEZMOI.txt"
        for _ in range(2):  # le poids total inclut ce fichier : 2e passe
            readme.write_text(
                _readme(domain, generated_at, quality, include_full_images,
                        stats, report), encoding="utf-8",
            )
            stats["pack_bytes"] = _pack_bytes(pack)
    except BaseException:
        shutil.rmtree(pack, ignore_errors=True)
        raise

    return WebMapResult(
        path=pack, index_html=pack / "index.html", report=report,
        stats=stats, warnings=warnings,
    )
