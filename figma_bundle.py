"""Paquets Figma : architecture légère puis planches détaillées par lots.

Contrat documenté dans docs/FIGMA_CONTRACT.md (schema 1, champs additifs).

- Architecture : toutes les cartes et des aperçus JPEG compressés.
- Mode détaillé (include_details=True) : en plus, des planches PNG
  découpées en tuiles, écrites par lots de taille bornée.
- Les captures PNG originales sont seulement LUES, jamais modifiées
  ni copiées : les tuiles sont recalculées en mémoire.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import logging
import re
import uuid
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

from PIL import Image, ImageOps

from crawl_assets import PageRecord, atomic_write, safe_path
from crawl_diagnostics import redact_text
from link_rules import (
    MenuRule, edge_context, read_manifest_edges,
)
from site_map import build_site_map, render_svg

LOGGER = logging.getLogger("crawler.figma")

SCHEMA = 1
GRAPH_SCHEMA = 1
SUPPORTED_SCHEMAS = (1,)
SUPPORTED_GRAPH_SCHEMAS = (1,)

# Limites de notre exporteur, pas limites officielles de Figma.
# Tous les budgets sont exprimés en octets du JSON final, donc en
# longueur base64 réelle (octets bruts x 4/3).
MAX_BUNDLE_BYTES = 150 * 1024 * 1024        # plafond dur d'un fichier
MAX_LOT_BYTES = 40 * 1024 * 1024            # taille visée d'un lot détaillé
MAX_PREVIEW_BYTES = 20 * 1024 * 1024        # total des aperçus (base64)
MAX_DETAIL_IMAGE_BYTES = 512 * 1024 * 1024  # total des tuiles (base64)
TILE_SIZE = 4096
LOT_ENTRY_OVERHEAD = 1024                   # marge JSON par page/tuile

PREVIEW_WIDTH = 440
PREVIEW_HEIGHT = 220

# Miroir des limites de figma_plugin/code.js (LIMITS).
PLUGIN_LIMITS = {
    "nodes": 5000,
    "edges": 50000,
    "pages": 5000,
    "tiles_per_page": 2000,
    "title": 300,
    "url": 2048,
    "id": 2300,
    "image_b64": 60 * 1024 * 1024,
}

# Un paquet produit ne dépasse jamais ce nombre d'arêtes (le plugin accepte
# davantage, pour des paquets externes, mais Figma deviendrait inutilisable).
MAX_FIGMA_EDGES = 5000
# Liens transversaux hors menu dessinés (les liens de menu ne le sont pas).
MAX_FIGMA_CROSS_EDGES = 1500

TOTAL_PLACEHOLDER = 999999
_TOTAL_MARKER = b'"total":%d' % TOTAL_PLACEHOLDER
_HTTP_URL = re.compile(
    r"^https?://[^\s/?#@\\<>\"'`]+(?:[/?#][^\s<>\"'`]*)?$", re.IGNORECASE
)
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_BASE64 = re.compile(r"[A-Za-z0-9+/]*={0,2}")


class BundlePath(type(Path())):
    """Chemin de bundle.json avec le résultat de compatibilité attaché.

    Reste utilisable partout comme un Path (str(), read_text()...).
    """

    compatibility: dict | None = None
    export_dir: Path | None = None
    manifest_path: Path | None = None
    lots: tuple = ()


def encode_image(content: bytes) -> str:
    """Encode une image pour le plugin."""
    return base64.b64encode(content).decode("ascii")


def create_preview(source: Path) -> bytes:
    """Crée un aperçu JPEG du haut de page, sans modifier la source."""
    with Image.open(source) as original:
        crop_height = min(
            original.height,
            max(1, round(original.width / 2)),
        )
        cropped = original.crop(
            (0, 0, original.width, crop_height)
        )
        fitted = ImageOps.contain(
            cropped,
            (PREVIEW_WIDTH, PREVIEW_HEIGHT),
            Image.Resampling.LANCZOS,
        )

        # Préserver correctement un éventuel fond transparent.
        rgba = fitted.convert("RGBA")
        background = Image.new("RGB", rgba.size, "white")
        background.paste(rgba, mask=rgba.getchannel("A"))

        buffer = io.BytesIO()
        background.save(
            buffer,
            format="JPEG",
            quality=70,
            optimize=True,
        )
        return buffer.getvalue()


def add_previews(graph: dict, root: Path, records: list[PageRecord]) -> dict:
    """Ajoute des aperçus sous budget (base64 réel) sans retirer de carte.

    Les pages capturées avec succès passent avant les autres. Une
    miniature illisible est comptée, jamais fatale.
    """
    by_url: dict[str, PageRecord] = {}
    for record in records:
        if not record.screenshot:
            continue
        current = by_url.get(record.url)
        if current is None or (
            current.status != "success" and record.status == "success"
        ):
            by_url[record.url] = record

    ordered = sorted(
        graph["nodes"],
        key=lambda node: 0 if (
            by_url.get(node["url"]) is not None
            and by_url[node["url"]].status == "success"
        ) else 1,
    )

    encoded_bytes = 0
    included = 0
    unavailable = 0
    budget_omitted = 0

    for node in ordered:
        record = by_url.get(node["url"])
        if record is None:
            continue

        try:
            source = safe_path(root, record.screenshot)
            preview = encode_image(create_preview(source))
        except Exception as exc:  # noqa: BLE001 - jamais fatal
            # Ne pas recopier de message externe potentiellement sensible.
            LOGGER.warning(
                "Aperçu Figma indisponible, type d'erreur : %s",
                type(exc).__name__,
            )
            unavailable += 1
            continue

        if encoded_bytes + len(preview) > MAX_PREVIEW_BYTES:
            budget_omitted += 1
            continue

        node["preview_base64"] = preview
        encoded_bytes += len(preview)
        included += 1

    return {
        "included": included,
        "unavailable": unavailable,
        "omitted_by_budget": budget_omitted,
        "encoded_bytes": encoded_bytes,
        # Ancien nom conservé pour les lecteurs existants.
        "encoded_source_bytes": encoded_bytes,
    }


def architecture_graph(root: Path, records: list[PageRecord]) -> dict:
    """Construit le graphe sans transmettre les diagnostics dans Figma."""
    graph = build_site_map(
        root,
        [asdict(record) for record in records],
    )

    # Le plugin n'utilise pas les rapports d'erreurs ou la galerie.
    # Éviter leur duplication et la diffusion de traces sensibles.
    graph.pop("records", None)
    for node in graph["nodes"]:
        node.pop("error", None)

    return graph


def reduce_links(
    root: Path, records: list[PageRecord], graph: dict
) -> dict:
    """Ne garde que l'arbre + des liens transversaux hors menu plafonnés.

    Modifie graph["edges"] (ids encore bruts) et ajoute node["links"] =
    {in, out, menu_in, menu_out} (comptes sur le graphe complet).
    Retourne le résumé export_info["links"].
    """
    nodes = graph["nodes"]
    count = len(nodes)
    index: dict[str, int] = {}
    for position, node in enumerate(nodes):
        index.setdefault(node["id"], position)
        if isinstance(node.get("url"), str):
            index.setdefault(node["url"], position)
    alias: dict[str, str] = {}
    for record in records:
        if record.requested_url and record.requested_url != record.url:
            alias.setdefault(record.requested_url, record.url)

    def resolve(url):
        seen = set()
        while url in alias and url not in seen:
            seen.add(url)
            url = alias[url]
        return index.get(url)

    entries = []  # (edge, s, t, is_tree, observed)
    for edge in graph["edges"]:
        s, t = resolve(edge.get("source")), resolve(edge.get("target"))
        if s is None or t is None or s == t:
            continue
        entries.append((
            edge, s, t, edge.get("kind") == "tree", bool(edge.get("observed")),
        ))

    rule = MenuRule([(e[1], e[2], e[3]) for e in entries], count)
    context = edge_context(read_manifest_edges(root), resolve)

    deg = [[0, 0, 0, 0] for _ in range(count)]  # in, out, menu_in, menu_out
    tree_edges, candidates = [], []
    cross_total = cross_menu = 0
    for edge, s, t, is_tree, observed in entries:
        deg[t][0] += 1
        deg[s][1] += 1
        if is_tree:
            tree_edges.append(edge)
            continue
        cross_total += 1
        if rule.classify(s, t, context.get((s, t)))[0]:
            cross_menu += 1
            deg[t][2] += 1
            deg[s][3] += 1
            continue
        candidates.append((edge, t, observed))

    popularity: dict[int, int] = {}
    for _edge, t, _observed in candidates:
        popularity[t] = popularity.get(t, 0) + 1
    ranked = sorted(
        range(len(candidates)),
        key=lambda i: (
            not candidates[i][2], -popularity[candidates[i][1]], i,
        ),
    )[:MAX_FIGMA_CROSS_EDGES]
    included = [candidates[i][0] for i in sorted(ranked)]

    for node, (d_in, d_out, m_in, m_out) in zip(nodes, deg):
        node["links"] = {
            "in": d_in, "out": d_out, "menu_in": m_in, "menu_out": m_out,
        }
    graph["edges"] = tree_edges + included
    return {
        "tree": len(tree_edges),
        "cross_total": cross_total,
        "cross_menu": cross_menu,
        "cross_included": len(included),
        "cross_omitted": len(candidates) - len(included),
    }


def dump_json(data: dict) -> bytes:
    return json.dumps(
        data,
        ensure_ascii=False,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")


def write_bundle(
    destination: Path, data: dict, limit: int = MAX_BUNDLE_BYTES
) -> Path:
    """Vérifie le poids réel du JSON avant écriture."""
    content = dump_json(data)

    if len(content) > limit:
        raise ValueError(
            f"Le JSON dépasse la limite locale de {limit // (1024 * 1024)} "
            "Mio. Aucun fichier incomplet n'a été écrit. "
            "Les captures originales sont conservées."
        )

    atomic_write(destination, content)
    return destination


def patch_total(path: Path, total: int) -> None:
    """Remplace le total provisoire de bundle_id sans réécrire le fichier."""
    with open(path, "r+b") as handle:
        head = handle.read(4096)
        position = head.find(_TOTAL_MARKER)
        if position < 0:
            raise ValueError("Marqueur de total introuvable.")
        replacement = b'"total":%d' % total
        replacement = replacement.ljust(len(_TOTAL_MARKER), b" ")
        handle.seek(position)
        handle.write(replacement)


def site_identifier(graph: dict) -> str:
    """Identifiant stable du site : empreinte de l'URL racine masquée."""
    root = graph.get("root")
    if not isinstance(root, str) and graph["nodes"]:
        root = graph["nodes"][0].get("url")
    return hashlib.sha1(
        str(root or "").encode("utf-8")
    ).hexdigest()[:12]


