"""Export Excel (.xlsx) d'une carte de site, sans dépendance (stdlib).

Le classeur est écrit à la main (``zipfile`` + XML) ; les feuilles volumineuses
(« Liens », ~64 000 lignes) sont écrites en flux, ligne par ligne.

Feuilles : « Arborescence » (lignes groupées par niveau, parent AU-DESSUS de ses
enfants grâce à ``summaryBelow="0"``), « Pages » (table plate filtrable) et
« Liens » (toutes les arêtes).

Sécurité (choix documentés)
---------------------------
* Toutes les chaînes passent par ``redact_text`` (secrets masqués).
* Toutes les cellules texte sont des ``inlineStr`` : Excel ne les évalue jamais.
  Par défense en profondeur (réimport CSV, copier-coller), tout texte commençant
  par ``= + - @`` tabulation ou retour chariot est préfixé d'une apostrophe
  visible ``'`` : la valeur ne peut jamais devenir une formule.
* La seule formule émise est ``HYPERLINK("<url>","<url>")`` pour les URL
  http(s) complètes (sans « [MASQUÉ] », 255 caractères au plus : limite Excel
  d'un littéral de formule) ; les autres URL (javascript:, masquées, trop
  longues) restent du texte inerte.
* Caractères de contrôle invalides en XML retirés ; cellule <= 32 767 car.
"""

from __future__ import annotations

import os
import re
import tempfile
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable
from xml.sax.saxutils import escape

from crawl_diagnostics import redact_text

MAX_CELL = 32767
MAX_OUTLINE = 7
MAX_ROWS = 1_048_575  # lignes de données (1 ligne d'en-tête réservée)
MAX_FORMULA_URL = 255
MASK = "[MASQUÉ]"

_INVALID_XML = re.compile(
    "[^\x09\x0a\x0d\x20-퟿-�\U00010000-\U0010ffff]"
)
_DANGEROUS_START = ("=", "+", "-", "@", "\t", "\r")
_HTTP = re.compile(r"(?i)^https?://[^\s\"<>]+$")

# Index de styles (cellXfs) : 0 normal, 1 en-tête gras, 2 lien, 3.. indentation
STYLE_NORMAL, STYLE_HEADER, STYLE_LINK, STYLE_INDENT0 = 0, 1, 2, 3
MAX_INDENT = 15

STATUS_FR = {
    "success": "Capturée",
    "capture_error": "Erreur de capture",
    "error": "Erreur",
    "duplicate": "Doublon",
    "external": "Externe",
    "degraded": "Capture dégradée",
    "pending": "En attente",
    "not_analyzed": "Non analysée",
    "skipped": "Ignorée",
}
KIND_FR = {
    "tree": "Arborescence",
    "cross": "Transversal",
    "redirect": "Redirection",
    "form": "Formulaire",
    "external": "Externe",
    "new_window": "Nouvelle fenêtre",
}

NS_MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
NS_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
XML_HEAD = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'


# ------------------------------------------------------------------ cellules
def clean_text(value) -> str:
    """Texte masqué, sans caractère XML invalide, neutralisé, <= 32 767."""
    text = redact_text("" if value is None else str(value))
    text = _INVALID_XML.sub("", text)
    if text.startswith(_DANGEROUS_START):
        text = "'" + text
    return text[:MAX_CELL]


def _col(index: int) -> str:
    name = ""
    index += 1
    while index:
        index, rem = divmod(index - 1, 26)
        name = chr(65 + rem) + name
    return name


def _t(ref: str, value, style: int = STYLE_NORMAL) -> str:
    text = clean_text(value)
    if not text:
        return f'<c r="{ref}" s="{style}"/>' if style else ""
    space = ' xml:space="preserve"' if text != text.strip() else ""
    return (f'<c r="{ref}" s="{style}" t="inlineStr"><is>'
            f'<t{space}>{escape(text)}</t></is></c>')


def _n(ref: str, value, style: int = STYLE_NORMAL) -> str:
    if isinstance(value, bool) or not isinstance(value, int):
        return ""
    return f'<c r="{ref}" s="{style}"><v>{value}</v></c>'


