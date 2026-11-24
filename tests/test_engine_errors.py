"""Moteur : erreurs, retries bornés, capture dégradée.

Serveur HTTP local (loopback) uniquement. Les tests Playwright exigent
Chromium : ils sont ignorés proprement (unittest.SkipTest) s'il manque.
Les fonctions pures sont testées sans navigateur.
"""

import asyncio
import builtins
import contextlib
import logging
import threading
import time
import unittest
from collections import Counter
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import crawler
import crawl_workflow
from crawl_assets import PageRecord
from crawl_diagnostics import (
    PROBLEM_STATUSES, classify_record, matches_record,
)
from crawl_state import Config, RunStore, read_manifest
from crawler import (
    CrawlError, DownloadDetected, ExternalDestination, HTTPResponseError,
    ResourceExcluded, RobotsDenied, backoff_delay, classify_failure, crawl,
    effective_retries, parse_args, parse_retry_after, preserve_success,
    should_auto_retry,
)
from robots_policy import RobotsPolicy, RobotsUnavailable, StopRequested


# --------------------------------------------------------------- pures

def _response(status, headers=None):
    return SimpleNamespace(
        status=status, status_text="x", url="http://127.0.0.1/",
        headers=headers or {},
    )


def test_classify_failure_statuses_and_exceptions():
    assert classify_failure(404) == "http_404"
    assert classify_failure(410) == "http_410"
    assert classify_failure(401) == classify_failure(403) == "http_401_403"
    assert classify_failure(429) == "http_429"
    assert classify_failure(500) == classify_failure(503) == "http_5xx"
    assert classify_failure(HTTPResponseError(_response(502))) == "http_5xx"
    assert classify_failure(RobotsDenied("x")) == "robots"
    assert classify_failure(ExternalDestination("x")) == "external_redirect"
    assert classify_failure(DownloadDetected("x")) == "download"
    assert classify_failure(ResourceExcluded("x")) == "download"
    assert classify_failure(CrawlError("x")) == "internal"
    assert classify_failure(ValueError("x")) == "internal"
    assert classify_failure(asyncio.TimeoutError()) == "timeout"
    assert classify_failure(
        crawler.PlaywrightTimeoutError("Timeout 30000ms exceeded")
    ) == "timeout"
    assert classify_failure(
        crawler.PlaywrightError("net::ERR_CONNECTION_RESET at http://x")
    ) == "network"
    assert classify_failure(
        crawler.PlaywrightError("Download is starting")
    ) == "download"
    assert classify_failure(ConnectionResetError()) == "network"
    assert all(
        classify_failure(c) in crawler.FAILURE_CATEGORIES
        for c in (200, 400, 404, 599)
    )


def test_auto_retry_rules():
    for category in ("network", "timeout", "http_429", "http_5xx"):
        assert should_auto_retry(category, 0, 2)
        assert should_auto_retry(category, 1, 2)
        assert not should_auto_retry(category, 2, 2)
        assert not should_auto_retry(category, 0, 0)
    for category in (
        "http_404", "http_410", "http_401_403", "robots",
        "external_redirect", "download", "internal", "capture_failed",
    ):
        assert not should_auto_retry(category, 0, 5)
    # Plafond dur : jamais plus de 5, même si demandé davantage.
    assert not should_auto_retry("network", 5, 99)
    assert effective_retries(SimpleNamespace(retries=99)) == 5
    assert effective_retries(SimpleNamespace(retries=-3)) == 0
    assert effective_retries(Config("http://127.0.0.1/")) == 2


def test_backoff_is_bounded_exponential_and_deterministic():
    values = [backoff_delay(n, key="k") for n in range(8)]
    assert values == [backoff_delay(n, key="k") for n in range(8)]
    assert all(0 < v <= 30 for v in values)
    assert backoff_delay(0, key="k") <= 1.0
    assert backoff_delay(3, key="k") >= 4.0     # 8 s * [0.5, 1]
    assert backoff_delay(40, key="k") <= 30
    assert backoff_delay(2, base=0.01, cap=0.02) <= 0.02
    assert backoff_delay(1, key="a") != backoff_delay(1, key="b")