def mask_graph(graph: dict) -> dict[str, str]:
    """Masque id/url/titre ; garde les identifiants uniques."""
    id_map: dict[str, str] = {}
    used: set[str] = set()
    for node in graph["nodes"]:
        raw_id = node.get("id")
        if isinstance(raw_id, str):
            masked = redact_text(raw_id)
            if masked != raw_id and masked in used:
                digest = hashlib.sha1(raw_id.encode("utf-8")).hexdigest()
                masked = f"{masked}#{digest[:8]}"
            used.add(masked)
            id_map[raw_id] = masked
            node["id"] = masked
        for key in ("url", "title"):
            if isinstance(node.get(key), str):
                node[key] = redact_text(node[key])
    for edge in graph["edges"]:
        for key in ("source", "target"):
            value = edge.get(key)
            if isinstance(value, str):
                edge[key] = id_map.get(value, redact_text(value))
    if isinstance(graph.get("root"), str):
        graph["root"] = id_map.get(graph["root"], redact_text(graph["root"]))
    return id_map


# --------------------------------------------------------------- validation

def is_http_url(value) -> bool:
    """Même règle que isHttpUrl() de figma_plugin/code.js."""
    if not isinstance(value, str) or len(value) > PLUGIN_LIMITS["url"]:
        return False
    if _CONTROL.search(value) or not _HTTP_URL.match(value):
        return False
    try:
        return bool(urlsplit(value).hostname)
    except ValueError:
        return False


