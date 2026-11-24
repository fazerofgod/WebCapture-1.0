"""Nommage, miniatures, galerie, cartographie, XML et préparation Figma."""

from __future__ import annotations

import hashlib
import json
import re
import tempfile
import unicodedata
import uuid
import xml.etree.ElementTree as ET
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit

from PIL import Image

from site_map import build_site_map, render_report, render_svg

SITEMAP_NS = "http://www.sitemaps.org/schemas/sitemap/0.9"
CAPTURE_NS = "urn:web-capture:metadata:1"
MAX_SITEMAP_BYTES = 50 * 1024 * 1024

RESERVED_NAMES = {
    "con", "prn", "aux", "nul",
    *(f"com{number}" for number in range(1, 10)),
    *(f"lpt{number}" for number in range(1, 10)),
}


@dataclass(frozen=True)
class PageRecord:
    """Résultat persistant d'une tentative de traitement."""

    url: str
    title: str
    depth: int
    screenshot: str | None = None
    thumbnail: str | None = None
    width: int = 0
    height: int = 0
    parent: str | None = None
    requested_url: str = ""
    status: str = "success"
    error: str = ""
    # Ajouts du schéma 2 : les anciens manifestes se chargent sans eux.
    forms: list = field(default_factory=list)
    redirect_chain: list = field(default_factory=list)
    discovered_via: list = field(default_factory=list)


def atomic_write(destination: Path, content: bytes) -> None:
    """Remplace un fichier via un fichier intermédiaire dans le même dossier."""
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary: Path | None = None

    try:
        with tempfile.NamedTemporaryFile(
            dir=destination.parent, prefix=".write-", delete=False
        ) as handle:
            temporary = Path(handle.name)
            handle.write(content)
            handle.flush()
        temporary.replace(destination)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def safe_path(root: Path, relative: str) -> Path:
    """Résout un asset local sans autoriser une sortie du dossier racine."""
    path = Path(relative)
    if path.is_absolute():
        raise ValueError("Un chemin d'asset doit être relatif.")

    resolved_root = root.resolve()
    resolved = (root / path).resolve()
    if not resolved.is_relative_to(resolved_root):
        raise ValueError(f"Chemin hors du dossier de sortie : {relative}")

    return resolved


def slugify(value: str, fallback: str = "page", limit: int = 60) -> str:
    """Produit un composant de chemin ASCII portable."""
    normalized = unicodedata.normalize("NFKD", value)
    text = normalized.encode("ascii", "ignore").decode("ascii")
    slug = re.sub(r"[^a-zA-Z0-9_-]+", "_", text).strip("_-").lower()
    slug = slug[:limit].rstrip("_-") or fallback
    return f"page_{slug}" if slug in RESERVED_NAMES else slug


def screenshot_name(
    url: str, title: str = "", depth: int | None = None
) -> str:
    """Nomme une capture et distingue les variantes d'URL."""
    path = unquote(urlsplit(url).path).strip("/")
    path_slug = slugify(path, fallback="index", limit=60)
    digest = hashlib.sha256(url.encode("utf-8")).hexdigest()[:16]

    if depth is None:
        return f"{path_slug}--{digest}.png"

    title_slug = slugify(title, fallback="sans_titre", limit=40)
    return f"n{depth:02d}_{path_slug}--{title_slug}--{digest}.png"


def screenshot_relative_path(url: str, title: str, depth: int) -> Path:
    """Classe par profondeur BFS et par dossiers de l'URL."""
    segments = [
        part for part in unquote(urlsplit(url).path).split("/") if part
    ]
    parents = [slugify(part, limit=24) for part in segments[:-1][:3]]
    return (
        Path("screenshots")
        / f"niveau_{depth:02d}"
        / Path(*parents)
        / screenshot_name(url, title, depth)
    )


def session_directory(root: Path, url: str, device: str) -> Path:
    """Construit un dossier unique d'exécution."""
    domain = slugify(urlsplit(url).netloc, fallback="site")
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    return root / domain / f"{stamp}_{device}_{uuid.uuid4().hex[:8]}"


def image_metadata(root: Path, relative: str) -> tuple[str, int, int]:
    """Crée une miniature et retourne ses dimensions originales."""
    source = safe_path(root, relative)
    digest = hashlib.sha256(relative.encode("utf-8")).hexdigest()[:24]
    thumbnail = Path("thumbnails") / f"{digest}.png"
    destination = root / thumbnail
    destination.parent.mkdir(parents=True, exist_ok=True)

    with Image.open(source) as image:
        width, height = image.size
        if not destination.exists():
            preview = image.copy()
            preview.thumbnail((400, 600), Image.Resampling.LANCZOS)
            preview.save(destination, format="PNG")

    return thumbnail.as_posix(), width, height


def xml_text(value: str) -> str:
    """Supprime les caractères interdits dans XML 1.0."""
    return "".join(
        char for char in value
        if (
            char in "\t\n\r"
            or 0x20 <= ord(char) <= 0xD7FF
            or 0xE000 <= ord(char) <= 0xFFFD
            or 0x10000 <= ord(char) <= 0x10FFFF
        )
    )


