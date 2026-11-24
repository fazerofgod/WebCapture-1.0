"""Chaîne cartographie -> paquet Figma -> plugin (simulateur Node).

Limite honnête : le plugin est testé contre un FAUX objet `figma`
(tests/figma_harness.mjs). Cela ne prouve rien sur le rendu, les
connecteurs attachés ni les polices du vrai Figma.
"""

import hashlib
import json
import random
import shutil
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PIL import Image  # noqa: E402

import figma_bundle  # noqa: E402
from crawl_assets import PageRecord
from figma_bundle import create_figma_bundle, validate_bundle

ROOT = Path(__file__).resolve().parent.parent
HARNESS = ROOT / "tests" / "figma_harness.mjs"
PLUGIN = ROOT / "figma_plugin" / "code.js"
NODE = shutil.which("node")


def make_run(root, count, size=(400, 600), noise=False, titles=None):
    """Crée de faux screenshots PNG, des records et un manifest.json."""
    (root / "screenshots").mkdir(parents=True, exist_ok=True)
    rng = random.Random(7)
    home = "https://example.com/"
    records, edges = [], []
    for index in range(count):
        url = home if index == 0 else f"https://example.com/p{index}"
        parent = None if index == 0 else (
            home if index < 4 else f"https://example.com/p{(index - 1) // 3}"
            if (index - 1) // 3 else home
        )
        relative = f"screenshots/page_{index:04d}.png"
        if noise:
            data = bytes(rng.randrange(256) for _ in range(size[0] * size[1] * 3))
            image = Image.frombytes("RGB", size, data)
        else:
            image = Image.new(
                "RGB", size, (index * 7 % 256, 120, 200 - index % 100)
            )
        image.save(root / relative)
        title = titles[index] if titles else f"Page {index}"
        records.append(PageRecord(
            url=url, title=title, depth=0 if index == 0 else 1,
            screenshot=relative, parent=parent, requested_url=url,
        ))
        if parent:
            edges.append({"source": parent, "target": url})
        if index >= 2:  # lien transversal vers l'accueil
            edges.append({"source": url, "target": home})  # lien de menu
        if index >= 5:  # lien transversal de contenu (hors menu)
            edges.append({
                "source": url, "target": f"https://example.com/p{index - 2}",
            })
    (root / "manifest.json").write_text(json.dumps({
        "state": "completed", "scheduled": [], "edges": edges,
        "links_captured_for": [r.url for r in records],
        "config": {"url": home},
    }), encoding="utf-8")
    return records


def digests(root):
    return {
        str(path): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted((root / "screenshots").glob("*.png"))
    }


def run_harness(export_dir, mode="full"):
    completed = subprocess.run(
        [NODE, str(HARNESS), str(PLUGIN), str(export_dir), mode],
        capture_output=True, text=True, timeout=300,
    )
    try:
        report = json.loads(completed.stdout)
    except ValueError:
        raise AssertionError(
            f"Sortie du harnais illisible : {completed.stdout[:500]!r} "
            f"{completed.stderr[:2000]}"
        )
    failures = [r for r in report["results"] if not r["ok"]]
    assert not failures, f"Échecs du harnais : {failures}"
    assert completed.returncode == 0, completed.stderr
    return report


class Patch:
    """Remplace temporairement des constantes de figma_bundle."""

    def __init__(self, **values):
        self.values = values

    def __enter__(self):
        self.old = {k: getattr(figma_bundle, k) for k in self.values}
        for key, value in self.values.items():
            setattr(figma_bundle, key, value)

    def __exit__(self, *exc):
        for key, value in self.old.items():
            setattr(figma_bundle, key, value)