def _is_number(value) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and value == value
        and abs(value) != float("inf")
    )


def validate_bundle(path_or_dict) -> dict:
    """Applique au paquet les contrôles du plugin Figma.

    Retourne {"ok", "errors", "warnings", "stats"}. Ne lève jamais
    pour un paquet invalide.
    """
    errors: list[str] = []
    warnings: list[str] = []
    stats = {
        "bytes": 0, "nodes": 0, "edges": 0, "pages": 0, "tiles": 0,
        "edges_orphan": 0, "nodes_invalid": 0, "non_http_urls": 0,
    }
    result = {
        "ok": False, "errors": errors, "warnings": warnings,
        "stats": stats,
    }

    if isinstance(path_or_dict, dict):
        data = path_or_dict
        stats["bytes"] = len(dump_json(data))
    elif not isinstance(path_or_dict, (str, Path)):
        errors.append("Entrée attendue : dict ou chemin de fichier.")
        return result
    else:
        path = Path(path_or_dict)
        try:
            stats["bytes"] = path.stat().st_size
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            errors.append(f"Fichier illisible : {type(exc).__name__}.")
            return result

    if not isinstance(data, dict):
        errors.append("Le paquet doit être un objet JSON.")
        return result

    schema = data.get("schema")
    if isinstance(schema, bool) or schema not in SUPPORTED_SCHEMAS:
        errors.append(
            f"Schéma de paquet non pris en charge : {schema!r} "
            f"(gérés : {list(SUPPORTED_SCHEMAS)})."
        )
        return result
    graph_schema = data.get("graph_schema")
    if graph_schema is not None and (
        isinstance(graph_schema, bool)
        or graph_schema not in SUPPORTED_GRAPH_SCHEMAS
    ):
        errors.append(f"graph_schema non pris en charge : {graph_schema!r}.")
        return result

    if stats["bytes"] > MAX_BUNDLE_BYTES:
        errors.append("Fichier au-dessus de la limite de 150 Mio.")

    bundle_id = data.get("bundle_id")
    if bundle_id is not None:
        valid = (
            isinstance(bundle_id, dict)
            and all(
                isinstance(bundle_id.get(key), int)
                and not isinstance(bundle_id.get(key), bool)
                and bundle_id[key] >= 1
                for key in ("index", "total")
            )
            and bundle_id["index"] <= bundle_id["total"]
        )
        if not valid:
            errors.append("bundle_id invalide (index/total entiers >= 1).")
        elif (
            bundle_id.get("kind") == "details"
            and stats["bytes"] > MAX_LOT_BYTES + MAX_LOT_BYTES // 20
        ):
            errors.append("Lot détaillé au-dessus de la taille bornée.")
    for key in ("export_id", "site_id"):
        value = data.get(key)
        if value is not None and not (
            isinstance(value, str)
            and re.fullmatch(r"[\w.\-]{1,100}", value)
        ):
            errors.append(f"{key} invalide.")

    graph = data.get("graph")
    pages = data.get("pages")
    if not isinstance(graph, dict) or not isinstance(
        graph.get("nodes"), list
    ):
        errors.append("graph.nodes absent ou invalide.")
        return result
    if not isinstance(pages, list):
        errors.append("pages absent ou invalide.")
        return result
    edges = graph.get("edges", [])
    if not isinstance(edges, list):
        errors.append("graph.edges invalide.")
        return result

    nodes = graph["nodes"]
    if len(nodes) > PLUGIN_LIMITS["nodes"]:
        errors.append("Trop de nœuds pour le plugin.")
    if len(edges) > PLUGIN_LIMITS["edges"]:
        errors.append("Trop d'arêtes pour le plugin.")
    elif len(edges) > MAX_FIGMA_EDGES:
        errors.append(
            f"Trop d'arêtes ({len(edges)} > {MAX_FIGMA_EDGES}) : paquet "
            "à régénérer avec la version actuelle de Web Capture."
        )
    if len(pages) > PLUGIN_LIMITS["pages"]:
        errors.append("Trop de pages pour le plugin.")
    if errors:
        return result

    ids = set()
    for node in nodes:
        node_id = node.get("id") if isinstance(node, dict) else None
        if (
            not isinstance(node_id, str)
            or not node_id
            or len(node_id) > PLUGIN_LIMITS["id"]
            or node_id in ids
        ):
            stats["nodes_invalid"] += 1
            errors.append("Nœud sans id valide ou id en double.")
            continue
        ids.add(node_id)
        if not isinstance(node.get("title"), str):
            errors.append(f"Titre invalide pour {node_id[:60]!r}.")
        elif len(node["title"]) > PLUGIN_LIMITS["title"]:
            warnings.append("Titre trop long : sera tronqué.")
        url = node.get("url")
        if not isinstance(url, str):
            errors.append(f"URL invalide pour {node_id[:60]!r}.")
        elif not is_http_url(url):
            stats["non_http_urls"] += 1
            warnings.append("URL non http(s) : non cliquable.")
        for key in ("x", "y"):
            if not _is_number(node.get(key)):
                warnings.append("Coordonnée absente : placement par défaut.")
                break
        preview = node.get("preview_base64")
        if preview is not None and (
            not isinstance(preview, str)
            or len(preview) > PLUGIN_LIMITS["image_b64"]
            or len(preview) % 4
            or not _BASE64.fullmatch(preview)
        ):
            errors.append("Aperçu base64 invalide.")
    stats["nodes"] = len(ids)

    for edge in edges:
        if not isinstance(edge, dict) or edge.get("kind") not in (
            "tree", "cross"
        ):
            errors.append("Arête invalide (kind tree|cross attendu).")
            continue
        if edge.get("source") not in ids or edge.get("target") not in ids:
            stats["edges_orphan"] += 1
    stats["edges"] = len(edges)
    if stats["edges_orphan"] and bundle_id is None:
        warnings.append(
            f"{stats['edges_orphan']} arête(s) orpheline(s) ignorée(s)."
        )

    detailed_lot = (
        isinstance(bundle_id, dict) and bundle_id.get("kind") == "details"
    )
    for page in pages:
        if not isinstance(page, dict) or not isinstance(
            page.get("tiles"), list
        ):
            errors.append("Page invalide.")
            continue
        if len(page["tiles"]) > PLUGIN_LIMITS["tiles_per_page"]:
            errors.append("Trop de tuiles pour une page.")
            continue
        for key in ("title", "url"):
            if not isinstance(page.get(key), str):
                errors.append(f"pages[].{key} invalide.")
        if isinstance(page.get("url"), str) and not is_http_url(
            page["url"]
        ):
            stats["non_http_urls"] += 1
            warnings.append("URL de page non http(s) : non cliquable.")
        for tile in page["tiles"]:
            stats["tiles"] += 1
            encoded = tile.get("base64") if isinstance(tile, dict) else None
            if encoded is None:
                if detailed_lot:
                    errors.append("Tuile sans image dans un lot détaillé.")
                continue
            if (
                not isinstance(encoded, str)
                or len(encoded) > PLUGIN_LIMITS["image_b64"]
                or len(encoded) % 4
                or not _BASE64.fullmatch(encoded)
            ):
                errors.append("Tuile base64 invalide.")
    stats["pages"] = len(pages)

    result["ok"] = not errors
    # Dédoublonner les avertissements répétés.
    warnings[:] = list(dict.fromkeys(warnings))
    del errors[20:]
    return result


