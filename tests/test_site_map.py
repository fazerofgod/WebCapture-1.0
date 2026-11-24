"""Tests de la cartographie, des relations et de la compatibilité."""

import json
import xml.etree.ElementTree as ET
from dataclasses import asdict, replace

from crawl_assets import PageRecord, write_gallery
from crawl_state import Config, RunStore
from site_map import build_site_map, render_report, render_svg


def record(url, parent=None, title="Page"):
    return PageRecord(
        url=url,
        title=title,
        depth=0 if parent is None else 1,
        parent=parent,
        requested_url=url,
    )


def test_store_keeps_cross_links_after_discovery_limit(tmp_path):
    home = "https://example.com/"
    first = "https://example.com/a"
    second = "https://example.com/b"

    with RunStore(Config(home, max_pages=2, output_dir=tmp_path)) as store:
        store.begin()
        store.complete(record(home), [first, second])

        # Une seule destination entre dans la file, mais les deux liens restent.
        assert len(store.data["scheduled"]) == 2
        assert len(store.data["edges"]) == 2

        store.begin()
        store.complete(record(first, home), [home, second])

        assert {
            (edge["source"], edge["target"])
            for edge in store.data["edges"]
        } == {
            (home, first),
            (home, second),
            (first, home),
            (first, second),
        }


def test_graph_keeps_cycles_without_cyclic_tree(tmp_path):
    home = "https://example.com/"
    child = "https://example.com/a"

    manifest = {
        "config": {"url": home},
        "scheduled": [home, child],
        "state": "completed",
        "links_captured_for": [home, child],
        "edges": [
            {"source": home, "target": child},
            {"source": child, "target": home},
        ],
    }
    (tmp_path / "manifest.json").write_text(
        json.dumps(manifest), encoding="utf-8"
    )

    graph = build_site_map(tmp_path, [
        asdict(record(home)),
        asdict(record(child, home)),
    ])

    assert len(graph["nodes"]) == 2
    assert len(graph["edges"]) == 2
    assert sum(edge["kind"] == "tree" for edge in graph["edges"]) == 1
    assert sum(edge["kind"] == "cross" for edge in graph["edges"]) == 1


def test_historical_results_are_marked_incomplete(tmp_path):
    home = "https://example.com/"
    graph = build_site_map(tmp_path, [asdict(record(home))])

    assert graph["metadata"]["historical_sources_without_links"] == 1


def test_html_data_cannot_close_its_script_element(tmp_path):
    title = "</script><script>alert('unsafe')</script>"
    graph = build_site_map(tmp_path, [
        asdict(record("https://example.com/", title=title))
    ])

    document = render_report(graph).decode("utf-8")
    assert title not in document
    assert "\\u003c/script\\u003e" in document
    assert "__WEB_CAPTURE_DATA__" not in document


def test_svg_is_well_formed(tmp_path):
    graph = build_site_map(tmp_path, [
        asdict(record("https://example.com/", title="Titre & exemple"))
    ])

    root = ET.fromstring(render_svg(graph))
    assert root.tag == "{http://www.w3.org/2000/svg}svg"


def test_gallery_exports_all_expected_files(tmp_path):
    write_gallery(tmp_path, [
        record("https://example.com/", title="Accueil")
    ])

    for filename in (
        "gallery.html",
        "architecture.json",
        "architecture.svg",
    ):
        assert (tmp_path / filename).is_file()


def test_legacy_manifest_keeps_its_data_when_resumed(tmp_path):
    home = "https://example.com/"
    original_record = record(home)

    with RunStore(Config(home, output_dir=tmp_path)) as store:
        store.begin()
        store.complete(original_record, [])

    manifest_path = tmp_path / "manifest.json"
    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    for key in ("graph_version", "edges", "links_captured_for"):
        data.pop(key)
    manifest_path.write_text(json.dumps(data), encoding="utf-8")

    with RunStore(Config(
        home, output_dir=tmp_path, resume=True
    )) as store:
        # La page de départ reçoit discovered_via=['start'] (schéma 2).
        assert store.records == [
            replace(original_record, discovered_via=["start"])
        ]
        assert store.data["edges"] == []
        assert store.data["links_captured_for"] == []
        assert store.data["graph_version"] == 1

    assert list((tmp_path / "data" / "saves").glob("SAUVEGARDE_*"))
