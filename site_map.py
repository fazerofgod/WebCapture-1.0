"""Construction du graphe, disposition de l'arbre et rapport HTML."""

from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from pathlib import Path
from urllib.parse import quote, urlsplit

from crawl_diagnostics import redact_text

PALETTE = (
    "#7562e8",
    "#159c90",
    "#dc8a3a",
    "#d86b91",
    "#4e8dd3",
    "#8b9c3d",
)
CARD_WIDTH = 260
STATUS_LABELS = {"degraded": "Capture dégradée"}
CARD_HEIGHT = 184
COLUMN_GAP = 310
ROW_GAP = 260
MAX_EXITS = 5000
EXIT_LABEL_LIMIT = 200


def clean_forms(forms):
    """Formulaires masqués (action) pour toute sortie texte."""
    return [
        {**form, "action": redact_text(str(form.get("action", "")))}
        for form in forms or []
        if isinstance(form, dict)
    ]


def clean_chain(chain):
    """Chaîne de redirection : URL masquées, ordre conservé."""
    return [
        {**hop, "url": redact_text(str(hop.get("url", "")))}
        for hop in chain or []
        if isinstance(hop, dict)
    ]


def valid_web_url(value: str) -> bool:
    """N'autorise que les destinations HTTP(S) sans identifiants."""
    try:
        parts = urlsplit(value)
        return (
            parts.scheme in {"http", "https"}
            and bool(parts.hostname)
            and parts.username is None
            and parts.password is None
        )
    except ValueError:
        return False


def local_href(root: Path, relative: str | None) -> str | None:
    """Valide et encode un chemin local utilisé par le rapport."""
    if not relative:
        return None

    path = Path(relative)
    candidate = (root / path).resolve()
    if path.is_absolute() or not candidate.is_relative_to(root.resolve()):
        raise ValueError(f"Asset hors du dossier de sortie : {relative}")

    return quote(path.as_posix(), safe="/-._~")


def build_exits(manifest, gallery_records, nodes, canonical):
    """Sorties de présentation (jamais des edges du graphe).

    kind : 'form' (action d'un formulaire), 'redirect' (première URL de la
    chaîne -> dernière destination), 'external_link' (lien hors périmètre),
    'new_window' (lien target=_blank, interne ou externe). Tout est masqué.
    """
    exits = []

    def add(source, kind, target, label=""):
        if len(exits) >= MAX_EXITS:
            return
        exits.append({
            "source": redact_text(str(source)),
            "kind": kind,
            "target": redact_text(str(target)),
            "label": redact_text(str(label or ""))[:EXIT_LABEL_LIMIT],
        })

    for record in gallery_records:
        source = canonical(record["url"])
        for form in record.get("forms", []):
            parts = [
                form.get("method", "GET"),
                f"{form.get('field_count', 0)} champ(s)",
                "interne" if form.get("internal") else "externe",
            ]
            if form.get("has_password"):
                parts.append("mot de passe")
            add(source, "form", form.get("action", ""), " · ".join(parts))
        chain = record.get("redirect_chain") or []
        if len(chain) >= 2 and chain[0].get("url") != chain[-1].get("url"):
            label = " → ".join(
                str(hop.get("status") if hop.get("status") is not None
                    else "non suivie")
                for hop in chain
            )
            add(chain[0]["url"], "redirect", chain[-1]["url"], label)

    for item in manifest.get("external_links", []):
        if not isinstance(item, dict) or not item.get("target"):
            continue
        source = canonical(str(item.get("source", "")))
        add(source, "external_link", item["target"], item.get("text", ""))
        if item.get("new_window"):
            add(source, "new_window", item["target"], item.get("text", ""))
    for edge in manifest.get("edges", []):
        if edge.get("new_window"):
            add(
                canonical(edge["source"]), "new_window",
                canonical(edge["target"]), edge.get("text", ""),
            )
    return exits


