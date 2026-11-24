"""Tests du module pur map_layout (aucun Tk requis).

Exécution : .venv/bin/python -I tests/test_map_layout.py
"""

import random
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import map_layout as ml  # noqa: E402


def make_graph(branches=12, total=1000, seed=7):
    """Racine, `branches` rubriques de niveau 1, puis niveaux 2 et 3."""
    rng = random.Random(seed)
    nodes = [{"id": "root", "parent": None, "depth": 0, "branch": None}]
    for b in range(branches):
        nodes.append({"id": f"b{b}", "parent": "root", "depth": 1,
                      "branch": f"b{b}"})
    deep = []
    while len(nodes) < total:
        b = rng.randrange(branches)
        if deep and rng.random() < 0.4:
            parent = rng.choice(deep)
            if parent["branch"] != f"b{b}":
                continue
            depth = parent["depth"] + 1
            pid = parent["id"]
        else:
            pid, depth = f"b{b}", 2
        node = {"id": f"n{len(nodes)}", "parent": pid, "depth": depth,
                "branch": f"b{b}"}
        nodes.append(node)
        if depth < 4:
            deep.append(node)
    return nodes


def rects(layout):
    return {nid: (x, y, x + ml.CARD_W, y + ml.CARD_H)
            for nid, (x, y) in layout.positions.items()}


def overlapping(layout):
    """Paires de cartes dont les rectangles s'intersectent (balayage)."""
    items = sorted(rects(layout).items(), key=lambda kv: kv[1][0])
    active, found = [], []
    for nid, r in items:
        active = [(o, q) for o, q in active if q[2] > r[0]]
        for other, q in active:
            if r[1] < q[3] and q[1] < r[3]:
                found.append((nid, other))
        active.append((nid, r))
    return found


def test_clusters_are_tall_and_disjoint_on_1000_nodes():
    nodes = make_graph()
    assert len(nodes) == 1000
    layout = ml.compute_layout(nodes, aspect=0.8)
    assert set(layout.positions) == {n["id"] for n in nodes}
    _x, _y, w, h = layout.bounds
    assert h / w >= 0.6, (w, h)
    assert overlapping(layout) == []
    assert layout.L <= ml.MAX_AUTO_L


def test_lower_target_aspect_stacks_blocks_vertically():
    nodes = make_graph(branches=16, total=400)
    tall = ml.compute_layout(nodes, aspect=0.4).bounds
    wide = ml.compute_layout(nodes, aspect=3.0).bounds
    assert tall[3] / tall[2] > wide[3] / wide[2]


def test_blocks_do_not_overlap_each_other():
    layout = ml.compute_layout(make_graph(), aspect=0.8)
    blocks = layout.blocks
    assert blocks
    for i, a in enumerate(blocks):
        for b in blocks[i + 1:]:
            assert (a["x"] + a["w"] <= b["x"] or b["x"] + b["w"] <= a["x"]
                    or a["y"] + a["h"] <= b["y"] or b["y"] + b["h"] <= a["y"])


def test_tree_mode_has_no_overlap():
    layout = ml.compute_layout(make_graph(), mode="tree")
    assert len(layout.positions) == 1000
    assert overlapping(layout) == []
    root_y = layout.positions["root"][1]
    assert all(layout.positions[f"b{b}"][1] > root_y for b in range(12))


def test_hidden_levels_attach_to_nearest_visible_ancestor():
    nodes = [
        {"id": "r", "parent": None, "depth": 0, "branch": None},
        {"id": "a", "parent": "r", "depth": 1, "branch": "a"},
        {"id": "b", "parent": "a", "depth": 2, "branch": "a"},
        {"id": "c", "parent": "b", "depth": 3, "branch": "a"},
    ]
    visible, vparent = ml.visibility(nodes, {0, 1, 3})
    assert visible == ["r", "a", "c"] and vparent["c"] == "a"
    tree = ml.compute_layout(nodes, levels={0, 1, 3}, mode="tree")
    assert set(tree.positions) == {"r", "a", "c"}
    assert tree.positions["c"][1] > tree.positions["a"][1] > \
        tree.positions["r"][1]
    clusters = ml.compute_layout(nodes, levels={0, 1, 3})
    assert set(clusters.positions) == {"r", "a", "c"}
    assert overlapping(clusters) == []
    # tout masqué sauf la racine : une seule carte, pas d'erreur
    assert set(ml.compute_layout(nodes, levels={0}).positions) == {"r"}
    assert ml.compute_layout(nodes, levels=set()).positions == {}


