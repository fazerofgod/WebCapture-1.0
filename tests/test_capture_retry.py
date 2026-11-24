"""Capture ciblée (capture_only_urls) et éligibilité du bouton « Retenter ».

Serveur HTTP loopback uniquement. Les tests Playwright sont ignorés sans
Chromium.
"""

import asyncio
import hashlib
import sys
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from crawl_diagnostics import capture_retry_state  # noqa: E402
from crawl_state import Config, read_manifest, record_key  # noqa: E402
from crawl_workflow import run_workflow  # noqa: E402
from test_engine_errors import Site, fast_backoff, html, need_browser  # noqa: E402

ROBOTS = (200, {"Content-Type": "text/plain"},
          b"User-agent: *\nDisallow: /private\n")


def config(site, output, **options):
    options.setdefault("delay", 0)
    options.setdefault("retries", 0)
    return Config(site.url, output_dir=output, **options)


def refuse_emit(event):
    """Analyse seule : l'approbation est refusée, aucune capture."""
    if event["kind"] == "analysis_ready":
        event["decision"]["approved"] = False
        event["decision"]["event"].set()


def screenshot_ack(event):
    if event["kind"] == "screenshot":
        event["acknowledged"].set()


def analyse(site, output, **options):
    asyncio.run(run_workflow(config(site, output, **options), emit=refuse_emit))


def only(site, output, urls, emit=screenshot_ack, stop=None, **options):
    return asyncio.run(run_workflow(
        config(site, output, **options), emit=emit, stop=stop,
        capture_only_urls=urls,
    ))


def pages(output):
    return {record_key(p): p for p in read_manifest(output)["pages"]}


def sha(output, relative):
    return hashlib.sha256((Path(output) / relative).read_bytes()).hexdigest()


def pngs(output):
    folder = Path(output) / "screenshots"
    return {
        str(p.relative_to(output)): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in folder.rglob("*.png")
    } if folder.exists() else {}


def basic_routes(**extra):
    routes = {
        "/robots.txt": ROBOTS,
        "/": (200, {}, html("Accueil", "/a", "/b", "/gone", "/private",
                            "/flaky")),
        "/a": (200, {}, html("A")),
        "/b": (200, {}, html("B")),
        "/gone": (404, {}, b"absent"),
        "/private": (200, {}, html("Privé")),
    }
    routes.update(extra)
    return routes


# ------------------------------------------------------------ éligibilité

def test_capture_retry_state_rules():
    def rec(status, error="", screenshot=""):
        return {"status": status, "error": error, "screenshot": screenshot}

    assert capture_retry_state(rec("success"))[0] == "enabled"
    assert capture_retry_state(rec("capture_error", "x"))[0] == "enabled"
    assert capture_retry_state(rec("degraded"))[0] == "enabled"
    for category in ("network", "timeout", "http_429", "http_5xx",
                     "capture_failed", "internal"):
        assert capture_retry_state(
            rec("error", f"Catégorie : {category}\nmsg")
        )[0] == "enabled", category
    for category, word in (("http_404", "404"), ("http_410", "410"),
                           ("http_401_403", "401")):
        state, reason = capture_retry_state(
            rec("error", f"Catégorie : {category}\nmsg")
        )
        assert state == "disabled" and word in reason
    assert capture_retry_state(rec("error", "HTTP 404 Not Found"))[0] \
        == "disabled"
    for status in ("blocked", "external", "resource"):
        assert capture_retry_state(rec(status)) == (None, "")
    assert capture_retry_state(
        rec("error", "Catégorie : download\nx")
    )[0] is None
    assert capture_retry_state(rec("success", screenshot="a.png")) \
        == (None, "")
    assert capture_retry_state(
        rec("degraded", screenshot="a.png")
    )[0] is None


# ----------------------------------------------------------------- moteur

def test_analysed_only_page_is_captured_and_others_untouched(tmp_path):
    need_browser()
    out = tmp_path / "run"
    with Site(basic_routes()) as site:
        analyse(site, out)
        assert not pngs(out)
        only(site, out, [site.url + "b"])
        before = pngs(out)
        assert len(before) == 1
        site.hits.clear()
        events = []

        def emit(event):
            events.append(event["kind"])
            screenshot_ack(event)

        only(site, out, [site.url + "a"], emit=emit)
        after = pngs(out)
        assert len(after) == 2
        for name, digest in before.items():
            assert after[name] == digest
        assert set(site.hits) <= {"/a", "/robots.txt", "/favicon.ico"}, \
            dict(site.hits)
        assert site.hits["/a"] == 1
        recs = pages(out)
        assert recs[site.url + "a"]["screenshot"]
        assert recs[site.url + "b"]["screenshot"]
        assert not recs[site.url]["screenshot"]
        assert {"record", "screenshot"} <= set(events)
        manifest = read_manifest(out)
        assert len(manifest["pages"]) == len(recs)
        assert manifest["workflow"]["active_capture"] is None
        assert not (out / ".crawl.lock").exists()


