"""Zones et visibilité des liens (serveur HTTP local, loopback)."""

import json

import crawl_state
from crawl_state import read_manifest
from test_engine_errors import Site, need_browser, run_crawl


def build_site():
    out = "http://localhost:9/"
    body = f"""<html><head><title>Accueil</title></head><body>
<header><a href="/in-header">h</a></header>
<nav><a href="/in-nav">n</a>
  <ul style="display:none"><li><a href="/both">menu</a></li>
  <li><a href="/mega-only">mega</a></li>
  <li><a href="{out}ext-both">e</a></li>
  <li><a href="{out}ext-menu">e2</a></li></ul></nav>
<main><a href="/both">contenu</a> <a href="{out}ext-both">ext</a>
  <div hidden><a href="/hid-attr">x</a></div>
  <div aria-hidden="true"><a href="/hid-aria">x</a></div>
  <details><summary><a href="/in-summary">s</a></summary>
    <a href="/closed">c</a></details>
</main>
<aside><a href="/in-aside">a</a></aside>
<footer><a href="/in-footer">f</a></footer>
</body></html>"""
    routes = {"/": (200, {}, body.encode("utf-8"))}
    for name in ("in-header", "in-nav", "both", "mega-only", "hid-attr",
                 "hid-aria", "in-summary", "closed", "in-aside", "in-footer"):
        routes["/" + name] = (
            200, {}, f"<html><head><title>{name}</title></head>"
            f"<body>{name}</body></html>".encode(),
        )
    return Site(routes)


def edges_from_root(manifest, base):
    return {
        e["target"][len(base):]: e for e in manifest["edges"]
        if e["source"] == base
    }


def test_zones_and_visibility(tmp_path):
    need_browser()
    with build_site() as site:
        run_crawl(site.url, tmp_path / "o")
        base = site.url
    manifest = read_manifest(tmp_path / "o")
    edges = edges_from_root(manifest, base)
    expected = {
        "in-header": (["header"], True),
        "in-nav": (["nav"], True),
        "in-aside": (["aside"], True),
        "in-footer": (["footer"], True),
        "both": (["main", "nav"], True),
        "mega-only": (["nav"], False),
        "hid-attr": (["main"], False),
        "hid-aria": (["main"], False),
        "in-summary": (["main"], True),
        "closed": (["main"], False),
    }
    for name, (zones, visible) in expected.items():
        assert edges[name]["zones"] == zones, name
        assert edges[name]["visible"] is visible, name
    ext = {
        e["target"]: e for e in manifest["external_links"]
        if e["source"] == base
    }
    assert ext["http://localhost:9/ext-both"]["zones"] == ["main", "nav"]
    assert ext["http://localhost:9/ext-both"]["visible"] is True
    assert ext["http://localhost:9/ext-menu"]["zones"] == ["nav"]
    assert ext["http://localhost:9/ext-menu"]["visible"] is False


def test_merge_is_additive_and_old_manifest_reads(tmp_path):
    entry = {"source": "a", "target": "b"}          # ancienne arête : inconnu
    crawl_state.RunStore._merge_context(entry, {})
    assert "zones" not in entry and "visible" not in entry
    crawl_state.RunStore._merge_context(
        entry, {"zones": ["nav"], "visible": False})
    crawl_state.RunStore._merge_context(
        entry, {"zones": ["main"], "visible": True})
    crawl_state.RunStore._merge_context(
        entry, {"zones": ["nav"], "visible": False})
    assert entry["zones"] == ["main", "nav"] and entry["visible"] is True


def test_old_manifest_without_fields_resumes(tmp_path):
    need_browser()
    with build_site() as site:
        run_crawl(site.url, tmp_path / "o")
        path = tmp_path / "o" / "manifest.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        for item in data["edges"] + data["external_links"]:
            item.pop("zones", None)
            item.pop("visible", None)
        path.write_text(json.dumps(data), encoding="utf-8")
        old = read_manifest(tmp_path / "o")
        assert all("zones" not in e for e in old["edges"])
        run_crawl(site.url, tmp_path / "o", resume=True, max_pages=50)
    again = read_manifest(tmp_path / "o")
    assert len(again["pages"]) == len(old["pages"])