def test_real_bundle_is_valid_and_originals_untouched(tmp_path):
    records = make_run(tmp_path, 8)
    before = digests(tmp_path)

    path = create_figma_bundle(tmp_path, records)

    assert digests(tmp_path) == before
    assert path.name == "bundle.json"
    assert path.compatibility["ok"], path.compatibility
    assert validate_bundle(path)["ok"]
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["schema"] == 1 and data["graph_schema"] == 1
    assert data["export_id"] == path.parent.name
    assert data["bundle_id"] == {
        "index": 1, "total": 1, "kind": "architecture"
    }
    assert len(data["graph"]["nodes"]) == 8
    assert {e["kind"] for e in data["graph"]["edges"]} == {"tree", "cross"}
    assert all(n.get("preview_base64") for n in data["graph"]["nodes"])
    manifest = json.loads(
        (path.parent / "export_manifest.json").read_text(encoding="utf-8")
    )
    assert manifest["import_order"] == ["bundle.json"]
    text = (path.parent / "IMPORT_FIGMA.txt").read_text(encoding="utf-8")
    assert "n'importe RIEN automatiquement" in text
    assert "Import plugin from manifest" in text
    assert "Resultat : OK" in text
    assert "Figma reel" in text


def test_validate_bundle_rejects_bad_packages(tmp_path):
    records = make_run(tmp_path, 3)
    data = json.loads(
        create_figma_bundle(tmp_path, records).read_text(encoding="utf-8")
    )
    assert validate_bundle(data)["ok"]

    for key, value in (("schema", 2), ("schema", "1"), ("graph_schema", 9)):
        bad = dict(data, **{key: value})
        assert not validate_bundle(bad)["ok"], key
    assert not validate_bundle({"schema": 1})["ok"]
    assert not validate_bundle([])["ok"]
    assert not validate_bundle(tmp_path / "inexistant.json")["ok"]

    evil = json.loads(json.dumps(data))
    evil["graph"]["nodes"][0]["url"] = "javascript:alert(1)"
    report = validate_bundle(evil)
    assert report["stats"]["non_http_urls"] == 1
    assert any("non cliquable" in w for w in report["warnings"])

    orphan = json.loads(json.dumps(data))
    orphan["graph"]["edges"].append(
        {"source": "x://a", "target": "x://b", "kind": "tree"}
    )
    assert validate_bundle(orphan)["stats"]["edges_orphan"] == 1
    assert validate_bundle(orphan)["ok"]  # ignorée, pas fatale


def test_plugin_manifest_has_no_invented_figma_id():
    manifest = json.loads(
        (ROOT / "figma_plugin" / "manifest.json").read_text(encoding="utf-8")
    )
    for key in ("name", "id", "api", "main", "ui", "editorType"):
        assert key in manifest, key
    assert "REMPLACER" in manifest["id"]
    assert not manifest["id"].isdigit()


def test_unreadable_thumbnail_never_fails_architecture(tmp_path):
    records = make_run(tmp_path, 4)
    (tmp_path / records[1].screenshot).write_bytes(b"pas une image")
    path = create_figma_bundle(tmp_path, records)
    data = json.loads(path.read_text(encoding="utf-8"))
    assert len(data["graph"]["nodes"]) == 4
    assert data["export_info"]["previews"]["unavailable"] == 1
    assert data["export_info"]["previews"]["included"] == 3
    assert path.compatibility["ok"]


def test_preview_priority_and_budget_in_real_base64(tmp_path):
    records = make_run(tmp_path, 6)
    # Les pages en erreur passent après les pages capturées.
    records[0] = PageRecord(**{**records[0].__dict__, "status": "capture_error"})
    records[1] = PageRecord(**{**records[1].__dict__, "status": "capture_error"})
    full = json.loads(
        create_figma_bundle(tmp_path, records).read_text(encoding="utf-8")
    )
    one = len(next(
        n["preview_base64"] for n in full["graph"]["nodes"]
    ))
    with Patch(MAX_PREVIEW_BYTES=one * 4 + 10):
        path = create_figma_bundle(tmp_path, records)
    data = json.loads(path.read_text(encoding="utf-8"))
    info = data["export_info"]["previews"]
    assert len(data["graph"]["nodes"]) == 6
    assert info["omitted_by_budget"] == 2
    assert info["encoded_bytes"] <= one * 4 + 10
    with_preview = {
        n["url"] for n in data["graph"]["nodes"] if n.get("preview_base64")
    }
    assert records[0].url not in with_preview
    assert records[1].url not in with_preview
    assert path.compatibility["ok"]