def single_block(count):
    nodes = [{"id": "r", "parent": None, "depth": 0, "branch": None},
             {"id": "a", "parent": "r", "depth": 1, "branch": "a"}]
    nodes += [{"id": f"p{i}", "parent": "a", "depth": 2, "branch": "a"}
              for i in range(count)]
    return nodes


def test_L_and_H_are_applied():
    layout = ml.compute_layout(single_block(20), L=4, H=2)
    cards = [(layout.positions[f"p{i}"]) for i in range(20)]
    xs = sorted({x for x, _ in cards})
    col_w = 4 * (ml.CARD_W + ml.GAP_X) - ml.GAP_X + ml.COL_GAP
    columns = {}
    for x, y in cards:
        columns.setdefault(int((x - xs[0]) // col_w), set()).add(y)
    assert len(columns) == 3                       # 20 cartes / (L=4 × H=2)
    assert all(len(ys) <= 2 for ys in columns.values())
    per_row = {}
    for x, y in cards:
        per_row.setdefault((int((x - xs[0]) // col_w), y), []).append(x)
    assert max(len(v) for v in per_row.values()) == 4
    assert overlapping(layout) == []
    assert (layout.L, layout.H) == (4, 2)
    # H=Auto / L=Auto : paliers bornés
    auto = ml.compute_layout(single_block(200))
    assert 1 <= auto.L <= ml.MAX_AUTO_L and auto.H in ml.H_CHOICES


def relative_blocks(layout, nodes, skip):
    by_branch = {}
    for n in nodes:
        if n["branch"] is not None and n["branch"] != skip:
            by_branch.setdefault(n["branch"], []).append(n["id"])
    out = {}
    for branch, ids in by_branch.items():
        x0 = min(layout.positions[i][0] for i in ids)
        y0 = min(layout.positions[i][1] for i in ids)
        out[branch] = {i: (layout.positions[i][0] - x0,
                           layout.positions[i][1] - y0) for i in ids}
    return out


def test_adding_nodes_keeps_other_blocks_internally_unchanged():
    nodes = make_graph(branches=8, total=300)
    for fixed in ({"L": 0, "H": 0}, {"L": 3, "H": 5}):
        before = ml.compute_layout(nodes, **fixed)
        more = nodes + [
            {"id": f"new{i}", "parent": "b7", "depth": 2, "branch": "b7"}
            for i in range(9)]
        after = ml.compute_layout(more, **fixed)
        assert relative_blocks(before, nodes, "b7") == \
            relative_blocks(after, more, "b7")
        assert overlapping(after) == []


def test_arrival_order_is_kept_inside_a_band():
    nodes = single_block(30)
    layout = ml.compute_layout(nodes, L=3, H=4)
    col_w = 3 * (ml.CARD_W + ml.GAP_X) - ml.GAP_X + ml.COL_GAP
    x0 = min(layout.positions[f"p{i}"][0] for i in range(30))

    def key(i):
        x, y = layout.positions[f"p{i}"]
        return (int((x - x0) // col_w), y, x)
    assert sorted(range(30), key=key) == list(range(30))


def test_layout_is_deterministic_and_handles_edge_cases():
    nodes = make_graph(total=200)
    assert ml.compute_layout(nodes).positions == \
        ml.compute_layout(nodes).positions
    assert ml.compute_layout([]).positions == {}
    lone = [{"id": "r", "parent": None, "depth": 0, "branch": None}]
    assert ml.compute_layout(lone).positions == {"r": (0.0, 0.0)}
    orphans = lone + [{"id": f"o{i}", "parent": None, "depth": 0,
                       "branch": None} for i in range(5)]
    for mode in ml.MODES:
        layout = ml.compute_layout(orphans, mode=mode)
        assert len(layout.positions) == 6 and overlapping(layout) == []


if __name__ == "__main__":
    failures = 0
    for name, test in sorted(globals().items()):
        if name.startswith("test_") and callable(test):
            try:
                test()
                print("OK  ", name)
            except Exception as exc:  # noqa: BLE001
                failures += 1
                print("FAIL", name, repr(exc))
    sys.exit(1 if failures else 0)
