"""Tests de l'export Web_Map (pack portable hors ligne)."""

import hashlib
import json
import os
import random
import re
import time
import unittest
from pathlib import Path

from PIL import Image, ImageDraw

import web_map
from web_map import create_web_map

BASE = "https://example.com"
TITLE_XSS = "<script>alert(1)</script>"
TOKEN_URL = f"{BASE}/p3?token=FAKE_TOKEN_1"
ERROR = "HTTP 404 Not Found\nCookie: sessionid=FAKE_123"
SECRETS = (b"FAKE_TOKEN_1", b"FAKE_123")


def make_png(path: Path, seed: int):
    rng = random.Random(seed)
    base = Image.linear_gradient("L").resize((960, 600)).convert("RGB")
    grain = Image.effect_noise((960, 600), 18).convert("RGB")
    img = Image.blend(base, grain, 0.35)
    draw = ImageDraw.Draw(img)
    for _ in range(40):
        x, y = rng.randrange(900), rng.randrange(560)
        draw.rectangle(
            [x, y, x + rng.randrange(20, 160), y + rng.randrange(10, 60)],
            fill=tuple(rng.randrange(256) for _ in range(3)),
        )
    path.parent.mkdir(parents=True, exist_ok=True)
    img.save(path, "PNG")


def page(url, title, depth, parent=None, shot=None, **extra):
    return {
        "url": url, "title": title, "depth": depth,
        "screenshot": shot, "thumbnail": None, "width": 1280, "height": 800,
        "parent": parent, "requested_url": url, "status": "success",
        "error": "", "forms": [], "redirect_chain": [], "discovered_via": ["links"],
        **extra,
    }