def build_site_map(root: Path, records: list[dict]) -> dict:
    """Construit le graphe depuis les résultats et le manifeste éventuel."""
    manifest_path = root / "manifest.json"
    manifest = {}

    if manifest_path.exists():
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

    aliases = {
        record["requested_url"]: record["url"]
        for record in records
        if record.get("requested_url")
        and record["status"] in {"success", "capture_error", "duplicate"}
    }

    def canonical(url):
        seen = set()
        while url in aliases and url not in seen:
            seen.add(url)
            next_url = aliases[url]
            if next_url == url:
                break
            url = next_url
        return url

    nodes = {}
    preferred = {}

    def add(url, status="not_analyzed"):
        url = canonical(url)
        if valid_web_url(url) and url not in nodes:
            nodes[url] = {
                "id": url,
                "url": url,
                "title": urlsplit(url).path or "Accueil",
                "status": status,
                "depth": None,
                "screenshot": None,
                "thumbnail": None,
                "error": "",
                "forms": [],
                "redirect_chain": [],
                "discovered_via": [],
            }
        return url

    for url in manifest.get("scheduled", []):
        add(url, "pending")

    gallery_records = []
    successful_sources = set()

    for record in records:
        clean = dict(record)
        clean["error"] = redact_text(record.get("error", "") or "")
        clean["forms"] = clean_forms(record.get("forms"))
        clean["redirect_chain"] = clean_chain(record.get("redirect_chain"))
        clean["discovered_via"] = list(record.get("discovered_via") or [])
        clean["screenshot_href"] = local_href(
            root, record.get("screenshot")
        )
        clean["thumbnail_href"] = local_href(
            root, record.get("thumbnail") or record.get("screenshot")
        )
        if not valid_web_url(record["url"]):
            raise ValueError("URL non HTTP(S) dans les résultats.")
        gallery_records.append(clean)

        url = add(record["url"])
        if url not in nodes:
            continue

        # Une redirection déjà traitée ne doit pas effacer la vraie page.
        if (
            record["status"] != "duplicate"
            or nodes[url]["status"] in {"pending", "not_analyzed"}
        ):
            nodes[url].update({
                "title": record["title"] or record["url"],
                "status": record["status"],
                "depth": record["depth"],
                "screenshot": clean["screenshot_href"],
                "thumbnail": clean["thumbnail_href"],
                "error": redact_text(record.get("error", "") or ""),
                "forms": clean["forms"],
                "redirect_chain": clean["redirect_chain"],
                "discovered_via": clean["discovered_via"],
            })

        parent = record.get("parent")
        if parent:
            parent = add(parent)
            if parent != url and parent in nodes:
                preferred.setdefault(url, parent)

        if record["status"] in {"success", "capture_error"}:
            successful_sources.add(url)

    observed = set()
    for edge in manifest.get("edges", []):
        source = add(edge["source"])
        target = add(edge["target"])
        if source in nodes and target in nodes:
            observed.add((source, target))
            if target != source:
                preferred.setdefault(target, source)

    configured_root = manifest.get("config", {}).get("url")
    root_url = canonical(configured_root) if configured_root else None
    if root_url not in nodes:
        root_url = next(iter(nodes), None)

    if root_url:
        preferred.pop(root_url, None)

    children = {url: [] for url in nodes}
    for child, parent in preferred.items():
        if child in nodes and parent in nodes:
            children[parent].append(child)

    # Parcours itératif : les cycles et liens multiples restent dans observed.
    seeds = []
    if root_url:
        seeds.append(root_url)
    seeds.extend(url for url in nodes if url not in preferred)
    seeds.extend(nodes)

    visited = set()
    tree = set()
    leaf_index = 0
    branch_index = 0

    for seed in seeds:
        if seed in visited:
            continue

        stack = [(seed, None, 0, branch_index, False)]
        branch_index += 1

        while stack:
            url, parent, level, branch, exiting = stack.pop()

            if exiting:
                attached = [
                    child for child in children[url]
                    if (url, child) in tree
                ]
                if attached:
                    nodes[url]["x"] = (
                        nodes[attached[0]]["x"]
                        + nodes[attached[-1]]["x"]
                    ) / 2
                else:
                    nodes[url]["x"] = 40 + leaf_index * COLUMN_GAP
                    leaf_index += 1
                continue

            if url in visited:
                continue

            visited.add(url)
            if parent is not None:
                tree.add((parent, url))

            nodes[url].update({
                "y": 40 + level * ROW_GAP,
                "layout_depth": level,
                "color": PALETTE[branch % len(PALETTE)],
            })
            stack.append((url, parent, level, branch, True))

            for index, child in reversed(list(enumerate(children[url]))):
                child_branch = (
                    index if level == 0 and url == root_url else branch
                )
                stack.append((child, url, level + 1, child_branch, False))

    edges = [
        {
            "source": source,
            "target": target,
            "kind": "tree" if (source, target) in tree else "cross",
            "observed": (source, target) in observed,
        }
        for source, target in sorted(tree | observed)
    ]

    captured_sources = {
        canonical(url)
        for url in manifest.get("links_captured_for", [])
    }
    missing_sources = successful_sources - captured_sources

    exits = build_exits(manifest, gallery_records, nodes, canonical)

    width = max(
        (node["x"] + CARD_WIDTH + 40 for node in nodes.values()),
        default=800,
    )
    height = max(
        (node["y"] + CARD_HEIGHT + 40 for node in nodes.values()),
        default=400,
    )

    return {
        "schema": 1,
        "root": root_url,
        "nodes": list(nodes.values()),
        "edges": edges,
        "exits": exits,
        "records": gallery_records,
        "width": width,
        "height": height,
        "card_width": CARD_WIDTH,
        "card_height": CARD_HEIGHT,
        "metadata": {
            "run_state": manifest.get("state", "unknown"),
            "historical_sources_without_links": len(missing_sources),
            "not_analyzed": sum(
                node["status"] == "not_analyzed" for node in nodes.values()
            ),
            "pending": sum(
                node["status"] == "pending" for node in nodes.values()
            ),
            "scope": (
                "Pages et liens effectivement découverts ; "
                "ce graphe ne garantit pas l'exhaustivité du site."
            ),
        },
    }