def _url(ref: str, value) -> str:
    """URL : formule HYPERLINK si http(s) complète, sinon texte inerte."""
    text = _INVALID_XML.sub("", redact_text("" if value is None else str(value)))
    if (MASK not in text and len(text) <= MAX_FORMULA_URL
            and _HTTP.match(text)):
        literal = text.replace('"', '""')
        formula = f'HYPERLINK("{literal}","{literal}")'
        return (f'<c r="{ref}" s="{STYLE_LINK}" t="str"><f>{escape(formula)}'
                f'</f><v>{escape(text)}</v></c>')
    return _t(ref, text)


def _row(number: int, cells: list, outline: int = 0) -> str:
    attrs = f' outlineLevel="{outline}"' if outline else ""
    return f'<row r="{number}"{attrs}>{"".join(cells)}</row>'


# --------------------------------------------------------------------- flux
class _Part:
    """Écriture bufferisée d'un fichier XML dans l'archive."""

    def __init__(self, zf: zipfile.ZipFile, name: str):
        self._fh = zf.open(name, "w")
        self._buf: list = []
        self._size = 0

    def write(self, text: str) -> None:
        self._buf.append(text)
        self._size += len(text)
        if self._size > 1 << 18:
            self.flush()

    def flush(self) -> None:
        if self._buf:
            self._fh.write("".join(self._buf).encode("utf-8"))
            self._buf, self._size = [], 0

    def close(self) -> None:
        self.flush()
        self._fh.close()


def _sheet_open(part: _Part, widths, *, freeze=True, outline=False) -> None:
    pr = '<sheetPr><outlinePr summaryBelow="0" summaryRight="0"/></sheetPr>' \
        if outline else ""
    fmt = ('<sheetFormatPr defaultRowHeight="15" '
           f'outlineLevelRow="{MAX_OUTLINE}"/>') if outline else \
        '<sheetFormatPr defaultRowHeight="15"/>'
    pane = ('<sheetViews><sheetView workbookViewId="0">'
            '<pane ySplit="1" topLeftCell="A2" activePane="bottomLeft" '
            'state="frozen"/><selection pane="bottomLeft"/></sheetView>'
            '</sheetViews>') if freeze else \
        '<sheetViews><sheetView workbookViewId="0"/></sheetViews>'
    cols = "".join(
        f'<col min="{i}" max="{i}" width="{w}" customWidth="1"/>'
        for i, w in enumerate(widths, start=1)
    )
    part.write(f'{XML_HEAD}<worksheet xmlns="{NS_MAIN}">{pr}{pane}{fmt}'
               f'<cols>{cols}</cols><sheetData>')


def _sheet_close(part: _Part, last_row: int, ncols: int, *, autofilter) -> None:
    part.write("</sheetData>")
    if autofilter:
        part.write(f'<autoFilter ref="A1:{_col(ncols - 1)}{max(last_row, 1)}"/>')
    part.write("</worksheet>")
    part.close()


def _header(labels) -> str:
    return _row(1, [_t(f"{_col(i)}1", label, STYLE_HEADER)
                    for i, label in enumerate(labels)])


# --------------------------------------------------------------------- arbre
def _tree_order(nodes: list, root) -> tuple:
    """[(index, niveau)] : DFS depuis la racine, puis les orphelins."""
    count = len(nodes)
    children = [[] for _ in range(count)]
    roots = []
    for i, node in enumerate(nodes):
        parent = node.get("parent", -1)
        if isinstance(parent, int) and 0 <= parent < count and parent != i:
            children[parent].append(i)
        else:
            roots.append(i)
    start = root if isinstance(root, int) and 0 <= root < count else None
    seeds = ([start] if start is not None else []) + [
        i for i in roots if i != start] + list(range(count))
    seen, order = set(), []
    for seed in seeds:
        if seed in seen:
            continue
        stack = [(seed, 0)]
        while stack:
            index, level = stack.pop()
            if index in seen:
                continue
            seen.add(index)
            order.append((index, level))
            stack.extend((c, level + 1) for c in reversed(children[index]))
    return order, children