def make_run(root: Path) -> Path:
    run = root / "run"
    run.mkdir()
    home = f"{BASE}/"
    pages = [page(home, "Accueil", 0, None, "shots/home.png",
                  discovered_via=["start"], forms=[{
                      "action": f"{BASE}/search", "method": "GET",
                      "field_count": 2, "field_types": ["text"],
                      "has_password": False, "internal": True}])]
    names = ["a", "b", "c", TOKEN_URL, "p4", "p5", "p6", "p7", "p8", "p9", "p10"]
    for index, name in enumerate(names):
        url = name if name.startswith("http") else f"{BASE}/{name}"
        depth = 2 if index in (4, 5, 6) else 1
        parent = f"{BASE}/a" if depth == 2 else home
        title = TITLE_XSS if index == 1 else f"Page {name}"
        pages.append(page(url, title, depth, parent, f"shots/{index}.png"))
    for index in range(len(names)):
        make_png(run / "shots" / f"{index}.png", index)
    make_png(run / "shots" / "home.png", 99)
    by_url = {p["url"]: p for p in pages}
    # index 9 -> capture manquante ; 10 -> corrompue (dernier = p10)
    by_url[f"{BASE}/p9"]["screenshot"] = "shots/absent.png"
    (run / "shots" / "10.png").write_bytes(b"pas une image")
    # erreur avec secrets fictifs, sans capture
    by_url[f"{BASE}/p5"].update(status="error", error=ERROR, screenshot=None)
    # formulaire avec mot de passe vers un domaine externe
    by_url[f"{BASE}/b"]["forms"] = [{
        "action": "https://pay.example.net/login?token=FAKE_TOKEN_1",
        "method": "POST", "field_count": 3, "field_types": ["password"],
        "has_password": True, "internal": False}]
    # redirection vers l'extérieur (conservée telle quelle)
    by_url[f"{BASE}/p6"].update(
        status="external",
        redirect_chain=[{"url": f"{BASE}/p6", "status": 301},
                        {"url": "https://other.org/landing", "status": None}],
    )
    edges = [{"source": home, "target": p["url"]} for p in pages[1:4]]
    edges += [{"source": f"{BASE}/a", "target": p["url"]} for p in pages[5:8]]
    edges += [
        {"source": f"{BASE}/a", "target": f"{BASE}/b"},
        {"source": f"{BASE}/a", "target": f"{BASE}/c", "new_window": True,
         "text": "Doc"},
        {"source": home, "target": f"{BASE}/p8"},
        {"source": home, "target": f"{BASE}/p9"},
        {"source": home, "target": f"{BASE}/p10"},
        {"source": home, "target": TOKEN_URL},
    ]
    manifest = {
        "schema": 2, "graph_version": 1,
        "config": {"url": home, "max_pages": 50},
        "scheduled": [p["url"] for p in pages], "pending": [], "active": None,
        "pages": pages, "edges": edges, "attempts": [],
        "links_captured_for": [home], "warnings": [], "state": "completed",
        "sitemap": {}, "external_links": [
            {"source": home, "target": "https://twitter.com/x?token=FAKE_TOKEN_1",
             "text": "Tw", "new_window": True},
            {"source": f"{BASE}/a", "target": "https://twitter.com/y"},
        ],
    }
    (run / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return run


def snapshot(root: Path):
    return {
        str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(root.rglob("*")) if p.is_file()
    }


def files(pack: Path):
    return [p for p in pack.rglob("*") if p.is_file()]


def test_pack_content_and_safety(tmp_path):
    run = make_run(tmp_path)
    before = snapshot(run)
    calls = []
    result = create_web_map(run, progress=lambda d, t: calls.append((d, t)))
    pack = result.path

    assert pack.parent == run / "exports"
    assert re.fullmatch(r"Web_Map_example\.com_\d{8}-\d{6}", pack.name)
    for name in ("index.html", "LISEZMOI.txt", "compression_report.txt",
                 "assets/app.js", "assets/app.css", "assets/data.js",
                 "assets/links.js", "Web_Map_example.com.xlsx"):
        assert (pack / name).is_file(), name
    assert result.index_html == pack / "index.html"
    assert calls and calls[-1][0] == calls[-1][1] == len(calls)

    # PNG sources intacts ; run intact hors exports/
    after = snapshot(run)
    assert {k: v for k, v in after.items() if not k.startswith("exports/")} \
        == before
    assert not any(k.startswith("exports/") for k in before)

    # images : 12 pages, 2 sans image exploitable (manquante, corrompue) + erreur
    tiles = list((pack / "assets" / "tiles").iterdir())
    cards = list((pack / "assets" / "cards").iterdir())
    previews = list((pack / "assets" / "previews").iterdir())
    assert len(tiles) == 9 and len(cards) == 9 and len(previews) == 9
    assert all(p.suffix == ".jpg" for p in tiles + cards + previews)
    assert not (pack / "assets" / "images").exists()
    assert result.stats["pages"] == 12 and result.stats["images"] == 9
    assert result.stats["images_after"] < result.stats["images_before"]
    assert result.stats["saved_percent"] > 0
    assert result.stats["pack_bytes"] >= sum(p.stat().st_size for p in tiles)
    assert len(result.warnings) >= 2
    assert result.report.failed_count == 0 or result.report.total_after > 0

    # secrets absents de tous les fichiers du pack
    for path in files(pack):
        content = path.read_bytes()
        for secret in SECRETS:
            assert secret not in content, (path, secret)

    # data.js : script non échappé impossible
    data_js = (pack / "assets" / "data.js").read_text(encoding="utf-8")
    assert data_js.startswith("window.__WEB_MAP__ = ")
    assert "</script>" not in data_js.lower() and "<script" not in data_js.lower()
    assert "<" not in data_js and ">" not in data_js
    payload = json.loads(data_js[len("window.__WEB_MAP__ = "):].rstrip(";\n"))
    meta = payload["meta"]
    assert meta["format"] == 2 and meta["pages"] == 12 == len(payload["nodes"])
    assert meta["excel"] == "Web_Map_example.com.xlsx"
    assert meta["links_file"] == "assets/links.js"
    assert meta["link_context"] is False
    for key in ("tree", "cross", "menu", "menu_hidden", "redirect", "form",
                "external", "new_window"):
        assert key in meta["counts"]
    assert meta["counts"]["redirect"] and meta["counts"]["form"]
    assert meta["counts"]["external"] and meta["counts"]["new_window"]
    titles = [n["title"] for n in payload["nodes"]]
    assert TITLE_XSS in titles  # décodé = texte, jamais du HTML
    assert any("[MASQUÉ]" in n["error"] for n in payload["nodes"])
    count = len(payload["nodes"])
    assert len(payload["edges"]) % 5 == 0
    kinds = {payload["edges"][i + 2] for i in range(0, len(payload["edges"]), 5)}
    assert {2, 3, 4, 5} <= kinds
    assert any(t >= count for t in payload["edges"][1::5])  # sorties
    assert payload["exits"] and all("host" in e for e in payload["exits"])
    assert all(len(v) <= 10 for v in payload["edge_items"].values())
    root = meta["root"]
    assert payload["nodes"][root]["parent"] == -1
    assert any(n["parent"] == root and n["branch"] == i
               for i, n in enumerate(payload["nodes"]))
    assert all("x" not in n and "img" not in n for n in payload["nodes"])

    # links.js : tableau plat d'entiers par groupes de 3
    links_js = (pack / "assets" / "links.js").read_text(encoding="utf-8")
    assert links_js.startswith("window.__WEB_MAP_LINKS__ = ")
    links = json.loads(links_js[len("window.__WEB_MAP_LINKS__ = "):]
                       .rstrip(";\n"))["cross"]
    assert links and len(links) % 3 == 0
    assert len(links) // 3 == meta["counts"]["cross"]
    assert all(isinstance(v, int) for v in links)
    assert all(0 <= s < count and 0 <= t < count
               for s, t in zip(links[0::3], links[1::3]))
    assert len(data_js) < 20000

    # chemins d'images : tous dans le pack et sûrs
    for node in payload["nodes"]:
        paths = [node["card"], node["preview"]] + [t["src"] for t in node["tiles"]]
        assert bool(node["tiles"]) == bool(node["card"]) == bool(node["preview"])
        for path in filter(None, paths):
            assert not path.startswith(("/", ".."))
            assert (pack / path).resolve().is_relative_to(pack.resolve())
            assert re.fullmatch(
                r"assets/(cards|previews)/[0-9a-f]{16}\.jpg|"
                r"assets/tiles/[0-9a-f]{16}_\d\d\.jpg", path)
        for tile in node["tiles"]:
            assert tile["w"] == node["img_w"] and tile["h"] <= 1600
    index = (pack / "index.html").read_text(encoding="utf-8")
    assert 'href="assets/app.css"' in index and 'src="assets/app.js"' in index
    assert "http://" not in index and "https://" not in index
    assert "Content-Security-Policy" in index


def test_unique_folders_and_destination_root(tmp_path):
    run = make_run(tmp_path)
    first = create_web_map(run, include_full_images=False)
    second = create_web_map(run, include_full_images=False)
    assert first.path != second.path and first.path.is_dir() and second.path.is_dir()
    assert not list((first.path / "assets" / "tiles").iterdir())
    assert (first.path / "assets" / "cards").is_dir()
    assert list((first.path / "assets" / "cards").iterdir())

    run_state = snapshot(run)
    destination = tmp_path / "out"
    third = create_web_map(run, destination_root=destination, quality=60)
    assert third.path.parent == destination
    assert snapshot(run) == run_state  # aucune écriture dans le run
    assert third.stats["quality"] == 60
    try:
        create_web_map(run, destination_root=destination, quality=10)
    except ValueError:
        pass
    else:
        raise AssertionError("qualité hors plage acceptée")
    assert len(list(destination.iterdir())) == 1  # rien de créé sur erreur


def test_records_argument_and_escape_attempt(tmp_path):
    run = make_run(tmp_path)
    manifest = json.loads((run / "manifest.json").read_text(encoding="utf-8"))
    records = manifest["pages"]
    records[1]["screenshot"] = "../../etc/passwd"
    result = create_web_map(run, records=records,
                            destination_root=tmp_path / "out")
    assert any("refusé" in w for w in result.warnings)
    for path in files(result.path):
        assert path.resolve().is_relative_to(result.path.resolve())


def test_menu_flags_from_zones(tmp_path):
    run = make_run(tmp_path)
    manifest = json.loads((run / "manifest.json").read_text(encoding="utf-8"))
    home = f"{BASE}/"
    # p4/p5/p6 ont pour parent /a : les liens depuis l'accueil sont transversaux
    manifest["edges"] += [
        {"source": home, "target": f"{BASE}/p4", "zones": ["nav", "header"],
         "visible": False},
        {"source": home, "target": f"{BASE}/p5", "zones": ["nav", "main"],
         "visible": True},
        {"source": home, "target": f"{BASE}/p6", "zones": ["footer"],
         "visible": True},
    ]
    (run / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    pack = create_web_map(run, destination_root=tmp_path / "out").path
    data_js = (pack / "assets" / "data.js").read_text(encoding="utf-8")
    payload = json.loads(data_js[len("window.__WEB_MAP__ = "):].rstrip(";\n"))
    links_js = (pack / "assets" / "links.js").read_text(encoding="utf-8")
    cross = json.loads(links_js[len("window.__WEB_MAP_LINKS__ = "):]
                       .rstrip(";\n"))["cross"]
    index = {n["url"]: i for i, n in enumerate(payload["nodes"])}
    flags = {(cross[i], cross[i + 1]): cross[i + 2]
             for i in range(0, len(cross), 3)}
    src = index[home]
    assert payload["meta"]["link_context"] is True
    assert flags[(src, index[f"{BASE}/p4"])] & 3 == 3  # menu + caché
    assert flags[(src, index[f"{BASE}/p5"])] & 3 == 0  # zone main
    assert flags[(src, index[f"{BASE}/p6"])] & 3 == 1  # menu visible
    assert flags[(index[f"{BASE}/a"], index[f"{BASE}/c"])] & 8  # nouvelle fenêtre
    assert payload["meta"]["counts"]["menu_hidden"] == 1


# ---------------------------------------------------------------- navigateur
def _chromium():
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            return os.path.exists(p.chromium.executable_path)
    except Exception:
        return False


def _until(page_, js, timeout=5000):
    """Attend qu'une expression JS soit vraie (wait_for_function viole la CSP)."""
    end = time.time() + timeout / 1000
    while time.time() < end:
        if page_.evaluate(f"() => {js}"):
            return
        page_.wait_for_timeout(100)
    raise AssertionError(f"délai dépassé : {js}")


def _state(page_, boxes=False):
    return page_.evaluate(
        "(b) => window.__webmapDebug.state(b)", boxes)


def _settle(page_, timeout=6000):
    """Attend une vue stable (transition d3 terminée) et une disposition au repos."""
    end = time.time() + timeout / 1000
    last = None
    while time.time() < end:
        st = _state(page_)
        key = (round(st["k"], 4), round(st["x"], 1), round(st["y"], 1),
               st["animating"])
        if key == last and not st["animating"]:
            return st
        last = key
        page_.wait_for_timeout(180)
    raise AssertionError("vue instable")


def _frame(page_):
    """Durée jusqu'à la prochaine frame peinte (ms) et durée du dernier rendu."""
    return page_.evaluate(
        "() => new Promise(r => { const t0 = performance.now();"
        " requestAnimationFrame(() => requestAnimationFrame(() =>"
        " r(performance.now() - t0))); })")


def _screen(page_, index, st=None):
    """Centre d'un nœud en coordonnées de page."""
    st = st or _state(page_)
    box = page_.evaluate("(i) => window.__webmapDebug.nodeBox(i)", index)
    canvas = page_.locator("canvas.mapcanvas").bounding_box()
    return (canvas["x"] + st["x"] + (box["x"] + box["w"] / 2) * st["k"],
            canvas["y"] + st["y"] + (box["y"] + box["h"] / 2) * st["k"])


def _watch(page_, console, requests, dialogs):
    page_.on("console", lambda m: console.append(m.text)
             if m.type in ("error", "warning") else None)
    page_.on("pageerror", lambda e: console.append(str(e)))
    page_.on("request", lambda r: requests.append(r.url))
    page_.on("dialog", lambda d: (dialogs.append(d.message), d.dismiss()))


def _payload(pack):
    data_js = (pack / "assets" / "data.js").read_text(encoding="utf-8")
    return json.loads(data_js[len("window.__WEB_MAP__ = "):].rstrip(";\n"))


def make_context_run(root: Path) -> Path:
    """Run de test avec zones/visibilité (liens de menu, menu masqué)."""
    run = make_run(root)
    manifest = json.loads((run / "manifest.json").read_text(encoding="utf-8"))
    home = f"{BASE}/"
    manifest["edges"] += [
        {"source": home, "target": f"{BASE}/p4", "zones": ["nav", "header"],
         "visible": False},
        {"source": home, "target": f"{BASE}/p5", "zones": ["nav", "main"],
         "visible": True},
        {"source": home, "target": f"{BASE}/p6", "zones": ["footer"],
         "visible": True},
    ]
    (run / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return run


def test_real_browser_file_url(tmp_path):
    if not _chromium():
        raise unittest.SkipTest("Chromium Playwright indisponible")
    from playwright.sync_api import sync_playwright

    run = make_context_run(tmp_path)
    pack = create_web_map(run, destination_root=tmp_path / "out").path
    payload = _payload(pack)
    nodes = payload["nodes"]
    count = len(nodes)
    by_depth = {}
    for n in nodes:
        by_depth[n["depth"]] = by_depth.get(n["depth"], 0) + 1
    n01 = by_depth[0] + by_depth[1]
    xss = next(i for i, n in enumerate(nodes) if n["title"] == TITLE_XSS)
    console, requests, dialogs = [], [], []

    with sync_playwright() as p:
        browser = p.chromium.launch()
        page_ = browser.new_page(viewport={"width": 1500, "height": 900})
        _watch(page_, console, requests, dialogs)
        page_.goto((pack / "index.html").as_uri())
        _until(page_, "window.__webmapDebug && "
               "window.__webmapDebug.drawnNodes() > 0", 10000)
        st = _settle(page_)
        assert st["visibleNodes"] == count and st["mode"] == "clusters"
        assert 1 <= page_.evaluate("() => window.__webmapDebug.drawnNodes()") <= count
        assert page_.locator("canvas.mapcanvas").count() == 1
        assert page_.locator(".react-flow").count() == 0
        page_.screenshot(path="/tmp/wc_webmap_overview.png")
        all_bounds = page_.evaluate("() => window.__webmapDebug.layoutBounds()")

        # Excel : lien de téléchargement vers le classeur du pack
        link = page_.get_by_role("link", name="Exporter en Excel")
        assert link.get_attribute("href") == payload["meta"]["excel"]
        assert link.get_attribute("download") is not None
        assert (pack / payload["meta"]["excel"]).is_file()

        # double-clic : centre et zoome sur la page ; clic : inspecteur
        x, y = _screen(page_, xss, st)
        page_.mouse.dblclick(x, y)
        st = _settle(page_)
        assert st["k"] >= 0.79 and st["lod"] == 2, st
        x, y = _screen(page_, xss, st)
        canvas = page_.locator("canvas.mapcanvas").bounding_box()
        assert abs(x - (canvas["x"] + canvas["width"] / 2)) < 6
        _until(page_, "window.__webmapDebug.decoded() >= 1", 5000)
        page_.mouse.move(x, y)
        assert page_.evaluate(
            "() => document.querySelector('canvas.mapcanvas').style.cursor"
        ) == "pointer"
        page_.mouse.click(x, y)
        inspector = page_.locator("aside[aria-label=Inspecteur]")
        inspector.locator("h3").first.wait_for()
        assert inspector.locator("h3").first.inner_text() == TITLE_XSS
        assert "Ouvrir la page" in inspector.inner_text()
        assert inspector.locator("img.insp-img").get_attribute("src") \
            .startswith("assets/previews/")
        assert page_.locator("script").count() == 2
        page_.wait_for_timeout(300)
        assert dialogs == []
        assert _state(page_)["selected"] == xss
        page_.screenshot(path="/tmp/wc_webmap_zoom.png")
        # cartes : seules les cartes visibles sont décodées
        assert page_.evaluate("() => window.__webmapDebug.decoded()") <= count

        # URL masquée : jamais un lien cliquable
        assert page_.locator("a[href*='MASQU']").count() == 0

        # clic dans le vide : désélection
        page_.get_by_role("button", name="Tout voir").click()
        st = _settle(page_)
        page_.mouse.click(canvas["x"] + 8, canvas["y"] + canvas["height"] - 8)
        _until(page_, "window.__webmapDebug.state().selected === -1", 3000)

        # couches : liens de menu basculables, links.js chargé à la demande
        assert not any(u.endswith("links.js") for u in requests)
        page_.locator("input[data-layer=cross]").check()
        _until(page_, "window.__webmapDebug.state().linksState === 'ready'", 5000)
        assert any(u.endswith("assets/links.js") for u in requests)
        assert page_.get_by_text("nouvelle exploration nécessaire").count() == 0

        def edges():
            page_.wait_for_timeout(100)
            _frame(page_)
            _frame(page_)
            return page_.evaluate("() => window.__webmapDebug.drawnEdges()")

        hidden_box = page_.locator("input[data-option=menu-hidden]")
        assert hidden_box.is_disabled()  # menu non affiché
        base = edges()
        page_.locator("input[data-option=menu]").check()
        with_menu = edges()
        assert with_menu > base, (base, with_menu)
        assert not hidden_box.is_disabled()
        hidden_box.check()
        with_hidden = edges()
        assert with_hidden > with_menu, (with_menu, with_hidden)
        hidden_box.uncheck()
        page_.locator("input[data-option=menu]").uncheck()
        assert edges() == base

        for layer in ("redirect", "form", "external", "new_window"):
            page_.locator(f"input[data-layer={layer}]").check()
        _until(page_, "window.__webmapDebug.state().exits >= 1", 4000)
        assert edges() > base
        assert page_.locator(".banner[data-banner=limited]").count() == 0
        page_.screenshot(path="/tmp/wc_webmap_layers.png")
        for layer in ("cross", "redirect", "form", "external", "new_window"):
            page_.locator(f"input[data-layer={layer}]").uncheck()
        _until(page_, "window.__webmapDebug.state().exits === 0", 4000)

        # niveaux : N0 + N1 seuls -> carte compacte
        for level in sorted(k for k in by_depth if k >= 2):
            page_.locator(f"input[data-level='{level}']").uncheck()
        _until(page_, f"window.__webmapDebug.state().visibleNodes === {n01}", 4000)
        page_.get_by_role("button", name="Tout voir").click()
        _settle(page_)
        assert page_.evaluate("() => window.__webmapDebug.drawnNodes()") == n01
        small = page_.evaluate("() => window.__webmapDebug.layoutBounds()")
        assert small["w"] < all_bounds["w"] or small["h"] < all_bounds["h"]
        assert small["w"] * small["h"] < all_bounds["w"] * all_bounds["h"]
        page_.screenshot(path="/tmp/wc_webmap_clusters_n0n1.png")
        for level in sorted(k for k in by_depth if k >= 2):
            page_.locator(f"input[data-level='{level}']").check()
        _until(page_, f"window.__webmapDebug.state().visibleNodes === {count}", 4000)
        _settle(page_)

        # disposition : L et H modifient la disposition ; mode Arbre
        before = page_.evaluate("() => window.__webmapDebug.layoutBounds()")
        page_.locator("#opt-L").fill("1")
        _until(page_, "window.__webmapDebug.state().L === 1", 3000)
        with_l = page_.evaluate("() => window.__webmapDebug.layoutBounds()")
        assert with_l != before
        page_.locator("#opt-H").fill("2")
        _until(page_, "window.__webmapDebug.state().H === 2", 3000)
        with_h = page_.evaluate("() => window.__webmapDebug.layoutBounds()")
        assert with_h != with_l
        persisted = page_.evaluate(
            "() => { try { return Object.keys(localStorage).length } "
            "catch (e) { return -1 } }")
        page_.locator("button[data-mode=tree]").click()
        _until(page_, "window.__webmapDebug.state().mode === 'tree'", 3000)
        assert page_.locator("#opt-H").is_disabled()
        tree = page_.evaluate("() => window.__webmapDebug.layoutBounds()")
        assert tree != with_h
        page_.locator("button[data-mode=clusters]").click()
        _until(page_, "window.__webmapDebug.state().mode === 'clusters'", 3000)
        if persisted > 0:  # localStorage disponible : réglages mémorisés
            page_.reload()
            _until(page_, "window.__webmapDebug && "
                   "window.__webmapDebug.state() && "
                   "window.__webmapDebug.state().L === 1", 8000)
            assert page_.evaluate("() => window.__webmapDebug.state().H") == 2
        page_.locator("#opt-L").fill("")
        page_.locator("#opt-H").fill("")
        _until(page_, "window.__webmapDebug.state().L === 0", 3000)

        # export des positions affichées
        with page_.expect_download() as info:
            page_.get_by_role("button", name="Exporter les positions").click()
        exported = json.loads(Path(info.value.path()).read_text(encoding="utf-8"))
        assert exported["mode"] == "clusters" and exported["L"] == "auto"
        assert exported["levels"] == sorted(by_depth)
        assert len(exported["nodes"]) == count

        # recherche : surligne et centre ; ⌘F / Ctrl+F
        page_.keyboard.press("Control+f")
        assert page_.evaluate(
            "() => document.activeElement.getAttribute('aria-label')"
        ) == "Recherche"
        page_.get_by_label("Recherche").fill("Page p7")
        page_.wait_for_timeout(900)
        assert "1 résultat" in page_.locator(".count").first.inner_text()
        page_.get_by_label("Recherche").fill("")

        # galerie virtualisée
        page_.get_by_role("tab", name="Galerie").click()
        page_.wait_for_selector(".gcard")
        assert 1 <= page_.locator(".gcard").count() < 60
        assert page_.locator(".gcard", has_text="alert(1)").count() == 1
        _until(page_, "[...document.querySelectorAll('.gcard img')]"
               ".some(i => i.complete && i.naturalWidth > 0)", 5000)
        assert page_.locator(".gcard img").first.get_attribute("src") \
            .startswith("assets/cards/")
        page_.screenshot(path="/tmp/wc_webmap_gallery.png")

        # visionneuse : tranches chargées paresseusement
        page_.locator(".gcard .gimg:not([disabled])").first.click()
        viewer = page_.locator("[role=dialog]")
        viewer.wait_for()
        assert "1 / 9" in viewer.inner_text()
        _until(page_, "[...document.querySelectorAll('.overlay .tile')]"
               ".some(i => i.complete && i.naturalWidth > 0)", 5000)
        page_.screenshot(path="/tmp/wc_webmap_viewer.png")
        page_.keyboard.press("ArrowRight")
        assert "2 / 9" in viewer.inner_text()
        page_.keyboard.press("Escape")
        assert page_.locator("[role=dialog]").count() == 0
        # retour sur la carte depuis la galerie
        page_.locator(".gcard").first.get_by_role(
            "button", name="Voir sur la carte").click()
        _until(page_, "window.__webmapDebug && window.__webmapDebug.state() "
               "&& window.__webmapDebug.drawnNodes() > 0", 6000)
        browser.close()

    assert console == [], console
    assert dialogs == []
    outside = [u for u in requests if not u.startswith(("file:", "data:", "blob:"))]
    assert outside == [], outside


# ------------------------------------------------- pack synthétique (perf)
BIG_LEVELS = [1, 76, 250, 300, 200, 130, 67]  # 1024 pages, profondeur 6
BIG_LINKS = 64000
BIG_MENU_TARGETS = 79


def make_big_run(root: Path, pages=1024) -> Path:
    """Run synthétique à l'échelle d'un vrai site, images factices petites."""
    rng = random.Random(7)
    run = root / "bigrun"
    (run / "shots").mkdir(parents=True)
    for k in range(8):
        img = Image.linear_gradient("L").resize((320, 200)).convert("RGB")
        draw = ImageDraw.Draw(img)
        for _ in range(12):
            x, y = rng.randrange(260), rng.randrange(160)
            draw.rectangle([x, y, x + rng.randrange(20, 90), y + rng.randrange(10, 40)],
                           fill=tuple(rng.randrange(256) for _ in range(3)))
        img.save(run / "shots" / f"{k}.png", "PNG")

    levels, urls, depth_of, parent_of = [], [], [], []
    for depth, size in enumerate(BIG_LEVELS):
        ids = []
        for j in range(size):
            idx = len(urls)
            urls.append(f"{BASE}/" if idx == 0 else f"{BASE}/s{depth}/p{idx}")
            depth_of.append(depth)
            prev = levels[depth - 1] if depth else []
            if depth == 0:
                parent_of.append(None)
            elif depth == 2 and j < 86:
                parent_of.append(prev[0])  # un parent à 86 enfants
            elif depth == 2:
                parent_of.append(prev[1 + (j - 86) % (len(prev) - 1)])
            else:
                parent_of.append(prev[j % len(prev)])
            ids.append(idx)
        levels.append(ids)
    assert len(urls) == pages
    records = []
    for idx, url in enumerate(urls):
        parent = parent_of[idx]
        rec = page(url, f"Page {idx} — {'rubrique' if depth_of[idx] == 1 else 'article'}",
                   depth_of[idx], urls[parent] if parent is not None else None,
                   f"shots/{idx % 8}.png",
                   discovered_via=["start"] if idx == 0 else ["links"])
        if idx % 97 == 5:
            rec.update(status="error", error="HTTP 500", screenshot=None)
        records.append(rec)
    n = len(urls)
    targets = rng.sample(range(n), BIG_MENU_TARGETS)
    edges, seen = [], set()
    tree = {(parent_of[i], i) for i in range(n) if parent_of[i] is not None}
    per_source = int(BIG_LINKS * 0.9 / n)
    for s in range(n):
        for t in rng.sample(targets, per_source):
            if s != t and (s, t) not in seen and (s, t) not in tree:
                seen.add((s, t))
                edges.append({"source": urls[s], "target": urls[t],
                              "zones": [rng.choice(["nav", "header", "footer"])],
                              "visible": rng.random() > 0.05})
    while len(edges) < BIG_LINKS:
        s, t = rng.randrange(n), rng.randrange(n)
        if s != t and (s, t) not in seen and (s, t) not in tree:
            seen.add((s, t))
            edges.append({"source": urls[s], "target": urls[t],
                          "zones": ["main"], "visible": True})
    external = [{"source": urls[rng.randrange(n)],
                 "target": f"https://host{rng.randrange(40)}.example.org/x{k}",
                 "text": "Ext", "new_window": k % 3 == 0}
                for k in range(600)]
    manifest = {
        "schema": 2, "graph_version": 1,
        "config": {"url": urls[0], "max_pages": n},
        "scheduled": urls, "pending": [], "active": None,
        "pages": records, "edges": edges, "attempts": [],
        "links_captured_for": [urls[0]], "warnings": [], "state": "completed",
        "sitemap": {}, "external_links": external,
    }
    (run / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return run


def _heap_mb(cdp):
    metrics = cdp.send("Performance.getMetrics")["metrics"]
    value = next(m["value"] for m in metrics if m["name"] == "JSHeapUsedSize")
    return value / 1024 / 1024


def test_big_site_performance(tmp_path):
    if not _chromium():
        raise unittest.SkipTest("Chromium Playwright indisponible")
    from playwright.sync_api import sync_playwright

    run = make_big_run(tmp_path)
    pack = create_web_map(run, destination_root=tmp_path / "out",
                          include_full_images=False, include_excel=False).path
    payload = _payload(pack)
    assert payload["meta"]["pages"] == 1024
    assert payload["meta"]["counts"]["cross"] >= 60000
    assert payload["meta"]["counts"]["menu"] >= 0.85 * payload["meta"]["counts"]["cross"]
    assert payload["meta"]["link_context"] is True
    cross_total = payload["meta"]["counts"]["cross"]
    n01 = sum(1 for n in payload["nodes"] if n["depth"] <= 1)
    console, requests, dialogs = [], [], []
    report = {}

    with sync_playwright() as p:
        browser = p.chromium.launch()
        page_ = browser.new_page(viewport={"width": 1500, "height": 900})
        cdp = page_.context.new_cdp_session(page_)
        cdp.send("Performance.enable")
        _watch(page_, console, requests, dialogs)

        t0 = time.perf_counter()
        page_.goto((pack / "index.html").as_uri())
        _until(page_, "window.__webmapDebug && "
               "window.__webmapDebug.drawnNodes() > 0", 15000)
        report["premier_rendu_s"] = round(time.perf_counter() - t0, 2)
        assert report["premier_rendu_s"] < 3, report
        st = _settle(page_)
        assert st["visibleNodes"] == 1024
        page_.screenshot(path="/tmp/wc_webmap_overview.png")
        report["tas_initial_mo"] = round(_heap_mb(cdp), 1)

        # toutes les couches + liens de menu
        page_.locator("input[data-layer=cross]").check()
        _until(page_, "window.__webmapDebug.state().linksState === 'ready'", 15000)
        for layer in ("redirect", "form", "external", "new_window"):
            page_.locator(f"input[data-layer={layer}]").check()
        t1 = time.perf_counter()
        page_.locator("input[data-option=menu]").check()
        page_.locator("input[data-option=menu-hidden]").check()
        report["frame_apres_couches_ms"] = round(_frame(page_), 1)
        report["bascule_couches_ms"] = round((time.perf_counter() - t1) * 1000, 1)
        assert report["frame_apres_couches_ms"] < 500, report
        st = _state(page_)
        assert st["limited"] and st["linksTotal"] > 3000
        banner = page_.locator(".banner[data-banner=limited]").inner_text()
        assert "liens : sélectionnez une page pour voir les siens" in banner
        digits = re.sub(r"\D", "", banner.split(" liens")[0])
        assert int(digits) >= cross_total  # couches externes comprises
        report["banniere"] = banner
        report["dernier_rendu_ms"] = round(_state(page_)["lastFrameMs"], 1)
        assert report["dernier_rendu_ms"] < 500
        # toute la page est dessinée : pas de flèches individuelles à ce zoom
        _settle(page_)
        page_.screenshot(path="/tmp/wc_webmap_layers.png")

        # sélectionner une page : seuls ses liens sont dessinés
        root_box = page_.evaluate("() => window.__webmapDebug.nodeBox(0)")
        x, y = _screen(page_, 0)
        page_.mouse.click(x, y)
        _until(page_, "window.__webmapDebug.state().selected === 0", 3000)
        page_.wait_for_timeout(300)
        report["liens_page_selectionnee"] = page_.evaluate(
            "() => window.__webmapDebug.drawnEdges()")
        assert report["liens_page_selectionnee"] < 3000
        page_.locator("input[data-option=menu]").uncheck()
        page_.locator("input[data-option=menu-hidden]").uncheck()
        report["tas_apres_couches_mo"] = round(_heap_mb(cdp), 1)
        for layer in ("cross", "redirect", "form", "external", "new_window"):
            page_.locator(f"input[data-layer={layer}]").uncheck()
        canvas = page_.locator("canvas.mapcanvas").bounding_box()
        page_.mouse.click(canvas["x"] + 6, canvas["y"] + canvas["height"] - 6)
        _until(page_, "window.__webmapDebug.state().selected === -1", 3000)

        # N0 + N1 : carte compacte (77 cartes)
        for level in range(2, 7):
            page_.locator(f"input[data-level='{level}']").uncheck()
        _until(page_, f"window.__webmapDebug.state().visibleNodes === {n01}", 5000)
        page_.get_by_role("button", name="Tout voir").click()
        _settle(page_)
        assert page_.evaluate("() => window.__webmapDebug.drawnNodes()") == n01 == 77
        page_.screenshot(path="/tmp/wc_webmap_clusters_n0n1.png")
        for level in range(2, 7):
            page_.locator(f"input[data-level='{level}']").check()
        _until(page_, "window.__webmapDebug.state().visibleNodes === 1024", 5000)
        page_.get_by_role("button", name="Tout voir").click()
        _settle(page_)

        # parcours de toute la carte au zoom « carte » : images bornées à 250
        bounds = page_.evaluate("() => window.__webmapDebug.layoutBounds()")
        k = 0.8
        step_x, step_y = 1500 / k * 0.9, 900 / k * 0.9
        peak, positions = 0, 0
        y = bounds["y"]
        while y < bounds["y"] + bounds["h"] + step_y:
            x = bounds["x"]
            while x < bounds["x"] + bounds["w"] + step_x:
                page_.evaluate("([x, y, k]) => window.__webmapDebug.goTo(x, y, k)",
                               [x, y, k])
                _until(page_, "window.__webmapDebug.state().loading === 0 && "
                       "window.__webmapDebug.state().queued === 0", 8000)
                peak = max(peak, page_.evaluate(
                    "() => window.__webmapDebug.decoded()"))
                assert page_.evaluate(
                    "() => window.__webmapDebug.state().loading") <= 8
                positions += 1
                x += step_x
            y += step_y
        report["positions_parcourues"] = positions
        report["images_decodees_max"] = peak
        assert 0 < peak <= 250, report
        decoded_end = page_.evaluate("() => window.__webmapDebug.decoded()")
        assert decoded_end <= 250
        _settle(page_)
        # vue de cartes au zoom proche, sur une rubrique pleine
        first = page_.evaluate("() => window.__webmapDebug.nodeBox(1)")
        page_.evaluate("([x, y, k]) => window.__webmapDebug.goTo(x, y, k)",
                       [first["x"] + 700, first["y"] + 250, 0.8])
        _until(page_, "window.__webmapDebug.state().loading === 0", 8000)
        page_.wait_for_timeout(300)
        page_.screenshot(path="/tmp/wc_webmap_zoom.png")
        report["tas_final_mo"] = round(_heap_mb(cdp), 1)
        assert report["tas_final_mo"] < 300 and report["tas_apres_couches_mo"] < 300

        # galerie : virtualisée sur 1024 pages
        page_.get_by_role("tab", name="Galerie").click()
        page_.wait_for_selector(".gcard")
        assert page_.locator(".gcard").count() < 60
        page_.evaluate("() => { const g = document.querySelector('.gallery');"
                       " g.scrollTop = g.scrollHeight; }")
        page_.wait_for_timeout(500)
        assert 0 < page_.locator(".gcard").count() < 60
        browser.close()

    print("PERF", json.dumps(report, ensure_ascii=False))
    assert console == [], console[:5]
    assert dialogs == []
    outside = [u for u in requests if not u.startswith(("file:", "data:", "blob:"))]
    assert outside == [], outside[:5]