def write_sitemap(
    urls: list[str],
    destination: Path,
    records: list[PageRecord] | None = None,
    *,
    replace_existing: bool = False,
) -> None:
    """Écrit le sitemap standard ou enrichi."""
    if not urls or len(urls) > 50_000:
        raise ValueError("Le sitemap doit contenir de 1 à 50 000 URL.")
    if destination.exists() and not replace_existing:
        raise FileExistsError(f"Refus d'écraser {destination}.")

    ET.register_namespace("", SITEMAP_NS)
    ET.register_namespace("capture", CAPTURE_NS)
    root = ET.Element(f"{{{SITEMAP_NS}}}urlset")
    by_url = {record.url: record for record in records or []}

    for url in urls:
        node = ET.SubElement(root, f"{{{SITEMAP_NS}}}url")
        ET.SubElement(node, f"{{{SITEMAP_NS}}}loc").text = url
        record = by_url.get(url)
        if record is None:
            continue

        metadata = ET.SubElement(
            node, f"{{{CAPTURE_NS}}}page", {"depth": str(record.depth)}
        )
        ET.SubElement(
            metadata, f"{{{CAPTURE_NS}}}title"
        ).text = xml_text(record.title)

        attributes = (
            {"href": quote(record.screenshot, safe="/-._~")}
            if record.screenshot
            else {"status": "unavailable"}
        )
        ET.SubElement(
            metadata, f"{{{CAPTURE_NS}}}screenshot", attributes
        )

    ET.indent(root, space="  ")
    content = ET.tostring(root, encoding="utf-8", xml_declaration=True)
    if len(content) > MAX_SITEMAP_BYTES:
        raise ValueError("Sitemap supérieur à 50 Mio.")

    atomic_write(destination, content)


def write_gallery(root: Path, records: list[PageRecord]) -> None:
    """Génère la galerie et ses exports cartographiques."""
    graph = build_site_map(root, [asdict(record) for record in records])
    html = render_report(graph)
    svg = render_svg(graph)
    graph_json = json.dumps(
        graph, ensure_ascii=False, indent=2, allow_nan=False
    ).encode("utf-8")

    atomic_write(root / "architecture.json", graph_json)
    atomic_write(root / "architecture.svg", svg)
    atomic_write(root / "gallery.html", html)


def export_results(root: Path, records: list[PageRecord]) -> None:
    """Régénère uniquement les fichiers dérivés de l'exécution."""
    successful = [
        record for record in records
        if record.status in {"success", "capture_error"}
    ]
    unique = {record.url: record for record in successful}

    if unique:
        urls = list(unique)
        write_sitemap(
            urls,
            root / "sitemap.xml",
            list(unique.values()),
            replace_existing=True,
        )
        write_sitemap(
            urls,
            root / "sitemap_seo.xml",
            replace_existing=True,
        )

    write_gallery(root, records)


def export_figma(root: Path, records: list[PageRecord]) -> Path:
    """Prépare les images, la cartographie SVG et les données de placement."""
    destination = root / "figma" / (
        datetime.now().strftime("%Y%m%d_%H%M%S")
        + "_" + uuid.uuid4().hex[:8]
    )
    destination.mkdir(parents=True, exist_ok=False)

    graph = build_site_map(root, [asdict(record) for record in records])
    positions = {node["url"]: node for node in graph["nodes"]}
    pages = []

    for index, record in enumerate(records):
        if not record.screenshot:
            continue

        source = safe_path(root, record.screenshot)
        folder = destination / f"page_{index:04d}"
        folder.mkdir()
        tiles = []

        with Image.open(source) as image:
            width, height = image.size
            for y in range(0, height, 4096):
                for x in range(0, width, 4096):
                    right = min(x + 4096, width)
                    bottom = min(y + 4096, height)
                    tile_path = folder / f"x{x:06d}_y{y:06d}.png"
                    image.crop((x, y, right, bottom)).save(tile_path)
                    tiles.append({
                        "file": tile_path.relative_to(destination).as_posix(),
                        "x": x,
                        "y": y,
                        "width": right - x,
                        "height": bottom - y,
                    })

        position = positions.get(record.url, {})
        pages.append({
            "title": record.title,
            "url": record.url,
            "depth": record.depth,
            "width": width,
            "height": height,
            "map_x": position.get("x"),
            "map_y": position.get("y"),
            "tiles": tiles,
        })

    atomic_write(destination / "architecture.svg", render_svg(graph))
    atomic_write(
        destination / "architecture.json",
        json.dumps(
            graph, ensure_ascii=False, indent=2
        ).encode("utf-8"),
    )

    # Les champs historiques schema/pages/tiles restent présents.
    index_path = destination / "index.json"
    atomic_write(
        index_path,
        json.dumps({
            "schema": 1,
            "graph_schema": 1,
            "pages": pages,
            "graph": graph,
        }, ensure_ascii=False, indent=2).encode("utf-8"),
    )
    return index_path