# ------------------------------------------------------------------ détails

def iter_page_tiles(source: Path):
    """Produit (x, y, largeur, hauteur, PNG) sans rien écrire sur disque."""
    with Image.open(source) as image:
        width, height = image.size
        yield width, height, None
        for y in range(0, height, TILE_SIZE):
            for x in range(0, width, TILE_SIZE):
                right = min(x + TILE_SIZE, width)
                bottom = min(y + TILE_SIZE, height)
                buffer = io.BytesIO()
                image.crop((x, y, right, bottom)).save(buffer, "PNG")
                yield x, y, (right - x, bottom - y), buffer.getvalue()


class DetailWriter:
    """Écrit les planches détaillées par lots de taille bornée."""

    def __init__(self, destination, header, graph, id_map):
        self.destination = destination
        self.header = header
        self.graph_shell = {
            "schema": GRAPH_SCHEMA,
            "nodes": [],
            "edges": [],
            "width": graph.get("width", 1000),
            "height": graph.get("height", 500),
        }
        self.positions = {
            node["id"]: node for node in graph["nodes"]
        }
        self.id_map = id_map
        self.files: list[dict] = []
        self.pages_ids: set[str] = set()
        self.entries: list[dict] = []
        self.current_bytes = 0
        self.sheet_x = 0
        self.total_bytes = 0
        self.summary = {
            "pages_included": 0,
            "pages_unavailable": 0,
            "pages_omitted_by_budget": 0,
            "tiles_included": 0,
            "tiles_omitted": 0,
        }

    def flush(self):
        if not self.entries:
            return
        number = len(self.files) + 1
        name = f"details_{number:03d}.json"
        data = dict(self.header)
        data["bundle_id"] = {
            "index": number + 1,
            "total": TOTAL_PLACEHOLDER,
            "kind": "details",
        }
        data["pages"] = self.entries
        data["graph"] = self.graph_shell
        data["export_info"] = {
            "mode": "detailed",
            "original_screenshots_modified": False,
        }
        path = write_bundle(self.destination / name, data, MAX_BUNDLE_BYTES)
        self.files.append({
            "file": name,
            "path": path,
            "index": number + 1,
            "kind": "details",
            "bytes": path.stat().st_size,
            "nodes": 0,
            "pages": len({entry["id"] for entry in self.entries}),
            "tiles": sum(len(entry["tiles"]) for entry in self.entries),
        })
        self.entries = []
        self.current_bytes = 0

    def add_page(self, record: PageRecord, root: Path) -> None:
        raw_url = record.url
        page_id = self.id_map.get(raw_url) or redact_text(raw_url)
        if page_id in self.pages_ids:
            return
        if self.total_bytes >= MAX_DETAIL_IMAGE_BYTES:
            self.summary["pages_omitted_by_budget"] += 1
            return

        node = self.positions.get(page_id, {})
        page_meta = {
            "id": page_id,
            "title": redact_text(record.title or ""),
            "url": redact_text(raw_url),
            "depth": record.depth,
            "map_x": node.get("x"),
            "map_y": node.get("y"),
        }
        try:
            source = safe_path(root, record.screenshot)
            tile_iter = iter_page_tiles(source)
            width, height, _ = next(tile_iter)
        except Exception as exc:  # noqa: BLE001 - une page ne bloque pas
            LOGGER.warning(
                "Planche indisponible, type d'erreur : %s",
                type(exc).__name__,
            )
            self.summary["pages_unavailable"] += 1
            return

        page_meta.update({
            "width": width,
            "height": height,
            "sheet_x": self.sheet_x,
        })
        self.pages_ids.add(page_id)
        entry = None
        added = 0
        try:
            for x, y, size, png in tile_iter:
                encoded = encode_image(png)
                del png
                cost = len(encoded) + LOT_ENTRY_OVERHEAD
                if (
                    cost > MAX_LOT_BYTES
                    or self.total_bytes + len(encoded)
                    > MAX_DETAIL_IMAGE_BYTES
                ):
                    self.summary["tiles_omitted"] += 1
                    continue
                if self.entries and self.current_bytes + cost > MAX_LOT_BYTES:
                    self.flush()
                    entry = None
                if entry is None or not self.entries:
                    entry = dict(page_meta, tiles=[])
                    self.entries.append(entry)
                    self.current_bytes += LOT_ENTRY_OVERHEAD
                entry["tiles"].append({
                    "x": x, "y": y,
                    "width": size[0], "height": size[1],
                    "base64": encoded,
                })
                self.current_bytes += cost
                self.total_bytes += len(encoded)
                self.summary["tiles_included"] += 1
                added += 1
        except Exception as exc:  # noqa: BLE001
            LOGGER.warning(
                "Tuile illisible, type d'erreur : %s", type(exc).__name__
            )
            self.summary["pages_unavailable"] += 1
        if added:
            self.summary["pages_included"] += 1
            self.sheet_x += max(500, width) + 100