def _status(node) -> str:
    raw = str(node.get("status", ""))
    return STATUS_FR.get(raw, raw)


# ------------------------------------------------------------------- feuilles
TREE_HEAD = ("Niveau", "Titre", "URL", "Statut", "HTTP", "Parent (titre)",
             "Nb d'enfants", "Liens entrants", "Liens sortants")
PAGES_HEAD = TREE_HEAD + ("Erreur",)
LINKS_HEAD = ("Source (titre)", "URL source", "Cible (titre ou hôte)",
              "URL cible", "Type", "Zones", "Visible")


def _node_cells(r: int, node, level, parent_title, nb_children, *, indent,
                with_error) -> list:
    style = STYLE_INDENT0 + min(level, MAX_INDENT) if indent else STYLE_NORMAL
    cells = [
        _n(f"A{r}", level),
        _t(f"B{r}", node.get("title") or node.get("url"), style),
        _url(f"C{r}", node.get("url")),
        _t(f"D{r}", _status(node)),
        _n(f"E{r}", node.get("http")),
        _t(f"F{r}", parent_title),
        _n(f"G{r}", nb_children),
        _n(f"H{r}", node.get("deg_in")),
        _n(f"I{r}", node.get("deg_out")),
    ]
    if with_error:
        cells.append(_t(f"J{r}", node.get("error")))
    return cells


def _write_tree(zf, nodes, order, children) -> None:
    part = _Part(zf, "xl/worksheets/sheet1.xml")
    _sheet_open(part, (8, 60, 60, 18, 8, 40, 12, 14, 14), outline=True)
    part.write(_header(TREE_HEAD))
    for row, (index, level) in enumerate(order, start=2):
        node = nodes[index]
        parent = node.get("parent", -1)
        ptitle = nodes[parent].get("title") if (
            isinstance(parent, int) and 0 <= parent < len(nodes)) else ""
        part.write(_row(
            row,
            _node_cells(row, node, level, ptitle, len(children[index]),
                        indent=True, with_error=False),
            min(level, MAX_OUTLINE),
        ))
    _sheet_close(part, len(order) + 1, len(TREE_HEAD), autofilter=False)


def _write_pages(zf, nodes, order, children) -> int:
    part = _Part(zf, "xl/worksheets/sheet2.xml")
    _sheet_open(part, (8, 50, 60, 18, 8, 40, 12, 14, 14, 50))
    part.write(_header(PAGES_HEAD))
    for row, (index, level) in enumerate(order, start=2):
        node = nodes[index]
        parent = node.get("parent", -1)
        ptitle = nodes[parent].get("title") if (
            isinstance(parent, int) and 0 <= parent < len(nodes)) else ""
        part.write(_row(row, _node_cells(
            row, node, level, ptitle, len(children[index]),
            indent=False, with_error=True)))
    last = len(order) + 1
    _sheet_close(part, last, len(PAGES_HEAD), autofilter=True)
    return last


def _link_type(link) -> str:
    kind = link.get("kind", "cross")
    if kind == "cross":
        if link.get("menu_hidden"):
            return "Menu caché"
        if link.get("menu"):
            return "Menu"
        if link.get("new_window"):
            return KIND_FR["new_window"]
    return KIND_FR.get(kind, str(kind))