def test_details_split_into_bounded_lots(tmp_path):
    records = make_run(tmp_path, 5, size=(400, 700), noise=True)
    before = digests(tmp_path)
    with Patch(MAX_LOT_BYTES=500 * 1024, TILE_SIZE=200):
        path = create_figma_bundle(tmp_path, records, include_details=True)

    assert digests(tmp_path) == before
    assert path.compatibility["ok"], path.compatibility
    export_dir = path.export_dir
    manifest = json.loads(
        (export_dir / "export_manifest.json").read_text(encoding="utf-8")
    )
    assert manifest["total_bundles"] == len(manifest["bundles"]) > 2
    assert not list(export_dir.glob("page_*"))  # pas de tuiles sur disque
    expected_tiles = 5 * 2 * 4  # 400x700 en tuiles de 200 : 2 x 4
    tiles, seen = 0, set()
    for index, name in enumerate(manifest["import_order"], start=1):
        content = json.loads((export_dir / name).read_text(encoding="utf-8"))
        assert content["bundle_id"]["index"] == index
        assert content["bundle_id"]["total"] == manifest["total_bundles"]
        assert content["export_id"] == manifest["export_id"]
        assert (export_dir / name).stat().st_size <= 500 * 1024 * 1.05
        for page in content["pages"]:
            for tile in page["tiles"]:
                key = (page["id"], tile["x"], tile["y"])
                assert key not in seen
                seen.add(key)
                tiles += 1
    assert tiles == expected_tiles
    assert manifest["compatibility_ok"]
    info = json.loads(path.read_text(encoding="utf-8"))["export_info"]
    assert info["mode"] == "detailed"


def test_oversized_budget_gives_omissions_not_global_error(tmp_path):
    records = make_run(tmp_path, 4, size=(400, 700), noise=True)
    with Patch(MAX_LOT_BYTES=500 * 1024, TILE_SIZE=200,
               MAX_DETAIL_IMAGE_BYTES=300 * 1024):
        path = create_figma_bundle(tmp_path, records, include_details=True)
    data = json.loads(path.read_text(encoding="utf-8"))
    assert len(data["graph"]["nodes"]) == 4  # architecture complète
    assert path.compatibility["ok"]
    text = (path.export_dir / "IMPORT_FIGMA.txt").read_text(encoding="utf-8")
    assert "Omises par budget" in text


def test_secrets_and_script_injection(tmp_path):
    titles = [
        "Accueil",
        "<script>alert(1)</script>",
        "cookie: sessionid=FAKE_123",
        "https://example.com/?token=FAKE_123",
    ]
    records = make_run(tmp_path, 4, titles=titles)
    records[3] = PageRecord(**{
        **records[3].__dict__,
        "url": "https://example.com/p3?token=FAKE_123",
        "error": "cookie: sessionid=FAKE_123",
    })
    with Patch(TILE_SIZE=200):
        path = create_figma_bundle(tmp_path, records, include_details=True)
    for file in path.export_dir.iterdir():
        assert "FAKE_123" not in file.read_text(encoding="utf-8"), file.name
    assert path.compatibility["ok"]
    data = json.loads(path.read_text(encoding="utf-8"))
    # <script> reste du texte inerte : jamais dans un champ URL.
    assert all("<script" not in n["url"] for n in data["graph"]["nodes"])
    # Les ids restent uniques après masquage.
    ids = [n["id"] for n in data["graph"]["nodes"]]
    assert len(ids) == len(set(ids))
    # pages[].title/url masqués dans les lots détaillés.
    lot = json.loads(path.lots[0].read_text(encoding="utf-8"))
    assert all("FAKE_123" not in json.dumps(p) for p in lot["pages"])


def test_plugin_in_node_simulator(tmp_path):
    if NODE is None:
        print("SKIP test_plugin_in_node_simulator : node introuvable")
        return
    records = make_run(tmp_path, 9, size=(400, 700), noise=True)
    with Patch(MAX_LOT_BYTES=600 * 1024, TILE_SIZE=200):
        path = create_figma_bundle(tmp_path, records, include_details=True)
    assert len(path.lots) > 1
    report = run_harness(path.export_dir)
    assert len(report["results"]) > 40