def tree_path(source: dict, target: dict) -> str:
    """Retourne la courbe entre deux cartes de l'arbre."""
    x1 = source["x"] + CARD_WIDTH / 2
    y1 = source["y"] + CARD_HEIGHT
    x2 = target["x"] + CARD_WIDTH / 2
    y2 = target["y"]
    middle = (y1 + y2) / 2
    return f"M{x1},{y1} C{x1},{middle} {x2},{middle} {x2},{y2}"


def render_svg(graph: dict) -> bytes:
    """Exporte un arbre vectoriel sans dépendance à des images locales."""
    namespace = "http://www.w3.org/2000/svg"
    ET.register_namespace("", namespace)

    def element(parent, tag, attributes=None, text=None):
        node = ET.SubElement(
            parent, f"{{{namespace}}}{tag}", attributes or {}
        )
        node.text = text
        return node

    svg = ET.Element(f"{{{namespace}}}svg", {
        "width": str(graph["width"]),
        "height": str(graph["height"]),
        "viewBox": f"0 0 {graph['width']} {graph['height']}",
    })
    element(svg, "rect", {
        "width": "100%", "height": "100%", "fill": "#f7f7fb"
    })
    by_id = {node["id"]: node for node in graph["nodes"]}

    for edge in graph["edges"]:
        if edge["kind"] == "tree":
            element(svg, "path", {
                "d": tree_path(
                    by_id[edge["source"]], by_id[edge["target"]]
                ),
                "fill": "none",
                "stroke": "#c2c7d7",
                "stroke-width": "2",
            })

    for node in graph["nodes"]:
        group = element(svg, "g", {
            "transform": f"translate({node['x']} {node['y']})"
        })
        element(group, "title", text=f"{node['title']}\n{node['url']}")
        element(group, "rect", {
            "width": str(CARD_WIDTH),
            "height": str(CARD_HEIGHT),
            "rx": "16",
            "fill": "white",
            "stroke": "#dce0eb",
        })
        element(group, "rect", {
            "width": str(CARD_WIDTH),
            "height": "6",
            "rx": "3",
            "fill": node["color"],
        })
        link = element(group, "a", {"href": node["url"]})
        title = node["title"]
        for index in range(3):
            part = title[index * 27:(index + 1) * 27]
            if part:
                element(link, "text", {
                    "x": "16",
                    "y": str(34 + index * 20),
                    "font-family": "Arial, sans-serif",
                    "font-size": "14",
                    "fill": "#25283b",
                }, part)
        element(group, "text", {
            "x": "16", "y": "116",
            "font-family": "Arial, sans-serif",
            "font-size": "11", "fill": "#62697e",
        }, node["url"][:39])
        element(group, "text", {
            "x": "16", "y": "151",
            "font-family": "Arial, sans-serif",
            "font-size": "11", "fill": node["color"],
        }, f"{STATUS_LABELS.get(node['status'], node['status'])}"
           f" · niveau affiché {node['layout_depth']}")

    return ET.tostring(svg, encoding="utf-8", xml_declaration=True)


def render_report(graph: dict) -> bytes:
    """Insère les données échappées dans le template HTML local."""
    template = (
        Path(__file__).resolve().parent / "templates" / "site_report.html"
    )
    document = template.read_text(encoding="utf-8")
    marker = "__WEB_CAPTURE_DATA__"

    if document.count(marker) != 1:
        raise ValueError("Le template doit contenir un unique marqueur de données.")

    payload = json.dumps(graph, ensure_ascii=True, allow_nan=False)
    payload = (
        payload.replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("&", "\\u0026")
    )
    return document.replace(marker, payload).encode("utf-8")
