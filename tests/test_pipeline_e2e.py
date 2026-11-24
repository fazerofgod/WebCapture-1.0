"""Chaîne complète sur serveur local : crawl -> export -> paquet Figma -> plugin.

Serveur HTTP loopback uniquement. Ignoré (SkipTest) sans Chromium ou sans
node. Les étapes partagent un état construit paresseusement (crawl, retry,
paquets) dans l'ordre de définition des tests ; le test d'arrêt/reprise est
indépendant. Le plugin est exécuté contre un FAUX objet `figma` (simulateur).
"""

import asyncio
import atexit
import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from crawl_assets import PageRecord  # noqa: E402
from crawl_state import Config, read_manifest, record_key  # noqa: E402
from crawl_workflow import run_workflow  # noqa: E402
from figma_bundle import create_figma_bundle, validate_bundle  # noqa: E402
from site_map import build_site_map  # noqa: E402
from test_engine_errors import Site, html, need_browser  # noqa: E402

HARNESS = ROOT / "tests" / "figma_harness.mjs"
PLUGIN = ROOT / "figma_plugin" / "code.js"
NODE = shutil.which("node")
SECRET = "sessionid=FAKE_E2E_123"
TEXT_SUFFIXES = {".json", ".html", ".xml", ".svg", ".txt", ".js", ".csv"}

_STATE = {}
_CLEANUP = []


@atexit.register
def _cleanup():
    for action in _CLEANUP:
        try:
            action()
        except Exception:  # noqa: BLE001
            pass


def need_all():
    need_browser()
    if NODE is None:
        raise unittest.SkipTest("node introuvable : chaîne Figma ignorée")


def make_site(external_port):
    healed = {"boom": False}

    def boom(handler, number):
        if healed["boom"]:
            return 200, {}, html("Boom rétabli", "/after")
        body = (
            "<html><head><title>Panne</title></head><body><h1>Panne</h1>"
            f"<pre>Cookie: {SECRET}</pre>"
            '<a href="/after">after</a></body></html>'
        ).encode()
        return 500, {"Set-Cookie": f"{SECRET}; Path=/; HttpOnly"}, body

    def go(handler, number):
        return 302, {"Location": f"http://127.0.0.1:{external_port}/land"}, b""

    routes = {
        "/robots.txt": (200, {"Content-Type": "text/plain"},
                        b"User-agent: *\nDisallow: /private\n"),
        "/": (200, {}, html("Accueil", "/a", "/b", "/c", "/err404", "/boom",
                            "/private", "/go", "/export")),
        "/a": (200, {}, html("A", "/", "/b")),            # cycle + transversal
        "/b": (200, {}, html("B", "/a", "/c")),
        "/c": (200, {}, html("C", "/", "/a")),            # cycle
        "/err404": (404, {}, html("Absent")),
        "/boom": boom,
        "/after": (200, {}, html("Après")),
        "/private": (200, {}, html("Secret")),
        "/go": go,
        "/export": (200, {
            "Content-Type": "application/octet-stream",
            "Content-Disposition": 'attachment; filename="data"',
        }, b"binary"),
    }
    return Site(routes), healed


def start_site():
    external = Site({"/land": (200, {}, html("Externe"))})
    external.__enter__()
    _CLEANUP.append(lambda: external.__exit__(None, None, None))
    site, healed = make_site(external.port)
    site.__enter__()
    _CLEANUP.append(lambda: site.__exit__(None, None, None))
    return site, healed, external


def make_config(url, output, **options):
    options.setdefault("delay", 0)
    options.setdefault("retries", 0)
    options.setdefault("capture_http_errors", True)
    return Config(url, output_dir=output, **options)


def auto_emit(info, stop=None, stop_after=None):
    """Approbation automatique ; compte les screenshots avant/après."""
    def emit(event):
        kind = event["kind"]
        if kind == "screenshot":
            info["screenshots"] = info.get("screenshots", 0) + 1
            event["acknowledged"].set()
            if stop is not None and stop_after is not None \
                    and info["screenshots"] >= stop_after:
                stop.set()
        elif kind == "analysis_ready":
            info["summary"] = event["summary"]
            info["pngs_at_approval"] = len(png_files(info["output"]))
            info["shots_at_approval"] = info.get("screenshots", 0)
            event["decision"]["approved"] = True
            event["decision"]["event"].set()
        elif kind == "phase":
            info.setdefault("phases", []).append(event["phase"])
    return emit


def png_files(output):
    folder = Path(output) / "screenshots"
    return sorted(folder.rglob("*.png")) if folder.exists() else []


def sha_map(output):
    return {
        str(p): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in png_files(output)
    }


def pages_by_key(output):
    return {record_key(p): p for p in read_manifest(Path(output))["pages"]}


def records_of(output):
    return [PageRecord(**p) for p in read_manifest(Path(output))["pages"]]


def run(config, **kwargs):
    return asyncio.run(run_workflow(config, **kwargs))


# ------------------------------------------------------------- étapes