def test_parse_retry_after():
    assert parse_retry_after("5") == 5
    assert parse_retry_after(" 0 ") == 0
    assert parse_retry_after("99999") == 120
    assert parse_retry_after(None) is None
    assert parse_retry_after("") is None
    assert parse_retry_after("bientôt") is None
    now = datetime(2026, 11, 18, 12, 0, 0, tzinfo=timezone.utc)
    soon = format_datetime(now + timedelta(seconds=30), usegmt=True)
    assert parse_retry_after(soon, now=now) == 30
    past = format_datetime(now - timedelta(seconds=30), usegmt=True)
    assert parse_retry_after(past, now=now) == 0
    far = format_datetime(now + timedelta(days=3), usegmt=True)
    assert parse_retry_after(far, now=now) == 120


def test_merge_keeps_successful_screenshot(tmp_path):
    url = "http://127.0.0.1:1/"
    with RunStore(Config(url, output_dir=tmp_path)) as store:
        shot = tmp_path / "screenshots" / "a.png"
        shot.write_bytes(b"png")
        store.begin()
        store.complete(PageRecord(
            url, "Ok", 0, "screenshots/a.png", None, 1, 1,
            requested_url=url, status="success",
        ), [])
        for status in ("error", "degraded", "capture_error"):
            failed = PageRecord(
                url, url, 0, requested_url=url, status=status,
                error="HTTP 500",
            )
            kept = preserve_success(store, failed)
            assert kept.status == "success"
            assert kept.screenshot == "screenshots/a.png"
        assert len(store.data["attempts"]) == 3
        assert store.data["attempts"][0]["record"]["status"] == "error"
        # Capture absente du disque : le nouvel échec s'applique.
        shot.unlink()
        assert preserve_success(store, failed).status == "capture_error"
        # Un succès n'est jamais retenu par la règle.
        fresh = PageRecord(url, "N", 0, requested_url=url, status="success")
        assert preserve_success(store, fresh) is fresh


def test_degraded_is_visible_problem():
    assert "degraded" in PROBLEM_STATUSES
    record = {"status": "degraded", "error": "HTTP 500 Internal"}
    assert matches_record(record, "", "Erreurs + bloquées")
    assert matches_record(record, "500", "Erreurs")
    assert classify_record(record)[0] == "Capture dégradée"
    # Anciens statuts inchangés.
    assert classify_record({"status": "blocked"})[0] == "Exclusion robots.txt"
    assert not matches_record({"status": "success"}, "", "Erreurs")


def test_config_defaults_and_cli_options():
    assert Config("http://127.0.0.1/").retries == 2
    assert Config("http://127.0.0.1/").capture_http_errors is False
    config = parse_args(["--url", "http://127.0.0.1:9/"])
    assert (config.retries, config.capture_http_errors) == (2, False)
    config = parse_args([
        "--url", "http://127.0.0.1:9/", "--retries", "5",
        "--capture-http-errors",
    ])
    assert (config.retries, config.capture_http_errors) == (5, True)
    try:
        parse_args(["--url", "http://127.0.0.1:9/", "--retries", "6"])
    except SystemExit:
        pass
    else:
        raise AssertionError("retries > 5 doit être refusé")


class _FakeRobotsResponse:
    def __init__(self, status, headers):
        self.status, self.headers = status, headers

    async def dispose(self):
        pass


def test_robots_5xx_is_explicit_and_recoverable():
    class Request:
        async def get(self, *args, **kwargs):
            return _FakeRobotsResponse(503, {"retry-after": "30"})

    try:
        asyncio.run(RobotsPolicy.load(
            Request(), "http://127.0.0.1:1/", 0, "respect",
            threading.Event(),
        ))
    except RobotsUnavailable as exc:
        assert isinstance(exc, RuntimeError)
        assert "503" in str(exc) and "ni ignoré ni contourné" in str(exc)
    else:
        raise AssertionError("RobotsUnavailable attendu")


def test_cli_approval_eof_means_refusal():
    def eof(prompt=""):
        raise EOFError

    original = builtins.input
    builtins.input = eof
    try:
        approved = asyncio.run(crawl_workflow.request_capture_approval(
            {"captures": 3}, None, threading.Event()
        ))
    finally:
        builtins.input = original
    assert approved is False