def _write_links(zf, nodes, exits, links) -> int:
    count = len(nodes)
    part = _Part(zf, "xl/worksheets/sheet3.xml")
    _sheet_open(part, (40, 60, 40, 60, 18, 22, 10))
    part.write(_header(LINKS_HEAD))
    row = 1

    def label(index, url):
        if isinstance(index, int) and 0 <= index < count:
            return nodes[index].get("title"), nodes[index].get("url")
        pos = index - count if isinstance(index, int) else -1
        host = exits[pos].get("host", "") if 0 <= pos < len(exits) else ""
        return host, url or ""

    for link in links:
        if row > MAX_ROWS:
            break
        row += 1
        stitle, surl = label(link.get("source"), None)
        ttitle, turl = label(link.get("target"), link.get("target_url"))
        visible = link.get("visible")
        part.write(_row(row, [
            _t(f"A{row}", stitle), _url(f"B{row}", surl),
            _t(f"C{row}", ttitle), _url(f"D{row}", turl),
            _t(f"E{row}", _link_type(link)),
            _t(f"F{row}", ", ".join(str(z) for z in link.get("zones") or [])),
            _t(f"G{row}", "Inconnu" if visible is None
               else ("Oui" if visible else "Non")),
        ]))
    _sheet_close(part, row, len(LINKS_HEAD), autofilter=True)
    return row


# ------------------------------------------------------------------ squelette
def _styles_xml() -> str:
    xfs = [
        '<xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>',
        '<xf numFmtId="0" fontId="1" fillId="2" borderId="0" xfId="0" '
        'applyFont="1" applyFill="1"/>',
        '<xf numFmtId="0" fontId="2" fillId="0" borderId="0" xfId="0" '
        'applyFont="1"/>',
    ] + [
        '<xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0" '
        f'applyAlignment="1"><alignment horizontal="left" indent="{i}"/></xf>'
        for i in range(MAX_INDENT + 1)
    ]
    return (
        f'{XML_HEAD}<styleSheet xmlns="{NS_MAIN}">'
        '<fonts count="3">'
        '<font><sz val="11"/><name val="Calibri"/></font>'
        '<font><b/><sz val="11"/><name val="Calibri"/></font>'
        '<font><u/><sz val="11"/><color rgb="FF0563C1"/><name val="Calibri"/>'
        '</font></fonts>'
        '<fills count="3"><fill><patternFill patternType="none"/></fill>'
        '<fill><patternFill patternType="gray125"/></fill>'
        '<fill><patternFill patternType="solid"><fgColor rgb="FFE7E6F7"/>'
        '<bgColor indexed="64"/></patternFill></fill></fills>'
        '<borders count="1"><border><left/><right/><top/><bottom/><diagonal/>'
        '</border></borders>'
        '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" '
        'borderId="0"/></cellStyleXfs>'
        f'<cellXfs count="{len(xfs)}">{"".join(xfs)}</cellXfs>'
        '<cellStyles count="1"><cellStyle name="Normal" xfId="0" '
        'builtinId="0"/></cellStyles></styleSheet>'
    )


def _workbook_xml(pages_last: int, links_last: int) -> str:
    return (
        f'{XML_HEAD}<workbook xmlns="{NS_MAIN}" xmlns:r="{NS_REL}">'
        '<bookViews><workbookView/></bookViews><sheets>'
        '<sheet name="Arborescence" sheetId="1" r:id="rId1"/>'
        '<sheet name="Pages" sheetId="2" r:id="rId2"/>'
        '<sheet name="Liens" sheetId="3" r:id="rId3"/></sheets>'
        '<definedNames>'
        '<definedName name="_xlnm._FilterDatabase" localSheetId="1" '
        f'hidden="1">Pages!$A$1:$J${pages_last}</definedName>'
        '<definedName name="_xlnm._FilterDatabase" localSheetId="2" '
        f'hidden="1">Liens!$A$1:$G${max(links_last, 1)}</definedName>'
        '</definedNames></workbook>'
    )


def _rels(items) -> str:
    body = "".join(
        f'<Relationship Id="{i}" Type="{t}" Target="{target}"/>'
        for i, t, target in items
    )
    return (f'{XML_HEAD}<Relationships xmlns="http://schemas.openxmlformats.'
            f'org/package/2006/relationships">{body}</Relationships>')


