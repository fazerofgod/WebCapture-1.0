"""Disposition de la carte : modes « Clusters » et « Arbre ».

Port Python de web_report/webmap/layout.js. Module pur (aucune dépendance à
Tk) : entrée = nœuds ``{id, parent, depth, branch}`` dans l'ordre d'arrivée,
sortie = positions du coin haut-gauche de chaque carte, blocs et étiquettes.

Mode Clusters : un bloc par rubrique de niveau 1 (``branch``), une bande par
niveau, regroupement par parent, passage à la ligne au-delà de L cartes par
rangée, nouvelle colonne au-delà de H rangées, puis rangement des blocs en
étagères dont le ratio largeur/hauteur vise ``aspect`` (plus petit que celui de
la fenêtre = blocs plus empilés verticalement).

Stabilité : l'ordre d'entrée est conservé partout ; L et H automatiques sont
quantifiés (paliers) pour ne changer qu'au franchissement d'un seuil.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

CARD_W, CARD_H = 240, 270
GAP_X, GAP_Y, COL_GAP, PAD, HEAD_H = 16, 20, 36, 16, 40
LABEL_H, BLOCK_GAP, ROOT_GAP = 24, 36, 64
TREE_VGAP, TREE_ROW_GAP, ORPHAN_GAP = 56, 32, 120
MAX_AUTO_L = 8
H_CHOICES = (6, 8, 12, 16, 24, 30)
ORPHAN_TITLE = "Hors arborescence"
MODES = ("clusters", "tree")


@dataclass
class Layout:
    positions: dict = field(default_factory=dict)
    blocks: list = field(default_factory=list)
    labels: list = field(default_factory=list)
    bounds: tuple = (0.0, 0.0, 1.0, 1.0)
    mode: str = "clusters"
    L: int = 0
    H: int = 0


def auto_l(count: int) -> int:
    """Cartes par rangée (palier) : jamais plus de MAX_AUTO_L."""
    for limit, value in ((1, 1), (4, 2), (9, 3), (16, 4), (36, 6)):
        if count <= limit:
            return value
    return MAX_AUTO_L


def auto_h(count: int, columns: int, aspect: float) -> int:
    """Rangées par colonne (palier) : bloc de ratio proche de ``aspect``."""
    rows = max(1, math.ceil(count / max(1, columns)))
    best, best_score = H_CHOICES[0], None
    for choice in H_CHOICES:
        width = math.ceil(rows / choice) * columns * (CARD_W + GAP_X)
        height = min(rows, choice) * (CARD_H + GAP_Y)
        score = abs(math.log((width / height) / aspect))
        if best_score is None or score < best_score - 1e-9:
            best, best_score = choice, score
    return best


def visibility(nodes, levels):
    """(ids visibles dans l'ordre, id -> plus proche ancêtre visible)."""
    by_id = {n["id"]: n for n in nodes}
    visible = {
        n["id"] for n in nodes
        if levels is None or n.get("depth") in levels
    }
    vparent = {}
    for node in nodes:
        nid = node["id"]
        if nid not in visible:
            continue
        parent, seen = node.get("parent"), set()
        while parent in by_id and parent not in visible and parent not in seen:
            seen.add(parent)
            parent = by_id[parent].get("parent")
        vparent[nid] = parent if parent in visible else None
    return [n["id"] for n in nodes if n["id"] in visible], vparent


# -- mode Clusters --------------------------------------------------------
def _layout_block(ids, depth_of, L_opt, H_opt, aspect):
    n = len(ids)
    plain = n == 1
    L = L_opt or auto_l(n)
    bands = {}
    for nid in ids:
        bands.setdefault(depth_of[nid], []).append(nid)
    depths = sorted(bands)
    H = H_opt or auto_h(n, min(L, max(len(b) for b in bands.values())),
                        aspect)
    columns = [{"items": [], "rows": 0}]
    max_cols = 1
    for depth in depths:
        band = bands[depth]
        cols = min(L, len(band))
        max_cols = max(max_cols, cols)
        if not plain:
            columns[-1]["items"].append(("label", depth, False))
        for at in range(0, len(band), cols):
            column = columns[-1]
            if column["rows"] >= H:
                carried = None
                if column["items"] and column["items"][-1][0] == "label":
                    carried = column["items"].pop()
                column = {"items": [], "rows": 0}
                columns.append(column)
                if carried:
                    column["items"].append(carried)
                elif not plain:
                    column["items"].append(("label", depth, True))
            column["items"].append(("row", band[at:at + cols]))
            column["rows"] += 1
    pad = 0 if plain else PAD
    head = 0 if plain else HEAD_H
    col_w = max_cols * (CARD_W + GAP_X) - GAP_X
    cards, labels, max_h = [], [], 0
    for ci, column in enumerate(columns):
        y = 0
        cx = pad + ci * (col_w + COL_GAP)
        for item in column["items"]:
            if item[0] == "label":
                text = f"N{item[1]}" + (" (suite)" if item[2] else "")
                labels.append((cx, head + pad + y + 4, text))
                y += LABEL_H
            else:
                for k, nid in enumerate(item[1]):
                    cards.append((nid, cx + k * (CARD_W + GAP_X),
                                  head + pad + y))
                y += CARD_H + GAP_Y
        max_h = max(max_h, y - GAP_Y)
    return {
        "plain": plain, "cards": cards, "labels": labels,
        "w": pad * 2 + len(columns) * col_w + (len(columns) - 1) * COL_GAP,
        "h": pad * 2 + head + max(max_h, 0), "L": L, "H": H,
    }


def _shelf_pack(blocks, aspect, root_h):
    max_w = max(b["w"] for b in blocks)
    sum_w = sum(b["w"] + BLOCK_GAP for b in blocks) - BLOCK_GAP
    steps = 36
    best = None
    for k in range(steps + 1):
        target = max_w * max(sum_w / max_w, 1) ** (k / steps)
        rows, row = [], None
        for b in blocks:
            if row is None or (row["w"] + BLOCK_GAP + b["w"] > target
                               and row["blocks"]):
                row = {"blocks": [], "w": 0, "h": 0}
                rows.append(row)
            row["w"] += (BLOCK_GAP if row["blocks"] else 0) + b["w"]
            row["h"] = max(row["h"], b["h"])
            row["blocks"].append(b)
        w = max(r["w"] for r in rows)
        h = root_h + sum(r["h"] for r in rows) + BLOCK_GAP * (len(rows) - 1)
        score = abs(math.log((w / h) / aspect))
        if (best is None or score < best[3] - 1e-9
                or (abs(score - best[3]) <= 1e-9 and w * h < best[1] * best[2])):
            best = (rows, w, h, score)
    return best


def _cluster_layout(ids, nodes_by_id, root, depth_of, L_opt, H_opt, aspect,
                    out):
    groups, order = {}, []
    root_visible = False
    for nid in ids:
        if nid == root:
            root_visible = True
            continue
        key = nodes_by_id[nid].get("branch")
        if key not in groups:
            groups[key] = []
            order.append(key)
        groups[key].append(nid)
    # blocs dans l'ordre d'arrivée de leur tête ; « hors arborescence » à la fin
    rank = {n: i for i, n in enumerate(nodes_by_id)}
    order.sort(key=lambda k: (k is None, rank.get(k, len(rank))))
    blocks = []
    for key in order:
        block = _layout_block(groups[key], depth_of, L_opt, H_opt, aspect)
        block["key"], block["count"] = key, len(groups[key])
        blocks.append(block)
    root_h = CARD_H + ROOT_GAP if root_visible else 0
    total_w = CARD_W if root_visible else 0
    packed = None
    if blocks:
        packed = _shelf_pack(blocks, aspect, root_h)
        total_w = max(total_w, packed[1])
        out.L = max(b["L"] for b in blocks)
        out.H = max(b["H"] for b in blocks)
    if root_visible:
        out.positions[root] = ((total_w - CARD_W) / 2, 0.0)
    if not packed:
        return
    y = root_h
    for row in packed[0]:
        x = (total_w - row["w"]) / 2
        for b in row["blocks"]:
            for nid, rx, ry in b["cards"]:
                out.positions[nid] = (x + rx, y + ry)
            for lx, ly, text in b["labels"]:
                out.labels.append({"x": x + lx, "y": y + ly, "text": text})
            if not b["plain"]:
                out.blocks.append({
                    "x": x, "y": y, "w": b["w"], "h": b["h"],
                    "branch": b["key"], "count": b["count"],
                    "title": ORPHAN_TITLE if b["key"] is None else None,
                })
            x += b["w"] + BLOCK_GAP
        y += row["h"] + BLOCK_GAP


# -- mode Arbre ------------------------------------------------------------
def _tree_layout(ids, nodes_by_id, root, vparent, L_opt, out):
    kids, roots, orphans = {}, [], []
    for nid in ids:
        parent = vparent.get(nid)
        if parent is not None:
            kids.setdefault(parent, []).append(nid)
        elif nid == root or nodes_by_id[nid].get("branch") is not None:
            roots.append(nid)
        else:
            orphans.append(nid)
    width, height, rows_of = {}, {}, {}

    def chunk(items):
        size = L_opt or auto_l(len(items))
        return [items[i:i + size] for i in range(0, len(items), size)]

    def row_size(row):
        return (sum(width[c] for c in row) + GAP_X * (len(row) - 1),
                max(height[c] for c in row))

    # post-ordre itératif (les parents peuvent arriver après leurs enfants)
    done, stack = set(), [(r, False) for r in reversed(roots + orphans)]
    while stack:
        nid, ready = stack.pop()
        if ready:
            children = kids.get(nid)
            if not children:
                width[nid], height[nid] = CARD_W, CARD_H
            else:
                rows = chunk(children)
                rows_of[nid] = rows
                cw = chh = 0
                for row in rows:
                    rw, rh = row_size(row)
                    cw, chh = max(cw, rw), chh + rh
                chh += TREE_ROW_GAP * (len(rows) - 1)
                width[nid] = max(CARD_W, cw)
                height[nid] = CARD_H + TREE_VGAP + chh
            continue
        if nid in done:
            continue
        done.add(nid)
        stack.append((nid, True))
        for child in reversed(kids.get(nid, ())):
            stack.append((child, False))

    def place(rows, y0, total_w):
        y, todo = y0, []
        for row in rows:
            rw, rh = row_size(row)
            x = (total_w - rw) / 2
            for c in row:
                todo.append((c, x, y))
                x += width[c] + GAP_X
            y += rh + TREE_ROW_GAP
        while todo:
            nid, x0, ny = todo.pop()
            out.positions[nid] = (x0 + (width[nid] - CARD_W) / 2, ny)
            sub = rows_of.get(nid)
            if not sub:
                continue
            yy = ny + CARD_H + TREE_VGAP
            for row in sub:
                rw, rh = row_size(row)
                xx = x0 + (width[nid] - rw) / 2
                for c in row:
                    todo.append((c, xx, yy))
                    xx += width[c] + GAP_X
                yy += rh + TREE_ROW_GAP
        return y - TREE_ROW_GAP

    def size_of(rows):
        if not rows:
            return 0, 0
        return (max(row_size(r)[0] for r in rows),
                sum(row_size(r)[1] for r in rows)
                + TREE_ROW_GAP * (len(rows) - 1))

    main_rows, orphan_rows = chunk(roots) if roots else [], \
        chunk(orphans) if orphans else []
    main_w, _ = size_of(main_rows)
    orphan_w, _ = size_of(orphan_rows)
    total_w = max(main_w, orphan_w, 360 if orphans else 0)
    bottom = place(main_rows, 0, total_w) if roots else -ORPHAN_GAP
    if orphans:
        y0 = bottom + ORPHAN_GAP
        out.labels.append({"x": (total_w - orphan_w) / 2, "y": y0 - 40,
                           "text": ORPHAN_TITLE})
        place(orphan_rows, y0, total_w)


# -- point d'entrée ----------------------------------------------------------
def compute_layout(nodes, levels=None, mode="clusters", L=0, H=0,
                   aspect=0.8, root=None) -> Layout:
    """Positions (x, y) des cartes CARD_W × CARD_H.

    ``nodes`` : liste ordonnée de dicts ``id, parent, depth, branch``
    (``branch`` = id de l'ancêtre de niveau 1, ``None`` pour la racine ou un
    nœud hors arborescence). ``levels`` : niveaux visibles (``None`` = tous) ;
    un nœud masqué disparaît et ses descendants se rattachent à l'ancêtre
    visible le plus proche. ``L``/``H`` : 0 = Auto, sinon 1 à 30.
    """
    aspect = max(0.3, min(4.0, aspect or 0.8))
    L = max(0, min(30, int(L or 0)))
    H = max(0, min(30, int(H or 0)))
    layout = Layout(mode=mode if mode in MODES else "clusters", L=L, H=H)
    nodes = list(nodes)
    by_id = {n["id"]: n for n in nodes}
    if root is None:
        root = next((n["id"] for n in nodes if n.get("parent") is None), None)
    levels = None if levels is None else set(levels)
    ids, vparent = visibility(nodes, levels)
    depth_of = {n["id"]: n.get("depth") or 0 for n in nodes}
    if ids:
        if layout.mode == "tree":
            _tree_layout(ids, by_id, root, vparent, L, layout)
        else:
            _cluster_layout(ids, by_id, root, depth_of, L, H, aspect, layout)
    xs = [p[0] for p in layout.positions.values()]
    ys = [p[1] for p in layout.positions.values()]
    if xs:
        x0, y0 = min(xs), min(ys)
        x1, y1 = max(xs) + CARD_W, max(ys) + CARD_H
        for b in layout.blocks:
            x0, y0 = min(x0, b["x"]), min(y0, b["y"])
            x1, y1 = max(x1, b["x"] + b["w"]), max(y1, b["y"] + b["h"])
        layout.bounds = (x0, y0, x1 - x0, y1 - y0)
    return layout