def stage_crawl():
    if "crawl" in _STATE:
        return _STATE["crawl"]
    site, healed, external = start_site()
    work = Path(tempfile.mkdtemp(prefix="e2e_"))
    _CLEANUP.append(lambda: shutil.rmtree(work, ignore_errors=True))
    output = work / "run"
    info = {"output": output}
    stats = run(make_config(site.url, output), emit=auto_emit(info))
    _STATE["crawl"] = dict(
        site=site, healed=healed, external=external, output=output,
        info=info, stats=stats, work=work,
    )
    return _STATE["crawl"]


def stage_retry():
    if "retry" in _STATE:
        return _STATE["retry"]
    crawl = stage_crawl()
    site, output = crawl["site"], crawl["output"]
    before_pages = pages_by_key(output)
    before_png = sha_map(output)
    before_hits = dict(site.hits)
    crawl["healed"]["boom"] = True
    targets = [site.url + "boom", site.url + "err404"]
    info = {"output": output}
    run(make_config(site.url, output, resume=True),
        emit=auto_emit(info), retry_urls=targets)
    _STATE["retry"] = dict(
        before_pages=before_pages, before_png=before_png,
        before_hits=before_hits, after_hits=dict(site.hits),
        targets=targets, info=info,
    )
    return _STATE["retry"]


def stage_bundles():
    if "bundles" in _STATE:
        return _STATE["bundles"]
    output = stage_retry() and stage_crawl()["output"]
    records = records_of(output)
    light = create_figma_bundle(output, records)
    detailed = create_figma_bundle(output, records, include_details=True)
    _STATE["bundles"] = dict(light=light, detailed=detailed, records=records)
    return _STATE["bundles"]