def test_cli_approval_does_not_block_loop_and_honours_stop():
    release = threading.Event()

    def blocked(prompt=""):
        release.wait(5)
        return "o"

    stop = threading.Event()
    ticks = []

    async def scenario():
        async def ticker():
            while not stop.is_set():
                ticks.append(1)
                await asyncio.sleep(0.02)

        task = asyncio.ensure_future(ticker())
        threading.Timer(0.3, stop.set).start()
        result = await crawl_workflow.request_capture_approval(
            {"captures": 1}, None, stop
        )
        await task
        return result

    original = builtins.input
    builtins.input = blocked
    started = time.monotonic()
    try:
        result = asyncio.run(scenario())
    finally:
        builtins.input = original
        release.set()
    assert result is False
    assert time.monotonic() - started < 3
    assert len(ticks) > 3          # la boucle asyncio n'était pas bloquée


def test_cli_approval_accepts_yes():
    original = builtins.input
    builtins.input = lambda prompt="": "oui"
    try:
        assert asyncio.run(crawl_workflow.request_capture_approval(
            {"captures": 1}, None, threading.Event()
        )) is True
    finally:
        builtins.input = original


# ------------------------------------------------------ serveur local

def html(title, *links):
    body = "".join(f'<a href="{href}">{href}</a>' for href in links)
    return (
        f"<html><head><title>{title}</title></head>"
        f"<body><h1>{title}</h1>{body}</body></html>"
    ).encode("utf-8")


class Site:
    """routes : chemin -> (statut, en-têtes, corps) ou fonction(handler, n)."""

    def __init__(self, routes):
        self.routes = routes
        self.hits = Counter()
        self.lock = threading.Lock()
        site = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                path = self.path
                with site.lock:
                    site.hits[path] += 1
                    number = site.hits[path]
                route = site.routes.get(path)
                if route is None:
                    route = (404, {}, b"absent")
                if callable(route):
                    route = route(self, number)
                    if route is None:
                        return
                status, headers, body = route
                self.send_response(status)
                headers = dict(headers)
                headers.setdefault("Content-Type", "text/html; charset=utf-8")
                for key, value in headers.items():
                    self.send_header(key, value)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_port
        self.url = f"http://127.0.0.1:{self.port}/"
        self.thread = threading.Thread(
            target=self.server.serve_forever, daemon=True
        )

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)


def chromium_available():
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as playwright:
            import os
            return os.path.exists(playwright.chromium.executable_path)
    except Exception:
        return False


_BROWSER = None


def need_browser():
    global _BROWSER
    if _BROWSER is None:
        _BROWSER = chromium_available()
    if not _BROWSER:
        raise unittest.SkipTest("Chromium indisponible : test Playwright ignoré")


@contextlib.contextmanager
def fast_backoff(base=0.01):
    old = crawler.BACKOFF_BASE
    crawler.BACKOFF_BASE = base
    try:
        yield
    finally:
        crawler.BACKOFF_BASE = old


def emit_ack(event):
    if event["kind"] == "screenshot":
        event["acknowledged"].set()


def run_crawl(site_url, output, stop=None, **options):
    options.setdefault("delay", 0)
    return asyncio.run(crawl(
        Config(site_url, output_dir=output, **options),
        emit=emit_ack, stop=stop,
    ))


def pages(output):
    return {
        entry["requested_url"] or entry["url"]: entry
        for entry in read_manifest(output)["pages"]
    }


def root_page(*links):
    return (200, {}, html("Accueil", *links))


# -------------------------------------------------- tests navigateur

def test_404_and_410_are_not_retried(tmp_path):
    need_browser()
    routes = {
        "/": root_page("/gone", "/missing"),
        "/gone": (410, {}, html("Gone")),
        "/missing": (404, {}, html("Missing")),
    }
    with Site(routes) as site, fast_backoff():
        run_crawl(site.url, tmp_path / "o", retries=3)
    result = pages(tmp_path / "o")
    missing = result[site.url + "missing"]
    gone = result[site.url + "gone"]
    assert missing["status"] == gone["status"] == "error"
    assert "Catégorie : http_404" in missing["error"]
    assert "Catégorie : http_410" in gone["error"]
    assert site.hits["/missing"] == 1 and site.hits["/gone"] == 1


