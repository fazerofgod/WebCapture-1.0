"""Tests de l'export Excel (stdlib uniquement)."""

import re
import time
import unittest
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

import xlsx_export
from xlsx_export import write_site_workbook

M = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
EVIL = "=cmd|' /C calc'!A0"


def node(title, url, parent, depth, **extra):
    return {"title": title, "url": url, "status": "success", "http": 200,
            "parent": parent, "depth": depth, "error": "",
            "deg_in": 1, "deg_out": 2, **extra}


def small_graph():
    nodes = [
        node("Accueil", "https://example.com/", -1, 0),
        node("product", "https://example.com/product", 0, 1),
        node("Détail", "https://example.com/product/x", 1, 2),
        node(EVIL, "https://example.com/e", 0, 1),
        node("+1+1", "https://example.com/t", 0, 1),
        node("Masquée", "https://example.com/m?token=FAKE_XL_TOKEN", 0, 1,
             error="Cookie: sessionid=FAKE_XL_1"),
        node("Piège", "javascript:alert(1)", 0, 1),
        node("Orphelin", "https://example.com/o", -1, 0),
        node("Enfant orphelin", "https://example.com/o/c", 7, 1),
    ]
    return {"meta": {"root": 0}, "nodes": nodes,
            "exits": [{"host": "twitter.com", "n": 2}]}


def links_small():
    return [
        {"source": 0, "target": 1, "kind": "tree"},
        {"source": 0, "target": 1, "kind": "cross", "menu": True,
         "menu_hidden": True, "zones": ["nav"], "visible": False},
        {"source": 2, "target": 1, "kind": "cross", "menu": True,
         "zones": ["header", "nav"], "visible": True},
        {"source": 0, "target": 9, "kind": "external",
         "target_url": "https://twitter.com/x?token=FAKE_XL_TOKEN"},
        {"source": 0, "target": 3, "kind": "redirect"},
    ]


def sheets(path):
    zf = zipfile.ZipFile(path)
    assert zf.testzip() is None
    for name in zf.namelist():
        if name.endswith((".xml", ".rels")):
            ET.fromstring(zf.read(name))
    wb = ET.fromstring(zf.read("xl/workbook.xml"))
    names = [s.get("name") for s in wb.iter(f"{M}sheet")]
    return zf, names


def rows(zf, number):
    root = ET.fromstring(zf.read(f"xl/worksheets/sheet{number}.xml"))
    return list(root.iter(f"{M}row"))


def test_valid_archive_and_sheets(tmp_path):
    out = write_site_workbook(tmp_path / "w.xlsx", small_graph(),
                              links=links_small())
    zf, names = sheets(out)
    assert names == ["Arborescence", "Pages", "Liens"]
    for part in ("[Content_Types].xml", "_rels/.rels", "xl/styles.xml",
                 "xl/_rels/workbook.xml.rels", "docProps/core.xml",
                 "docProps/app.xml"):
        assert part in zf.namelist()
    pages = zf.read("xl/worksheets/sheet2.xml").decode()
    assert "<autoFilter" in pages and 'state="frozen"' in pages
    assert "<cols>" in pages
    assert len(rows(zf, 3)) == 1 + len(links_small())


def test_outline_levels_follow_depth(tmp_path):
    out = write_site_workbook(tmp_path / "w.xlsx", small_graph(),
                              links=[])
    zf, _ = sheets(out)
    xml = zf.read("xl/worksheets/sheet1.xml").decode()
    assert 'summaryBelow="0"' in xml and "outlineLevelRow" in xml
    levels = [int(r.get("outlineLevel", 0)) for r in rows(zf, 1)[1:]]
    # DFS : racine, product, détail, e, t, m, js, puis orphelin et son enfant
    assert levels[:3] == [0, 1, 2]
    assert levels[-2:] == [0, 1]  # le parent invalide (7 -> hors arbre) reste
    assert all(0 <= v <= 7 for v in levels)
    # le parent précède ses enfants
    texts = [t.text for t in ET.fromstring(
        zf.read("xl/worksheets/sheet1.xml")).iter(f"{M}t")]
    assert texts.index("product") < texts.index("Détail")


def test_outline_capped_at_seven(tmp_path):
    nodes = [node(f"n{i}", f"https://e.com/{i}", i - 1, i) for i in range(12)]
    out = write_site_workbook(tmp_path / "w.xlsx",
                              {"meta": {"root": 0}, "nodes": nodes}, links=[])
    zf, _ = sheets(out)
    levels = [int(r.get("outlineLevel", 0)) for r in rows(zf, 1)[1:]]
    assert max(levels) == 7 and len(levels) == 12


def test_hyperlinks_and_formula_injection(tmp_path):
    out = write_site_workbook(tmp_path / "w.xlsx", small_graph(),
                              links=links_small())
    zf, _ = sheets(out)
    raw = b"".join(zf.read(n) for n in zf.namelist())
    assert b"FAKE_XL_1" not in raw and b"FAKE_XL_TOKEN" not in raw
    for number in (1, 2, 3):
        root = ET.fromstring(zf.read(f"xl/worksheets/sheet{number}.xml"))
        formulas = [f.text for f in root.iter(f"{M}f")]
        assert all(f.startswith("HYPERLINK(") for f in formulas), formulas
        assert not any("calc" in f or "MASQU" in f or "javascript" in f
                       for f in formulas)
        if number != 3:
            assert any("https://example.com/product" in f for f in formulas)
        texts = [t.text for t in root.iter(f"{M}t")]
        assert EVIL not in texts and "+1+1" not in texts
        if number != 3:
            assert "'" + EVIL in texts and "'+1+1" in texts
            assert "javascript:alert(1)" in texts  # texte inerte
    # aucune formule ne vient d'un titre : nombre de <f> == URL http(s) saines
    sheet1 = zf.read("xl/worksheets/sheet1.xml").decode()
    # accueil, product, détail, e, t, o, o/c ; ni masquée ni javascript:
    assert sheet1.count("<f>") == 7


def test_64000_links_fast_and_small(tmp_path):
    graph = {"meta": {"root": 0}, "nodes": [
        node(f"Page {i}", f"https://example.com/p/{i}", 0 if i else -1,
             1 if i else 0) for i in range(1024)], "exits": []}

    def gen():
        for i in range(64000):
            yield {"source": i % 1024, "target": (i * 7) % 79, "kind": "cross",
                   "menu": i % 10 != 0, "zones": ["nav"], "visible": True}

    start = time.time()
    out = write_site_workbook(tmp_path / "big.xlsx", graph, links=gen())
    elapsed = time.time() - start
    assert elapsed < 10, elapsed
    assert out.stat().st_size < 12_000_000
    zf, _ = sheets(out)
    assert len(rows(zf, 3)) == 64001


def test_cell_hardening(tmp_path):
    long_title = "x" * 40000
    graph = {"meta": {"root": 0}, "nodes": [
        node("a\x00b\x0bc", "https://example.com/" + "u" * 300, -1, 0),
        node(long_title, "https://example.com/", 0, 1),
        node("@SUM(1)", "https://example.com/q", 0, 1),
    ]}
    out = write_site_workbook(tmp_path / "w.xlsx", graph, links=[])
    zf, _ = sheets(out)
    root = ET.fromstring(zf.read("xl/worksheets/sheet1.xml"))
    texts = [t.text for t in root.iter(f"{M}t")]
    assert "abc" in texts and "'@SUM(1)" in texts
    assert max(len(t) for t in texts) <= 32767
    # URL trop longue pour un littéral de formule : texte
    assert sum(1 for _ in root.iter(f"{M}f")) == 2