def instructions_text(data: dict, files: list[dict], compat: dict) -> str:
    """Texte exact et honnête : Figma n'importe rien automatiquement."""
    summary = data["export_info"]
    previews = summary["previews"]
    details = summary.get("details")
    lines = [
        "WEB CAPTURE - IMPORT FIGMA",
        "",
        "Le bouton de l'application PREPARE seulement ces fichiers.",
        "Figma n'importe RIEN automatiquement : l'import se fait dans",
        "Figma avec le plugin local fourni (dossier figma_plugin).",
        "",
        "Etapes :",
        "1. Ouvrir Figma (application bureau) et un fichier Design.",
        "2. Menu Plugins > Development > Import plugin from manifest...",
        "3. Choisir figma_plugin/manifest.json (dossier figma_plugin du",
        "   projet). Le champ id du manifeste est un PLACEHOLDER : le",
        "   remplacer par un id genere par Figma si Figma le demande",
        "   (Plugins > Development > New plugin).",
        "4. Lancer Plugins > Development > Web Capture.",
        "5. Selectionner bundle.json ; s'il y a des lots (details_*.json),",
        "   les selectionner aussi (selection multiple, ordre automatique).",
        "6. Choisir 'Mettre a jour l'import existant' (pas de doublon) ou",
        "   'Creer une nouvelle version', puis Importer.",
        "",
        f"Export : {data['export_id']}",
        f"Mode : {summary['mode']}",
        f"Cartes : {len(data['graph']['nodes'])}",
        f"Fichiers du paquet : {len(files)}",
        f"Apercus integres : {previews['included']}",
        f"Apercus indisponibles : {previews['unavailable']}",
        f"Apercus omis par budget : {previews['omitted_by_budget']}",
    ]
    if details is not None:
        lines += [
            f"Planches detaillees : {details['pages_included']} page(s), "
            f"{details['tiles_included']} tuile(s) en "
            f"{len(files) - 1} lot(s)",
            f"Planches indisponibles : {details['pages_unavailable']}",
            f"Omises par budget : {details['pages_omitted_by_budget']} "
            f"page(s), {details['tiles_omitted']} tuile(s)",
        ]
        if details.get("error"):
            lines.append(f"Erreur partielle : {details['error']}")
    else:
        lines += [
            "Captures pleine resolution : non incluses (architecture).",
        ]
    lines += ["", "Compatibilite plugin (validate_bundle) :"]
    lines.append("  Resultat : " + ("OK" if compat["ok"] else "ECHEC"))
    for name, report in compat["files"].items():
        lines.append(
            f"  {name} : {'ok' if report['ok'] else 'ERREUR'} "
            f"({report['stats']['bytes']} octets)"
        )
        for message in report["errors"][:5]:
            lines.append(f"    erreur : {message}")
        for message in report["warnings"][:3]:
            lines.append(f"    avertissement : {message}")
    lines += [
        "",
        "Aucune carte n'est supprimee lorsqu'un apercu est absent.",
        "Les liens transversaux hors menu sont traces en pointilles",
        "(plafonnes) ; les liens de menu ne sont pas dessines, ils sont",
        "comptes sur chaque carte (pluginData link_counts).",
        "Les connecteurs ne suivent les cartes deplacees que si Figma",
        "expose createConnector ; sinon ce sont des vecteurs statiques.",
        "Les URL peuvent contenir des informations privees : verifier",
        "avant de partager le document.",
        "Etat de test : verifie contre un simulateur, pas dans Figma reel.",
        "",
    ]
    return "\n".join(lines)