def test_429_honours_retry_after_then_gives_up(tmp_path):
    need_browser()
    routes = {
        "/": root_page("/limited"),
        "/limited": (429, {"Retry-After": "1"}, html("Slow down")),
    }
    with Site(routes) as site, fast_backoff():
        started = time.monotonic()
        run_crawl(site.url, tmp_path / "o", retries=1)
        elapsed = time.monotonic() - started
    record = pages(tmp_path / "o")[site.url + "limited"]
    assert site.hits["/limited"] == 2          # 1 essai + 1 retry
    assert elapsed >= 1.0                      # Retry-After respecté
    assert record["status"] == "error"
    assert "Catégorie : http_429" in record["error"]


def test_500_html_degraded_capture_only_when_enabled(tmp_path):
    need_browser()
    routes = {
        "/": root_page("/boom"),
        "/boom": (500, {}, html("Panne", "/after")),
    }
    with Site(routes) as site:
        run_crawl(site.url, tmp_path / "off", retries=0)
        run_crawl(
            site.url, tmp_path / "on", retries=0, capture_http_errors=True
        )
    off = pages(tmp_path / "off")[site.url + "boom"]
    assert off["status"] == "error" and not off["screenshot"]
    on = pages(tmp_path / "on")[site.url + "boom"]
    assert on["status"] == "degraded"
    assert on["title"] == "Panne"
    assert on["screenshot"] and (tmp_path / "on" / on["screenshot"]).is_file()
    assert "HTTP 500" in on["error"]
    assert on["status"] != "success"
    # Les liens de la page dégradée sont découverts normalement.
    assert site.url + "after" in pages(tmp_path / "on")


def test_503_then_200_retry_succeeds_with_single_record(tmp_path):
    need_browser()

    def flaky(handler, number):
        if number == 1:
            return 503, {}, html("Indisponible")
        return 200, {}, html("Revenue")

    routes = {"/": root_page("/flaky"), "/flaky": flaky}
    with Site(routes) as site, fast_backoff():
        run_crawl(site.url, tmp_path / "o", retries=2)
    data = read_manifest(tmp_path / "o")
    record = pages(tmp_path / "o")[site.url + "flaky"]
    assert record["status"] == "success" and record["title"] == "Revenue"
    assert "503" not in record["error"]
    assert site.hits["/flaky"] == 2
    # La tentative intermédiaire n'est pas un record.
    assert len([p for p in data["pages"] if p["url"].endswith("/flaky")]) == 1


def test_cycle_and_cross_links_visit_each_page_once(tmp_path):
    need_browser()
    routes = {
        "/": root_page("/a", "/b"),
        "/a": (200, {}, html("A", "/", "/b")),
        "/b": (200, {}, html("B", "/a", "/")),
    }
    with Site(routes) as site:
        run_crawl(site.url, tmp_path / "o")
    data = read_manifest(tmp_path / "o")
    assert {site.hits["/"], site.hits["/a"], site.hits["/b"]} == {1}
    assert len(data["pages"]) == 3
    assert {(e["source"], e["target"]) for e in data["edges"]} >= {
        (site.url + "a", site.url + "b"),
        (site.url + "b", site.url + "a"),
    }


def test_external_redirect_keeps_exact_destination(tmp_path):
    need_browser()
    target = "http://localhost:{port}/Ext%E2%80%91Page-TBD?x=1"

    def go(handler, number):
        location = target.format(port=handler.server.server_port)
        return 302, {"Location": location}, b""

    routes = {"/": root_page("/go"), "/go": go}
    with Site(routes) as site:
        run_crawl(site.url, tmp_path / "o")
    record = pages(tmp_path / "o")[site.url + "go"]
    expected = target.format(port=site.port)
    assert record["status"] == "external"
    assert expected in record["error"]            # aucune réécriture
    assert "Catégorie : external_redirect" in record["error"]
    reports = list((tmp_path / "o" / "diagnostics").glob("*/report.json"))
    assert any(expected in r.read_text(encoding="utf-8") for r in reports)
    assert site.hits["/go"] == 1