def write_site_workbook(destination, graph: dict, *, links: Iterable) -> Path:
    """Écrit le classeur ``destination`` (.xlsx) et retourne son chemin.

    ``graph`` : données v2 (``nodes`` indexés avec ``title, url, status, http,
    parent, deg_in, deg_out, error`` ; ``exits`` = ``[{host, n}]`` ; ``meta``
    dont ``root`` : index entier, optionnel). ``links`` : itérable (flux possible) de
    dicts ``{source, target, kind, menu, menu_hidden, new_window, zones,
    visible, target_url}`` ; ``kind`` dans tree/cross/redirect/form/external/
    new_window ; un index ``target >= len(nodes)`` désigne ``exits[target-N]``.
    Écriture atomique (fichier temporaire puis remplacement).
    """
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    nodes = list(graph.get("nodes") or [])
    exits = list(graph.get("exits") or [])
    root = (graph.get("meta") or {}).get("root")
    order, children = _tree_order(nodes, root)

    fd, tmp = tempfile.mkstemp(prefix=".tmp_", suffix=".xlsx",
                               dir=str(destination.parent))
    os.close(fd)
    try:
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED,
                             compresslevel=6) as zf:
            _write_tree(zf, nodes, order, children)
            pages_last = _write_pages(zf, nodes, order, children)
            links_last = _write_links(zf, nodes, exits, links)
            zf.writestr("xl/workbook.xml", _workbook_xml(pages_last, links_last))
            zf.writestr("xl/styles.xml", _styles_xml())
            zf.writestr("[Content_Types].xml", (
                f'{XML_HEAD}<Types xmlns="http://schemas.openxmlformats.org/'
                'package/2006/content-types">'
                '<Default Extension="rels" ContentType="application/vnd.'
                'openxmlformats-package.relationships+xml"/>'
                '<Default Extension="xml" ContentType="application/xml"/>'
                '<Override PartName="/xl/workbook.xml" ContentType="application/'
                'vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
                + "".join(
                    f'<Override PartName="/xl/worksheets/sheet{i}.xml" '
                    'ContentType="application/vnd.openxmlformats-officedocument.'
                    'spreadsheetml.worksheet+xml"/>' for i in (1, 2, 3))
                + '<Override PartName="/xl/styles.xml" ContentType="application/'
                'vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
                '<Override PartName="/docProps/core.xml" ContentType="application/'
                'vnd.openxmlformats-package.core-properties+xml"/>'
                '<Override PartName="/docProps/app.xml" ContentType="application/'
                'vnd.openxmlformats-officedocument.extended-properties+xml"/>'
                '</Types>'))
            od = "http://schemas.openxmlformats.org/officeDocument/2006"
            zf.writestr("_rels/.rels", _rels([
                ("rId1", f"{od}/relationships/officeDocument", "xl/workbook.xml"),
                ("rId2", "http://schemas.openxmlformats.org/package/2006/"
                 "relationships/metadata/core-properties", "docProps/core.xml"),
                ("rId3", f"{od}/relationships/extended-properties",
                 "docProps/app.xml"),
            ]))
            zf.writestr("xl/_rels/workbook.xml.rels", _rels(
                [(f"rId{i}", f"{od}/relationships/worksheet",
                  f"worksheets/sheet{i}.xml") for i in (1, 2, 3)]
                + [("rId4", f"{od}/relationships/styles", "styles.xml")]))
            now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            zf.writestr("docProps/core.xml", (
                f'{XML_HEAD}<cp:coreProperties xmlns:cp="http://schemas.'
                'openxmlformats.org/package/2006/metadata/core-properties" '
                'xmlns:dc="http://purl.org/dc/elements/1.1/" '
                'xmlns:dcterms="http://purl.org/dc/terms/" '
                'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">'
                '<dc:title>Web Map</dc:title><dc:creator>web_capture</dc:creator>'
                f'<dcterms:created xsi:type="dcterms:W3CDTF">{now}</dcterms:created>'
                '</cp:coreProperties>'))
            zf.writestr("docProps/app.xml", (
                f'{XML_HEAD}<Properties xmlns="http://schemas.openxmlformats.org/'
                'officeDocument/2006/extended-properties">'
                '<Application>web_capture</Application></Properties>'))
        os.replace(tmp, destination)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return destination