def create_figma_bundle(
    root: Path,
    records: list[PageRecord],
    *,
    include_details: bool = False,
) -> Path:
    """Prépare le paquet Figma ; retourne le chemin de bundle.json.

    Le chemin retourné est un BundlePath (sous-classe de Path) dont
    l'attribut `compatibility` contient le résultat de validate_bundle().

    include_details=False : toutes les cartes et des aperçus légers.
    include_details=True : en plus, des planches par lots <= 40 Mio dans
    le même dossier horodaté, listés dans export_manifest.json.
    """
    root = Path(root)
    graph = architecture_graph(root, records)
    link_summary = reduce_links(root, records, graph)
    preview_summary = add_previews(graph, root, records)
    # Après la recherche des aperçus (clé = URL brute) : masquer les
    # secrets d'URL/titres dans ce que le plugin recevra.
    id_map = mask_graph(graph)

    identifier = (
        datetime.now().strftime("%Y%m%d_%H%M%S")
        + "_" + uuid.uuid4().hex[:8]
    )
    destination = root / "figma" / identifier
    destination.mkdir(parents=True, exist_ok=False)

    header = {
        "schema": SCHEMA,
        "graph_schema": GRAPH_SCHEMA,
        "export_id": identifier,
        "site_id": site_identifier(graph),
    }
    export_info = {
        "mode": "detailed" if include_details else "architecture",
        "previews": preview_summary,
        "links": link_summary,
        "original_screenshots_modified": False,
        "created_at": datetime.now().isoformat(timespec="seconds"),
    }
    data = dict(header)
    data["bundle_id"] = {
        "index": 1, "total": TOTAL_PLACEHOLDER, "kind": "architecture",
    }
    data["pages"] = []
    data["graph"] = graph
    data["export_info"] = export_info

    # 1. Architecture légère d'abord, avant tout travail sur les détails.
    atomic_write(destination / "architecture.svg", render_svg(graph))
    bundle_path = write_bundle(destination / "bundle.json", data)
    files = [{
        "file": "bundle.json",
        "path": bundle_path,
        "index": 1,
        "kind": "architecture",
        "bytes": bundle_path.stat().st_size,
        "nodes": len(graph["nodes"]),
        "pages": 0,
        "tiles": 0,
    }]

    # 2. Planches détaillées par lots bornés.
    if include_details:
        writer = DetailWriter(destination, header, graph, id_map)
        by_id: dict[str, PageRecord] = {}
        for record in records:
            if not record.screenshot:
                continue
            current = by_id.get(record.url)
            if current is None or (
                current.status != "success" and record.status == "success"
            ):
                by_id[record.url] = record
        # Pages capturées avant les pages en erreur.
        ordered = sorted(
            by_id.values(), key=lambda r: 0 if r.status == "success" else 1
        )
        try:
            for record in ordered:
                writer.add_page(record, root)
            writer.flush()
        except Exception as exc:  # noqa: BLE001 - l'architecture reste
            LOGGER.warning(
                "Export détaillé interrompu, type d'erreur : %s",
                type(exc).__name__,
            )
            writer.summary["error"] = type(exc).__name__
        files.extend(writer.files)
        export_info["details"] = writer.summary

    # 3. Totaux définitifs (patch en place de quelques octets).
    total = len(files)
    for entry in files:
        patch_total(entry["path"], total)
        entry["bytes"] = entry["path"].stat().st_size

    # 4. Validation avec les contrôles du plugin, puis manifeste.
    reports = {
        entry["file"]: validate_bundle(entry["path"]) for entry in files
    }
    compatibility = {
        "ok": all(report["ok"] for report in reports.values()),
        "plugin_schemas": list(SUPPORTED_SCHEMAS),
        "files": reports,
    }
    atomic_write(
        destination / "export_manifest.json",
        json.dumps({
            "schema": SCHEMA,
            "kind": "web_capture_figma_export",
            "export_id": identifier,
            "site_id": header["site_id"],
            "created_at": export_info["created_at"],
            "total_bundles": total,
            "bundles": [
                {key: value for key, value in entry.items() if key != "path"}
                for entry in files
            ],
            "import_order": [entry["file"] for entry in files],
            "compatibility_ok": compatibility["ok"],
        }, ensure_ascii=False, indent=2).encode("utf-8"),
    )
    atomic_write(
        destination / "IMPORT_FIGMA.txt",
        instructions_text(data, files, compatibility).encode("utf-8"),
    )

    LOGGER.info(
        "Paquet Figma créé : %d carte(s), %d aperçu(s), %d fichier(s), "
        "mode %s, compatibilité %s.",
        len(graph["nodes"]),
        preview_summary["included"],
        total,
        export_info["mode"],
        "ok" if compatibility["ok"] else "ECHEC",
    )

    result = BundlePath(bundle_path)
    result.compatibility = compatibility
    result.export_dir = destination
    result.manifest_path = destination / "export_manifest.json"
    result.lots = tuple(entry["path"] for entry in files[1:])
    return result