def test_large_bundle_300_nodes(tmp_path):
    records = make_run(tmp_path, 300, size=(500, 400))
    started = time.time()
    path = create_figma_bundle(tmp_path, records)
    produced = time.time() - started
    data = json.loads(path.read_text(encoding="utf-8"))
    assert len(data["graph"]["nodes"]) == 300
    assert path.compatibility["ok"]
    assert path.stat().st_size < figma_bundle.MAX_BUNDLE_BYTES
    assert produced < 120, produced
    if NODE is None:
        print("SKIP partie Node de test_large_bundle_300_nodes")
        return
    report = run_harness(path.export_dir, "perf")
    assert report["elapsed_ms"] < 60000

    # Budget d'aperçus dépassé : toujours 300 cartes, pas d'erreur globale.
    with Patch(MAX_PREVIEW_BYTES=100 * 1024):
        small = create_figma_bundle(tmp_path, records)
    info = json.loads(small.read_text(encoding="utf-8"))["export_info"]
    assert info["previews"]["omitted_by_budget"] > 0
    assert small.compatibility["ok"]
    run_harness(small.export_dir, "perf")


def make_menu_run(root, count=1024, total_edges=60566):
    """Graphe synthétique : arbre + très nombreux liens de menu."""
    (root / "screenshots").mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (40, 40), "white").save(root / "screenshots" / "p.png")
    home = "https://example.com/"
    urls = [home] + [f"https://example.com/p{i}" for i in range(1, count)]
    records, edges, seen = [], [], set()

    def add(source, target, **extra):
        if source != target and (source, target) not in seen:
            seen.add((source, target))
            edges.append({"source": source, "target": target, **extra})

    for index, url in enumerate(urls):
        parent = None if index == 0 else urls[(index - 1) // 3]
        records.append(PageRecord(
            url=url, title=f"P{index}", depth=0 if index == 0 else 1,
            screenshot="screenshots/p.png", parent=parent,
            requested_url=url,
        ))
        if parent:
            add(parent, url)
    menu_targets = urls[1:80]
    for url in urls[:688]:  # liens de menu répétés vers 79 cibles
        for target in menu_targets:
            add(url, target)
    rng = random.Random(3)
    while len(edges) < total_edges:  # liens de contenu
        add(rng.choice(urls), rng.choice(urls))
    (root / "manifest.json").write_text(json.dumps({
        "state": "completed", "scheduled": [], "edges": edges,
        "links_captured_for": urls, "config": {"url": home},
    }), encoding="utf-8")
    return records, len(edges)


def test_menu_links_are_counted_not_drawn(tmp_path):
    records, total = make_menu_run(tmp_path)
    assert total == 60566, total
    path = create_figma_bundle(tmp_path, records)
    assert path.compatibility["ok"], path.compatibility
    data = json.loads(path.read_text(encoding="utf-8"))
    edges = data["graph"]["edges"]
    links = data["export_info"]["links"]
    print("liens synthétique :", links, "arêtes écrites :", len(edges))
    assert len(edges) <= 5000
    assert links["tree"] == 1023
    assert links["cross_total"] == total - 1023
    assert links["cross_total"] == (
        links["cross_menu"] + links["cross_included"]
        + links["cross_omitted"]
    )
    assert links["cross_included"] <= figma_bundle.MAX_FIGMA_CROSS_EDGES
    assert links["cross_menu"] > 50000 and links["cross_omitted"] > 0
    assert len(edges) == links["tree"] + links["cross_included"]
    nodes = {n["id"]: n for n in data["graph"]["nodes"]}
    assert sum(n["links"]["menu_in"] for n in nodes.values()) == links["cross_menu"]
    assert sum(n["links"]["in"] for n in nodes.values()) == total
    # Un paquet produit avec trop d'arêtes est refusé par validate_bundle.
    data["graph"]["edges"] = edges + [dict(edges[-1])] * 4000
    assert not validate_bundle(data)["ok"]
    if NODE is None:
        print("SKIP partie Node de test_menu_links_are_counted_not_drawn")
        return
    run_harness(path.export_dir, "links")


if __name__ == "__main__":
    import tempfile
    import traceback

    failed = 0
    for name, function in sorted(globals().items()):
        if name.startswith("test_") and callable(function):
            with tempfile.TemporaryDirectory() as folder:
                try:
                    if function.__code__.co_argcount:
                        function(Path(folder))
                    else:
                        function()
                    print("OK  ", name)
                except Exception:
                    failed += 1
                    print("FAIL", name)
                    traceback.print_exc()
    raise SystemExit(1 if failed else 0)