def test_download_without_extension_is_resource(tmp_path):
    need_browser()
    routes = {
        "/": root_page("/export"),
        "/export": (200, {
            "Content-Type": "application/octet-stream",
            "Content-Disposition": 'attachment; filename="data"',
        }, b"binary"),
    }
    with Site(routes) as site, fast_backoff():
        run_crawl(site.url, tmp_path / "o", retries=3)
    record = pages(tmp_path / "o")[site.url + "export"]
    assert record["status"] == "resource"
    assert "Catégorie : download" in record["error"]
    assert site.hits["/export"] == 1


def test_html_attachment_is_resource(tmp_path):
    need_browser()
    routes = {
        "/": root_page("/report"),
        "/report": (200, {
            "Content-Disposition": "attachment; filename=report",
        }, html("Rapport")),
    }
    with Site(routes) as site:
        run_crawl(site.url, tmp_path / "o")
    assert pages(tmp_path / "o")[site.url + "report"]["status"] == "resource"


def test_robots_disallow_blocks_without_request(tmp_path):
    need_browser()
    routes = {
        "/robots.txt": (200, {"Content-Type": "text/plain"},
                        b"User-agent: *\nDisallow: /private\n"),
        "/": root_page("/private", "/public"),
        "/public": (200, {}, html("Public")),
        "/private": (200, {}, html("Secret")),
    }
    with Site(routes) as site:
        run_crawl(site.url, tmp_path / "o")
    result = pages(tmp_path / "o")
    assert result[site.url + "private"]["status"] == "blocked"
    assert "Catégorie : robots" in result[site.url + "private"]["error"]
    assert site.hits["/private"] == 0


def test_robots_503_fails_explicitly(tmp_path):
    need_browser()
    routes = {"/robots.txt": (503, {"Retry-After": "10"}, b"")}
    with Site(routes) as site:
        try:
            run_crawl(site.url, tmp_path / "o")
        except RobotsUnavailable as exc:
            assert "503" in str(exc)
        else:
            raise AssertionError("RobotsUnavailable attendu")
    assert read_manifest(tmp_path / "o")["state"] == "interrupted"
    assert site.hits["/"] == 0


def test_stop_during_analysis_leaves_pending_work(tmp_path):
    need_browser()
    stop = threading.Event()

    def slow(handler, number):
        stop.set()
        return 200, {}, html("Lente")

    routes = {
        "/": root_page("/slow", "/after"),
        "/slow": slow,
        "/after": (200, {}, html("Après")),
    }
    with Site(routes) as site:
        run_crawl(site.url, tmp_path / "o", stop=stop)
    data = read_manifest(tmp_path / "o")
    assert data["state"] == "paused"
    assert site.hits["/after"] == 0
    assert any(
        node["url"].endswith("/after") for node in data["pending"]
    ) or (data.get("active") or {}).get("url", "").endswith("/slow")


def test_stop_during_backoff_is_prompt(tmp_path):
    need_browser()
    stop = threading.Event()

    def down(handler, number):
        threading.Timer(0.3, stop.set).start()
        return 503, {}, html("Panne")

    routes = {"/": root_page("/down"), "/down": down}
    with Site(routes) as site, fast_backoff(base=20.0):
        started = time.monotonic()
        run_crawl(site.url, tmp_path / "o", stop=stop, retries=3)
        elapsed = time.monotonic() - started
    assert elapsed < 15                       # pas d'attente de 10-20 s
    assert site.hits["/down"] == 1
    assert read_manifest(tmp_path / "o")["state"] == "paused"


class _Logs(logging.Handler):
    def __init__(self):
        super().__init__()
        self.lines = []

    def emit(self, record):
        self.lines.append(record.getMessage())


def _all_text(root):
    chunks = []
    for path in root.rglob("*"):
        if path.is_file() and path.suffix in {".json", ".html", ".xml", ".svg"}:
            chunks.append(path.read_text(encoding="utf-8", errors="replace"))
    return "\n".join(chunks)


