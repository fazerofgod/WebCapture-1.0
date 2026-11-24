"""Tests unitaires et intégration HTTP locale."""

import asyncio
import threading
import xml.etree.ElementTree as ET
from dataclasses import asdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from PIL import Image
from protego import Protego

from crawl_assets import (
    CAPTURE_NS,
    SITEMAP_NS,
    PageRecord,
    safe_path,
    screenshot_name,
    screenshot_relative_path,
    write_gallery,
    write_sitemap,
)
from crawl_state import Config, RunStore, read_manifest
from crawler import crawl, normalize_url, parse_args
from preview_cache import PreviewCache
from robots_policy import RobotsPolicy


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("/blog/article#section", "https://example.com/blog/article"),
        ("#section", None),
        ("https://external.example/article", None),
        ("https://www.example.com/article", None),
        ("http://example.com/article", None),
        ("/document.PDF?download=1", None),
        ("/image%2Epng", None),
        ("mailto:hello@example.com", None),
        ("/article?x=1&y=2", "https://example.com/article?x=1&y=2"),
        ("/café", "https://example.com/caf%C3%A9"),
        ("/bad%escape", None),
        ("https://user:password@example.com/", None),
    ],
)
def test_normalize_url(value, expected):
    assert normalize_url(value, "https://example.com/") == expected


def test_capture_names_and_paths():
    first = screenshot_name("https://example.com/a/b")
    second = screenshot_name("https://example.com/a_b")
    third = screenshot_name("https://example.com/a/b?q=2")
    assert len({first, second, third}) == 3
    path = screenshot_relative_path(
        "https://example.com/blog/article", "Titre été", 2
    )
    assert path.parts[:3] == ("screenshots", "niveau_02", "blog")
    assert "titre_ete" in path.name


def test_safe_path_rejects_escape(tmp_path):
    with pytest.raises(ValueError):
        safe_path(tmp_path, "../outside.png")


def test_sitemap_metadata_and_escaping(tmp_path):
    url = "https://example.com/?x=1&y=2"
    record = PageRecord(
        url, "Titre & exemple", 1, "screenshots/niveau_01/page.png"
    )
    destination = tmp_path / "sitemap.xml"
    write_sitemap([url], destination, [record])
    tree = ET.parse(destination)

    assert tree.getroot().tag == f"{{{SITEMAP_NS}}}urlset"
    capture = tree.find(f".//{{{CAPTURE_NS}}}screenshot")
    assert capture.attrib["href"] == record.screenshot
    assert b"&amp;" in destination.read_bytes()

    with pytest.raises(FileExistsError):
        write_sitemap([url], destination)


def test_gallery_escapes_page_title(tmp_path):
    record = PageRecord(
        "https://example.com/", "<script>alert(1)</script>", 0
    )
    write_gallery(tmp_path, [record])
    content = (tmp_path / "gallery.html").read_text(encoding="utf-8")
    # Le titre voyage dans un bloc JSON dont <, > et & sont échappés.
    assert "<script>alert(1)</script>" not in content
    assert "\\u003cscript\\u003ealert(1)\\u003c/script\\u003e" in content
    assert content.count('id="report-data"') == 1


def test_preview_cache(tmp_path):
    path = tmp_path / "image.png"
    Image.new("RGB", (800, 600), "white").save(path)
    cache = PreviewCache()

    first, cached, _ = cache.get(path, 200, 200)
    assert not cached
    second, cached, _ = cache.get(path, 200, 200)
    assert cached
    assert first is second
    assert first.size == (200, 150)


def test_robots_wildcards():
    policy = RobotsPolicy(
        Protego.parse(
            "User-agent: *\nDisallow: /private/*\nAllow: /private/public$\n"
        ),
        0,
        threading.Event(),
    )
    assert not policy.allowed("https://example.com/private/secret")
    assert policy.allowed("https://example.com/private/public")


def test_active_page_is_restored_on_resume(tmp_path):
    config = Config("https://example.com/", output_dir=tmp_path)
    with RunStore(config) as store:
        store.begin()
        assert store.data["active"]["url"] == config.url

    resumed = Config(
        "https://example.com/", output_dir=tmp_path, resume=True
    )
    with RunStore(resumed) as store:
        assert store.data["active"] is None
        assert store.data["pending"][0]["url"] == config.url


def test_lock_prevents_parallel_writer(tmp_path):
    config = Config("https://example.com/", output_dir=tmp_path)
    with RunStore(config):
        with pytest.raises(RuntimeError):
            with RunStore(config):
                pass


@pytest.mark.parametrize("value", ["0", "-1", "50001", "invalid"])
def test_invalid_max_pages(value):
    with pytest.raises(SystemExit):
        parse_args(["--url", "https://example.com/", "--max-pages", value])


@pytest.fixture
def local_site():
    requested = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            requested.append(self.path)

            if self.path == "/robots.txt":
                content = (
                    "User-agent: *\nDisallow: /private\n"
                ).encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/plain")
            else:
                status = 404 if self.path == "/missing" else 200
                if self.path == "/":
                    body = (
                        '<html><head><title>Accueil</title></head><body>'
                        '<a href="/article">Article</a>'
                        '<a href="/private">Privé</a>'
                        '<a href="/missing">Absent</a>'
                        '<a href="/file.pdf">PDF</a>'
                        '</body></html>'
                    )
                else:
                    body = (
                        "<html><head><title>Article</title></head>"
                        "<body>Contenu</body></html>"
                    )
                content = body.encode()
                self.send_response(status)
                self.send_header("Content-Type", "text/html; charset=utf-8")

            self.send_header("Content-Length", str(len(content)))
            self.end_headers()
            self.wfile.write(content)

        def log_message(self, format, *args):
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/", requested
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_browser_robots_gallery_and_resume(local_site, tmp_path):
    url, requested = local_site
    output = tmp_path / "run"
    stop = threading.Event()

    def emit(event):
        if event["kind"] == "screenshot":
            event["acknowledged"].set()
        if event["kind"] == "record":
            stop.set()

    first = asyncio.run(crawl(
        Config(url, output_dir=output, delay=0),
        emit=emit,
        stop=stop,
    ))
    assert first.crawled == 1
    assert (output / "gallery.html").exists()

    second = asyncio.run(crawl(
        Config(url, output_dir=output, delay=0, resume=True)
    ))
    assert second.crawled == 2
    assert second.blocked == 1
    assert second.errors == 1
    assert "/private" not in requested
    assert "/file.pdf" not in requested
    assert requested.count("/") == 1

    data = read_manifest(output)
    assert data["state"] == "completed"
    assert not data["pending"]
    assert data["active"] is None
    assert len(list((output / "screenshots").rglob("*.png"))) == 2

    tree = ET.parse(output / "sitemap.xml")
    captures = tree.findall(f".//{{{CAPTURE_NS}}}screenshot")
    assert len(captures) == 2
    for capture in captures:
        assert (output / capture.attrib["href"]).is_file()