def run_harness(export_dir, bundle):
    completed = subprocess.run(
        [NODE, str(HARNESS), str(PLUGIN), str(export_dir), "full",
         str(bundle)],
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


# -------------------------------------------------------------- tests

def test_1_crawl_manifest_statuses_and_relations():
    need_all()
    crawl = stage_crawl()
    site, output, info = crawl["site"], crawl["output"], crawl["info"]

    # Phase d'analyse : zéro capture avant approbation.
    assert info["pngs_at_approval"] == 0, info
    assert info["shots_at_approval"] == 0
    assert info["phases"][:3] == ["analysis", "approval", "captures"], info
    assert info["summary"]["captures"] >= 5

    data = read_manifest(output)
    keys = [record_key(p) for p in data["pages"]]
    assert len(keys) == len(set(keys)), "doublon de page par record_key"
    by = pages_by_key(output)
    expect = {
        "": "success", "a": "success", "b": "success", "c": "success",
        "after": "success", "err404": "error", "boom": "degraded",
        "private": "blocked", "go": "external", "export": "resource",
    }
    got = {path: by[site.url + path]["status"] for path in expect}
    assert got == expect, got
    assert site.hits["/private"] == 0
    assert "Catégorie : robots" in by[site.url + "private"]["error"]
    assert "Catégorie : external_redirect" in by[site.url + "go"]["error"]
    assert "Catégorie : download" in by[site.url + "export"]["error"]

    edges = {(e["source"], e["target"]) for e in data["edges"]}
    a, b, c = (site.url + x for x in "abc")
    assert (a, b) in edges and (b, a) in edges      # cycle a <-> b
    assert (c, site.url) in edges and (site.url, c) in edges   # cycle racine
    graph = build_site_map(output, data["pages"])
    kinds = {e["kind"] for e in graph["edges"]}
    assert {"tree", "cross"} <= kinds, kinds

    # Captures : exactement success + degraded ont un PNG existant.
    shot = [p for p in data["pages"] if p["screenshot"]]
    assert {p["status"] for p in shot} <= {"success", "degraded"}
    assert len(shot) == len(png_files(output)) == 6
    assert all((output / p["screenshot"]).is_file() for p in shot)
    assert data["state"] == "completed" and not data["pending"]
    assert crawl["stats"].screenshots == 6


def test_2_targeted_retry_keeps_successes_and_archives_attempts():
    need_all()
    crawl = stage_crawl()
    site, output = crawl["site"], crawl["output"]
    retry = stage_retry()
    before, targets = retry["before_pages"], retry["targets"]

    after_data = read_manifest(output)
    keys = [record_key(p) for p in after_data["pages"]]
    assert len(keys) == len(set(keys)) == len(before), "doublon après retry"
    after = pages_by_key(output)

    boom = after[site.url + "boom"]
    assert boom["status"] == "success" and boom["screenshot"]
    assert (output / boom["screenshot"]).is_file()
    archived = [
        a["record"] for a in after_data["attempts"]
        if record_key(a["record"]) == site.url + "boom"
    ]
    assert any(r["status"] == "degraded" for r in archived), archived
    assert after[site.url + "err404"]["status"] == "error"

    # Captures réussies conservées : PNG originaux identiques (sha256).
    untouched = [
        p["screenshot"] for k, p in before.items()
        if p["status"] == "success" and p["screenshot"]
        and k not in targets
    ]
    assert untouched
    for relative in untouched:
        path = str(output / relative)
        assert retry["before_png"][path] == hashlib.sha256(
            Path(path).read_bytes()
        ).hexdigest(), relative
    for k, p in before.items():
        if k not in targets:
            assert after[k] == p, k

    # Seules les pages ciblées ont été redemandées.
    for path in ("/a", "/b", "/c", "/", "/after", "/export"):
        assert retry["after_hits"][path] == retry["before_hits"][path], path
    assert retry["info"]["pngs_at_approval"] == len(png_files(output)) - 1


def test_3_figma_bundles_are_valid():
    need_all()
    bundles = stage_bundles()
    for name in ("light", "detailed"):
        path = bundles[name]
        assert path.compatibility["ok"], path.compatibility
        assert validate_bundle(path)["ok"]
    light = json.loads(bundles["light"].read_text(encoding="utf-8"))
    detailed = json.loads(bundles["detailed"].read_text(encoding="utf-8"))
    assert light["export_info"]["mode"] == "architecture"
    assert detailed["export_info"]["mode"] == "detailed"
    assert len(light["graph"]["nodes"]) == len(detailed["graph"]["nodes"])
    ids = [n["id"] for n in light["graph"]["nodes"]]
    assert len(ids) == len(set(ids))
    assert bundles["detailed"].lots, "aucun lot détaillé"
    manifest = json.loads(
        bundles["detailed"].manifest_path.read_text(encoding="utf-8")
    )
    assert manifest["compatibility_ok"]
    assert len(manifest["import_order"]) == 1 + len(bundles["detailed"].lots)


def test_4_real_bundle_in_node_simulator():
    need_all()
    bundles = stage_bundles()
    for name in ("light", "detailed"):
        path = bundles[name]
        report = run_harness(path.export_dir, path)
        assert len(report["results"]) > 30, name
        names = {r["name"] for r in report["results"]}
        assert {"cartes == nœuds", "arêtes tree créées",
                "arêtes cross créées"} <= names
    # Mode détaillé : le scénario « lots » (sans doublon) a bien tourné.
    names = {r["name"] for r in report["results"]}
    assert "lots : cartes sans doublon" in names
    assert "lots répétés : aucune tuile en double" in names
    assert "update : pas de nouveau frame" in names


def test_5_no_fake_cookie_in_any_output_file():
    need_all()
    crawl = stage_crawl()
    stage_bundles()
    output = crawl["output"]
    assert crawl["site"].hits["/boom"] >= 1
    for name in ("manifest.json", "gallery.html"):
        assert (output / name).is_file(), name
    scanned = 0
    leaks = []
    for path in output.rglob("*"):
        if path.is_file() and path.suffix.lower() in TEXT_SUFFIXES:
            scanned += 1
            text = path.read_text(encoding="utf-8", errors="replace")
            if "FAKE_E2E_123" in text:
                leaks.append(str(path.relative_to(output)))
    assert scanned > 10, scanned
    assert not leaks, f"cookie fictif présent dans : {leaks}"


def test_6_stop_during_capture_then_resume_keeps_done_captures():
    need_all()
    site, healed, _external = start_site()
    healed["boom"] = True
    work = Path(tempfile.mkdtemp(prefix="e2e_stop_"))
    _CLEANUP.append(lambda: shutil.rmtree(work, ignore_errors=True))
    output = work / "run"
    stop = threading.Event()
    info = {"output": output}
    run(make_config(site.url, output), stop=stop,
        emit=auto_emit(info, stop=stop, stop_after=2))
    assert info["pngs_at_approval"] == 0
    data = read_manifest(output)
    assert data["state"] == "paused", data["state"]
    done = [p for p in data["pages"] if p["screenshot"]]
    assert 2 <= len(done) < 7, len(done)
    before_png = sha_map(output)
    done_paths = {
        "/" + p["requested_url"].split("/", 3)[-1] if p["requested_url"]
        else "/" for p in done
    }
    hits = dict(site.hits)

    resume = {"output": output}
    stats = run(make_config(site.url, output, resume=True),
                emit=auto_emit(resume))
    final = read_manifest(output)
    assert final["state"] == "completed", final["state"]
    keys = [record_key(p) for p in final["pages"]]
    assert len(keys) == len(set(keys))
    for page in final["pages"]:
        if page["status"] in {"success", "degraded"}:
            assert page["screenshot"], page["url"]
    for path, digest in before_png.items():
        assert hashlib.sha256(Path(path).read_bytes()).hexdigest() == digest
    for path in done_paths:
        assert site.hits[path] == hits[path], f"{path} recapturée"
    assert stats.screenshots == len(png_files(output)) > len(done)


if __name__ == "__main__":
    failed = 0
    for name, function in list(globals().items()):
        if name.startswith("test_") and callable(function):
            try:
                function()
                print("OK  ", name)
            except unittest.SkipTest as exc:
                print("SKIP", name, exc)
            except Exception:
                import traceback
                failed += 1
                print("FAIL", name)
                traceback.print_exc()
    raise SystemExit(1 if failed else 0)