def test_unexpected_exception_does_not_leak_cookie(tmp_path):
    need_browser()
    secret = "sessionid=FAKE_123"
    original = crawler.Crawler.visit

    async def broken(self, page, node, final_attempt=True):
        if node["url"].endswith("/x"):
            raise RuntimeError(f"boom\nCookie: {secret}")
        return await original(self, page, node, final_attempt)

    handler = _Logs()
    logging.getLogger().addHandler(handler)
    events = []
    crawler.Crawler.visit = broken
    try:
        with Site({"/": root_page("/x"), "/x": (200, {}, html("X"))}) as site:
            asyncio.run(crawl(
                Config(site.url, output_dir=tmp_path / "o", delay=0),
                emit=lambda e: (events.append(e), emit_ack(e)),
            ))
    finally:
        crawler.Crawler.visit = original
        logging.getLogger().removeHandler(handler)
    record = pages(tmp_path / "o")[site.url + "x"]
    assert record["status"] == "error"
    assert "Catégorie : internal" in record["error"]
    assert "FAKE_123" not in _all_text(tmp_path / "o")
    assert all("FAKE_123" not in line for line in handler.lines)
    assert all("FAKE_123" not in str(e.get("message", "")) for e in events)


def test_guard_exception_resolves_route_and_is_sanitised(tmp_path):
    need_browser()
    original = RobotsPolicy.wait

    async def broken(self):
        raise ValueError("guard\nCookie: sessionid=FAKE_123")

    RobotsPolicy.wait = broken
    try:
        with Site({"/": root_page()}) as site:
            started = time.monotonic()
            run_crawl(site.url, tmp_path / "o", retries=0)
            elapsed = time.monotonic() - started
    finally:
        RobotsPolicy.wait = original
    record = pages(tmp_path / "o")[site.url]
    assert elapsed < 30                       # route jamais pendante (45 s)
    assert record["status"] == "error"
    assert "Catégorie : internal" in record["error"]
    assert "Erreur interne du garde" in record["error"]
    assert "FAKE_123" not in _all_text(tmp_path / "o")
    assert site.hits["/"] == 0


def test_export_failure_does_not_mask_crawl_error(tmp_path):
    need_browser()
    original_export = crawler.export_results
    original_load = RobotsPolicy.load

    def failing_export(*args, **kwargs):
        raise OSError("export impossible")

    async def failing_load(*args, **kwargs):
        raise RuntimeError("erreur initiale")

    crawler.export_results = failing_export
    RobotsPolicy.load = failing_load
    try:
        with Site({"/": root_page()}) as site:
            try:
                run_crawl(site.url, tmp_path / "o")
            except RuntimeError as exc:
                assert str(exc) == "erreur initiale"
                assert any(
                    "export impossible" in note
                    for note in getattr(exc, "__notes__", [])
                )
            else:
                raise AssertionError("RuntimeError initial attendu")
    finally:
        crawler.export_results = original_export
        RobotsPolicy.load = original_load


def test_manual_retry_rereads_robots(tmp_path):
    need_browser()
    policy = {"body": b"User-agent: *\nDisallow: /later\n"}
    routes = {
        "/robots.txt": lambda h, n: (
            200, {"Content-Type": "text/plain"}, policy["body"]
        ),
        "/": root_page("/later"),
        "/later": (200, {}, html("Later")),
    }

    def approve(event):
        if event["kind"] == "analysis_ready":
            event["decision"]["approved"] = True
            event["decision"]["event"].set()
        emit_ack(event)

    with Site(routes) as site:
        output = tmp_path / "o"
        asyncio.run(crawl_workflow.run_workflow(
            Config(site.url, output_dir=output, delay=0), emit=approve,
        ))
        assert pages(output)[site.url + "later"]["status"] == "blocked"
        policy["body"] = b"User-agent: *\nAllow: /\n"
        asyncio.run(crawl_workflow.run_workflow(
            Config(site.url, output_dir=output, delay=0, resume=True),
            emit=approve, retry_urls=[site.url + "later"],
        ))
        assert pages(output)[site.url + "later"]["status"] != "blocked"
        assert site.hits["/later"] >= 1