def test_transient_failure_is_retried_and_old_attempt_archived(tmp_path):
    need_browser()
    out = tmp_path / "run"

    def flaky(handler, number):
        if number <= 2:
            return 503, {}, b"<html><body>indisponible</body></html>"
        return 200, {}, html("Rétablie")

    with Site(basic_routes(**{"/flaky": flaky})) as site, fast_backoff():
        analyse(site, out)
        record = pages(out)[site.url + "flaky"]
        assert record["status"] == "error" and not record["screenshot"]
        assert capture_retry_state(record)[0] == "enabled"
        count = len(read_manifest(out)["pages"])
        only(site, out, [site.url + "flaky"], retries=1)
        assert site.hits["/flaky"] == 3
        manifest = read_manifest(out)
        record = pages(out)[site.url + "flaky"]
        assert record["status"] == "success" and record["screenshot"]
        assert len(manifest["pages"]) == count
        archived = [a for a in manifest["attempts"]
                    if record_key(a["record"]) == site.url + "flaky"]
        assert len(archived) == 1
        assert archived[0]["record"]["status"] == "error"


def test_404_page_is_not_recaptured_and_not_duplicated(tmp_path):
    need_browser()
    out = tmp_path / "run"
    with Site(basic_routes()) as site:
        analyse(site, out)
        before = read_manifest(out)
        record = pages(out)[site.url + "gone"]
        assert record["status"] == "error"
        assert capture_retry_state(record)[0] == "disabled"
        site.hits.clear()
        only(site, out, [site.url + "gone"])
        after = read_manifest(out)
        assert site.hits["/gone"] == 0
        assert len(after["pages"]) == len(before["pages"])
        assert after["attempts"] == before["attempts"]
        assert pages(out)[site.url + "gone"] == record


def test_page_turning_404_stays_single_capture_error(tmp_path):
    need_browser()
    out = tmp_path / "run"
    routes = basic_routes()
    with Site(routes) as site:
        analyse(site, out)
        count = len(read_manifest(out)["pages"])
        routes["/a"] = (404, {}, b"absent")
        only(site, out, [site.url + "a"])
        manifest = read_manifest(out)
        record = pages(out)[site.url + "a"]
        assert record["status"] == "capture_error"
        assert not record["screenshot"]
        assert len(manifest["pages"]) == count


def test_robots_denied_page_is_not_captured(tmp_path):
    need_browser()
    out = tmp_path / "run"
    with Site(basic_routes()) as site:
        analyse(site, out)
        before = pages(out)[site.url + "private"]
        assert before["status"] == "blocked"
        site.hits.clear()
        only(site, out, [site.url + "private"])
        assert site.hits["/private"] == 0
        assert pages(out)[site.url + "private"] == before
        assert not pngs(out)


def test_robots_reloaded_blocks_analysed_page(tmp_path):
    need_browser()
    out = tmp_path / "run"
    routes = basic_routes()
    routes["/robots.txt"] = (200, {"Content-Type": "text/plain"}, b"")
    with Site(routes) as site:
        analyse(site, out)
        assert pages(out)[site.url + "private"]["status"] == "success"
        routes["/robots.txt"] = ROBOTS
        site.hits.clear()
        logs = []
        only(site, out, [site.url + "private"],
             emit=lambda e: logs.append(e["message"])
             if e["kind"] == "log" else None)
        assert site.hits["/private"] == 0
        assert not pages(out)[site.url + "private"]["screenshot"]
        assert any("robots" in message for message in logs)


def test_stop_during_capture_leaves_clean_state(tmp_path):
    need_browser()
    out = tmp_path / "run"
    with Site(basic_routes()) as site:
        analyse(site, out)
        before = read_manifest(out)
        stop = threading.Event()

        def emit(event):
            if event["kind"] == "page":
                stop.set()

        only(site, out, [site.url + "a"], emit=emit, stop=stop)
        after = read_manifest(out)
        assert not (out / ".crawl.lock").exists()
        assert after["workflow"]["active_capture"] is None
        assert after["workflow"]["phase"] == before["workflow"]["phase"]
        assert after["workflow"]["approved"] == before["workflow"]["approved"]
        assert after["state"] in {"paused", "completed"}
        assert not pages(out)[site.url + "a"]["screenshot"]
        assert len(after["pages"]) == len(before["pages"])
        assert not pngs(out)


def test_existing_successful_capture_is_never_overwritten(tmp_path):
    need_browser()
    out = tmp_path / "run"
    with Site(basic_routes()) as site:
        analyse(site, out)
        only(site, out, [site.url + "a"])
        before = read_manifest(out)
        digests = pngs(out)
        assert len(digests) == 1
        site.hits.clear()
        only(site, out, [site.url + "a"])
        after = read_manifest(out)
        assert site.hits["/a"] == 0
        assert pngs(out) == digests
        assert after["pages"] == before["pages"]
        assert after["attempts"] == before["attempts"]
