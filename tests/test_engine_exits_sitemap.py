"""Moteur : formulaires, redirections, nouvelles fenêtres, sitemaps, schéma 2.

Serveur HTTP local (loopback) uniquement ; « localhost » sert d'origine
externe et n'est jamais contacté par le crawler. Les tests Playwright sont
ignorés proprement sans Chromium.
"""

import asyncio
import gzip
import json
import threading
from dataclasses import asdict

import crawl_state
import crawl_workflow
import crawler
from crawl_assets import PageRecord
from crawl_state import Config, read_manifest
from crawler import SitemapRejected, parse_args, parse_sitemap
from protego import Protego
from robots_policy import RobotsPolicy
from site_map import build_site_map
from test_engine_errors import Site, emit_ack, need_browser, run_crawl

NS = 'xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"'


def page(title, body=""):
    return (
        200, {},
        f"<html><head><title>{title}</title></head>"
        f"<body><h1>{title}</h1>{body}</body></html>".encode("utf-8"),
    )


def urlset(*urls):
    items = "".join(f"<url><loc>{u}</loc></url>" for u in urls)
    return (
        200, {"Content-Type": "application/xml"},
        f'<?xml version="1.0"?><urlset {NS}>{items}</urlset>'.encode(),
    )


def index(*urls):
    items = "".join(f"<sitemap><loc>{u}</loc></sitemap>" for u in urls)
    return (
        200, {"Content-Type": "application/xml"},
        f'<?xml version="1.0"?><sitemapindex {NS}>{items}</sitemapindex>'
        .encode(),
    )


def by_request(output):
    return {
        entry["requested_url"] or entry["url"]: entry
        for entry in read_manifest(output)["pages"]
    }


def run_flow(url, output, approve=False, **options):
    events = []

    def emit(event):
        events.append(event)
        if event["kind"] == "screenshot":
            event["acknowledged"].set()
        if event["kind"] == "analysis_ready":
            event["decision"]["approved"] = approve
            event["decision"]["event"].set()

    options.setdefault("delay", 0)
    asyncio.run(crawl_workflow.run_workflow(
        Config(url, output_dir=output, **options),
        emit=emit, stop=threading.Event(),
    ))
    return events


def ready(events):
    return [e for e in events if e["kind"] == "analysis_ready"][-1]["summary"]


# ------------------------------------------------------------ unitaires

def test_old_manifest_entries_load_into_page_record():
    entry = {
        "url": "http://x/", "title": "T", "depth": 0, "screenshot": None,
        "thumbnail": None, "width": 0, "height": 0, "parent": None,
        "requested_url": "", "status": "success", "error": "",
    }
    record = PageRecord(**entry)
    assert record.forms == [] and record.redirect_chain == []
    assert record.discovered_via == []
    # Pas de liste partagée entre instances.
    assert record.forms is not PageRecord(**entry).forms
    assert set(asdict(record)) >= {"forms", "redirect_chain", "discovered_via"}


def test_robots_policy_exposes_sitemaps():
    parser = Protego.parse(
        "User-agent: *\nDisallow: /p\nSitemap: http://h/a.xml\n"
        "Sitemap: http://h/b.xml\nSitemap: http://h/a.xml\n"
    )
    policy = RobotsPolicy(parser, 0, threading.Event())
    assert policy.sitemaps() == ["http://h/a.xml", "http://h/b.xml"]
    assert RobotsPolicy(Protego.parse(""), 0, threading.Event()).sitemaps() == []


def test_parse_sitemap_safety():
    kind, locs = parse_sitemap(urlset("http://h/a", "http://h/b")[2])
    assert kind == "urlset" and locs == ["http://h/a", "http://h/b"]
    kind, locs = parse_sitemap(gzip.compress(index("http://h/s.xml")[2]))
    assert kind == "sitemapindex" and locs == ["http://h/s.xml"]

    def refused(data, fragment):
        try:
            parse_sitemap(data)
        except SitemapRejected as exc:
            assert fragment in str(exc), str(exc)
        else:
            raise AssertionError("document accepté")

    refused(b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "b">]>'
            b"<urlset><url><loc>&a;</loc></url></urlset>", "DOCTYPE")
    refused(b"<!doctype html><urlset/>", "DOCTYPE")
    refused(b'<!ENTITY a "b"><urlset/>', "DOCTYPE")
    refused("<urlset/>".encode("utf-16"), "encodage")
    refused(b"<urlset><url>", "invalide")
    refused(b"<html/>", "racine")
    refused(b"x" * (crawler.SITEMAP_MAX_BYTES + 1), "10 Mio")
    # Bombe gzip : petit fichier, contenu décompressé > 10 Mio.
    bomb = gzip.compress(b"<urlset>" + b" " * (crawler.SITEMAP_MAX_BYTES + 10))
    assert len(bomb) < 100_000
    refused(bomb, "décompressé")
    refused(b"\x1f\x8bpas du gzip", "gzip")


def test_no_sitemap_cli_option_and_default():
    assert parse_args(["--url", "http://127.0.0.1:9/"]).use_sitemap is True
    config = parse_args(["--url", "http://127.0.0.1:9/", "--no-sitemap"])
    assert config.use_sitemap is False
    assert Config("http://127.0.0.1:9/").use_sitemap is True


def v1_manifest(url):
    page_entry = {
        "url": url, "title": "Accueil", "depth": 0,
        "screenshot": "screenshots/a.png", "thumbnail": None,
        "width": 10, "height": 20, "parent": None, "requested_url": url,
        "status": "success", "error": "",
    }
    return {
        "schema": 1, "graph_version": 1,
        "config": {"url": url, "max_pages": 5, "viewport_width": None,
                   "viewport_height": None, "device": "desktop",
                   "delay": 0, "robots": "respect", "retries": 2,
                   "capture_http_errors": False},
        "scheduled": [url, url + "b"],
        "pending": [{"url": url + "b", "depth": 1, "parent": url}],
        "active": None,
        "pages": [page_entry],
        "edges": [{"source": url, "target": url + "b"}],
        "attempts": [{"archived_at": "2026-01-01T00:00:00+00:00",
                      "record": dict(page_entry, status="error")}],
        "links_captured_for": [url], "warnings": 1, "state": "paused",
        "updated_at": "2026-01-01T00:00:00+00:00",
        "workflow": {"schema": 1, "phase": "analysis", "approved": False,
                     "active_capture": None, "capture_done": 0,
                     "capture_total": 0},
    }


def test_real_migration_v1_to_v2(tmp_path):
    url = "http://127.0.0.1:9/"
    original = v1_manifest(url)
    path = tmp_path / "manifest.json"
    path.write_text(json.dumps(original), encoding="utf-8")
    raw = path.read_bytes()

    data = read_manifest(tmp_path)
    assert crawl_state.SCHEMA_VERSION == 2 and data["schema"] == 2
    assert (tmp_path / "manifest.v1.bak").read_bytes() == raw
    # Aucune perte : toutes les clés d'origine gardent leur valeur.
    for key, value in original.items():
        if key == "schema":
            continue
        if key in {"pages"}:
            for old, new in zip(value, data[key]):
                assert {k: new[k] for k in old} == old
        elif key == "attempts":
            assert data[key][0]["archived_at"] == value[0]["archived_at"]
            assert data[key][0]["record"]["status"] == "error"
        else:
            assert data[key] == value, key
    entry = data["pages"][0]
    assert entry["forms"] == [] and entry["redirect_chain"] == []
    assert entry["discovered_via"] == []
    assert data["attempts"][0]["record"]["forms"] == []
    assert data["sitemap"] == crawl_state.empty_sitemap()
    assert data["sitemap"]["sources"] == [] and data["sitemap"]["in_scope"] == []
    assert data["external_links"] == []
    PageRecord(**entry)
    # Le fichier disque n'est pas réécrit par la lecture.
    assert path.read_bytes() == raw
    # L'original v1 n'est pas muté par la migration.
    assert "sitemap" not in original and "forms" not in original["pages"][0]


def test_v2_manifest_refused_by_version_1(tmp_path):
    path = tmp_path / "manifest.json"
    path.write_text(json.dumps(dict(v1_manifest("http://x/"), schema=2)),
                    encoding="utf-8")
    saved = crawl_state.SCHEMA_VERSION
    crawl_state.SCHEMA_VERSION = 1
    try:
        try:
            read_manifest(tmp_path)
        except ValueError as exc:
            assert "plus récente" in str(exc)
        else:
            raise AssertionError("manifeste v2 accepté par une v1")
        assert not list(tmp_path.glob("*.bak"))
        assert read_manifest(tmp_path, read_only=True)["schema"] == 2
    finally:
        crawl_state.SCHEMA_VERSION = saved


# ------------------------------------------- formulaires, redirections

def build_exit_site():
    site = Site({})
    out = f"http://localhost:{site.port}/outside"
    site.routes.update({
        "/": lambda h, n: page("Accueil", (
            '<a href="/formpage">formulaires</a> <a href="/redir">r</a> '
            '<a href="/gone-redir">g</a> <a href="/ext-redir">e</a> '
            '<a href="/blank">b</a> <a href="/plain">p</a>'
        )),
        "/formpage": lambda h, n: page("Formulaires", (
            '<form action="/search" method="get">'
            '<input type="text" name="q" value="FAKE_VALUE">'
            '<input type="submit" value="Go"></form>'
            '<form method="POST"><input name="user" value="FAKE_VALUE">'
            '<input type="password" name="pw" value="FAKE_VALUE">'
            '<input type="hidden" name="csrf" value="FAKE_VALUE">'
            '<select name="s"><option selected>FAKE_VALUE</option></select>'
            '<textarea name="t">FAKE_VALUE</textarea></form>'
            f'<form action="{out}/collect?token=SECRETTOKEN123" '
            'method="post"><input type="email" name="e"></form>'
        )),
        "/redir": (301, {"Location": "/redir2"}, b""),
        "/redir2": (302, {"Location": "/final"}, b""),
        "/final": lambda h, n: page("Final"),
        "/gone-redir": (301, {"Location": "/gone"}, b""),
        "/gone": (410, {}, b"parti"),
        "/ext-redir": (302, {"Location": out + "?x=1"}, b""),
        "/blank": lambda h, n: page("Blank", (
            '<a href="/target" target="_blank">Ouvrir   ici</a> '
            '<a href="/target">Normal</a> '
            f'<a href="{out}/page?sig=SECRETSIG99" target="_blank">Dehors</a>'
        )),
        "/plain": lambda h, n: page("Plain", '<a href="/target">Cible</a>'),
        "/target": lambda h, n: page("Cible"),
    })
    return site, out


def all_text(root):
    chunks = []
    for path in root.rglob("*"):
        if path.is_file() and path.suffix in {
            ".json", ".html", ".svg", ".xml", ".bak"
        }:
            chunks.append(path.read_text(encoding="utf-8", errors="replace"))
    return "\n".join(chunks)


def test_forms_redirects_new_window_and_exits(tmp_path):
    need_browser()
    events = []

    def emit(event):
        events.append(event)
        emit_ack(event)

    site, out = build_exit_site()
    with site:
        asyncio.run(crawler.crawl(
            Config(site.url, output_dir=tmp_path / "o", delay=0),
            emit=emit, stop=threading.Event(),
        ))
    root = tmp_path / "o"
    result = by_request(root)

    # Formulaires.
    forms = result[site.url + "formpage"]["forms"]
    assert len(forms) == 3
    get_form, post_form, ext_form = forms
    assert get_form == {
        "action": site.url + "search", "method": "GET", "field_count": 2,
        "field_types": ["text", "submit"], "has_password": False,
        "internal": True,
    }
    assert post_form["action"] == site.url + "formpage"      # action vide
    assert post_form["method"] == "POST" and post_form["field_count"] == 5
    assert post_form["field_types"] == [
        "text", "password", "hidden", "select", "textarea"
    ]
    assert post_form["has_password"] is True and post_form["internal"] is True
    assert ext_form["internal"] is False and ext_form["method"] == "POST"
    assert "SECRETTOKEN123" not in ext_form["action"]
    assert "token=[MASQUÉ]" in ext_form["action"]
    assert not any(key.startswith("/search") or key.startswith("/collect")
                   for key in site.hits), "aucun formulaire soumis"

    # Chaînes de redirection.
    chain = result[site.url + "redir"]["redirect_chain"]
    assert chain == [
        {"url": site.url + "redir", "status": 301},
        {"url": site.url + "redir2", "status": 302},
        {"url": site.url + "final", "status": 200},
    ]
    gone = result[site.url + "gone-redir"]
    assert gone["status"] == "error"
    assert gone["redirect_chain"] == [
        {"url": site.url + "gone-redir", "status": 301},
        {"url": site.url + "gone", "status": 410},
    ]
    external = result[site.url + "ext-redir"]
    assert external["status"] == "external"
    assert external["redirect_chain"] == [
        {"url": site.url + "ext-redir", "status": 302},
        {"url": out + "?x=1", "status": None},
    ]
    assert result[site.url + "plain"]["redirect_chain"] == []
    assert all(len(r["redirect_chain"]) <= 12 for r in result.values())

    # Edges : new_window et texte, sémantique source/target inchangée.
    manifest = read_manifest(root)
    edges = {(e["source"], e["target"]): e for e in manifest["edges"]}
    blank = edges[(site.url + "blank", site.url + "target")]
    assert blank["new_window"] is True and blank["text"] == "Ouvrir ici"
    plain = edges[(site.url + "plain", site.url + "target")]
    assert "new_window" not in plain and plain["text"] == "Cible"
    assert set(blank) <= {
        "source", "target", "new_window", "text", "zones", "visible",
    }
    assert all(len(e.get("text", "")) <= 200 for e in manifest["edges"])
    externals = manifest["external_links"]
    assert any(
        item["source"] == site.url + "blank" and item["new_window"]
        and item["text"] == "Dehors" and "SECRETSIG99" not in item["target"]
        for item in externals
    )

    # Aucune valeur de champ ni secret dans les sorties.
    assert "FAKE_VALUE" not in all_text(root)
    assert "FAKE_VALUE" not in repr(events)
    assert "SECRETTOKEN123" not in all_text(root)
    assert "SECRETSIG99" not in all_text(root)

    # Graphe : champs additifs, exits, aucun nouveau kind d'edge.
    graph = build_site_map(
        root, [asdict(PageRecord(**e)) for e in manifest["pages"]]
    )
    nodes = {n["id"]: n for n in graph["nodes"]}
    assert all(
        {"forms", "redirect_chain", "discovered_via"} <= set(n)
        for n in graph["nodes"]
    )
    assert len(nodes[site.url + "formpage"]["forms"]) == 3
    assert {e["kind"] for e in graph["edges"]} <= {"tree", "cross"}
    kinds = {x["kind"] for x in graph["exits"]}
    assert kinds == {"form", "redirect", "external_link", "new_window"}
    assert all(set(x) == {"source", "kind", "target", "label"}
               for x in graph["exits"])
    dumped = json.dumps(graph, ensure_ascii=False)
    assert "SECRETTOKEN123" not in dumped and "SECRETSIG99" not in dumped
    assert "FAKE_VALUE" not in dumped
    assert any(
        x["kind"] == "redirect" and x["source"] == site.url + "redir"
        and x["target"] == site.url + "final" for x in graph["exits"]
    )
    assert any(
        x["kind"] == "new_window" and x["target"] == site.url + "target"
        and x["label"] == "Ouvrir ici" for x in graph["exits"]
    )


# --------------------------------------------------------------- sitemaps

def build_sitemap_site():
    site = Site({})
    base = site.url
    out = f"http://localhost:{site.port}/"
    big = (
        b'<?xml version="1.0"?><urlset ' + NS.encode() + b">"
        + b" " * (11 * 1024 * 1024) + b"</urlset>"
    )
    evil = (
        b'<?xml version="1.0"?><!DOCTYPE lolz [<!ENTITY a "aaaa">]>'
        b"<urlset " + NS.encode() + b"><url><loc>&a;</loc></url></urlset>"
    )
    site.routes.update({
        "/robots.txt": (
            200, {"Content-Type": "text/plain"},
            f"User-agent: *\nDisallow: /private\n"
            f"Sitemap: {base}sitemap_index.xml\n".encode(),
        ),
        "/sitemap_index.xml": index(
            base + "sm1.xml", base + "sm2.xml.gz", base + "sm_evil.xml",
            base + "sm_big.xml", base + "sm1.xml", base + "idx_b.xml",
        ),
        "/sm1.xml": urlset(
            base + "only-sitemap-a", base + "both",
            base + "private/secret", out + "offsite",
        ),
        "/sm2.xml.gz": (
            200, {"Content-Type": "application/gzip"},
            gzip.compress(urlset(
                base + "only-sitemap-b", base + "only-sitemap-c"
            )[2]),
        ),
        "/sm_evil.xml": (200, {"Content-Type": "application/xml"}, evil),
        "/sm_big.xml": (200, {"Content-Type": "application/xml"}, big),
        "/idx_b.xml": index(
            base + "sm_deep.xml", base + "idx_c.xml",
            base + "sitemap_index.xml",
        ),
        "/sm_deep.xml": urlset(base + "only-sitemap-d"),
        "/idx_c.xml": index(base + "sm_never.xml"),
        "/": lambda h, n: page("Accueil", (
            '<a href="/both">both</a> <a href="/links-only-page">l</a>'
        )),
        "/both": lambda h, n: page("Both"),
        "/links-only-page": lambda h, n: page("Links only"),
        "/only-sitemap-a": lambda h, n: page("A"),
        "/only-sitemap-b": lambda h, n: page("B"),
        "/only-sitemap-c": lambda h, n: page("C"),
        "/only-sitemap-d": lambda h, n: page("D"),
        "/private/secret": lambda h, n: page("Interdit"),
    })
    return site


def test_sitemap_collection_comparison_and_safety(tmp_path):
    need_browser()
    site = build_sitemap_site()
    with site:
        events = run_flow(site.url, tmp_path / "o", max_pages=50)
    root = tmp_path / "o"
    manifest = read_manifest(root)
    block = manifest["sitemap"]
    base = site.url

    sources = {s["url"]: s for s in block["sources"]}
    assert sources[base + "sitemap_index.xml"]["status"] == "ok"
    assert sources[base + "sm1.xml"]["status"] == "ok"
    assert sources[base + "sm1.xml"]["urls"] == 4
    assert sources[base + "sm2.xml.gz"]["status"] == "ok"
    assert sources[base + "sm2.xml.gz"]["urls"] == 2
    assert sources[base + "sm_evil.xml"]["status"] == "refused"
    assert "DOCTYPE" in sources[base + "sm_evil.xml"]["error"]
    assert sources[base + "sm_big.xml"]["status"] == "refused"
    assert "10 Mio" in sources[base + "sm_big.xml"]["error"]
    assert sources[base + "idx_c.xml"]["status"] == "refused"
    assert "profondeur" in sources[base + "idx_c.xml"]["error"]
    assert base + "sm_never.xml" not in sources
    assert len(block["sources"]) == len({s["url"] for s in block["sources"]})
    assert set(block) == {
        "sources", "urls_total", "urls_in_scope", "in_scope",
        "out_of_scope_count", "robots_denied_count", "fetched_at",
    }
    assert block["urls_total"] == 7 and block["urls_in_scope"] == 5
    assert block["in_scope"] == [
        base + "only-sitemap-a", base + "both", base + "only-sitemap-b",
        base + "only-sitemap-c", base + "only-sitemap-d",
    ]
    assert block["out_of_scope_count"] == 1
    assert block["robots_denied_count"] == 1
    assert block["fetched_at"]
    assert site.hits["/sitemap_index.xml"] == 1 and site.hits["/sm1.xml"] == 1
    assert site.hits["/sitemap.xml"] == 0          # robots.txt a prévalu
    assert site.hits["/private/secret"] == 0 and site.hits["/offsite"] == 0

    result = by_request(root)
    via = {url.removeprefix(base): r["discovered_via"]
           for url, r in result.items()}
    assert via[""] == ["start"]
    assert via["both"] == ["links", "sitemap"]
    assert via["links-only-page"] == ["links"]
    for name in ("a", "b", "c", "d"):
        assert via[f"only-sitemap-{name}"] == ["sitemap"]
        assert result[base + f"only-sitemap-{name}"]["parent"] is None
        assert result[base + f"only-sitemap-{name}"]["status"] == "success"
    # Aucune relation fictive vers/depuis les pages du sitemap seul.
    for edge in manifest["edges"]:
        assert "only-sitemap" not in edge["target"]
        assert "only-sitemap" not in edge["source"]
    # Ordre : les liens passent avant le sitemap.
    order = [e["url"] for e in manifest["pages"]]
    assert order.index(base + "links-only-page") < order.index(
        base + "only-sitemap-a")

    summary = ready(events)
    assert summary["sitemap_urls_in_scope"] == 5
    assert summary["in_both"] == 1
    assert summary["sitemap_only"] == 4
    assert summary["links_only"] == 2          # départ + links-only-page
    assert summary["sitemap_not_analyzed"] == 0
    assert summary["suggested_max_pages"] == 7
    for key in ("pages", "relations", "captures", "errors", "blocked",
                "not_analyzed"):
        assert key in summary
    # max_pages n'a pas été modifié par la suggestion.
    assert manifest["config"]["max_pages"] == 50

    graph = build_site_map(root, [asdict(PageRecord(**e))
                                  for e in manifest["pages"]])
    assert {e["kind"] for e in graph["edges"]} <= {"tree", "cross"}
    sitemap_nodes = [n for n in graph["nodes"]
                     if n["discovered_via"] == ["sitemap"]]
    assert len(sitemap_nodes) == 4


def test_sitemap_beyond_limit_is_requeued_on_resume(tmp_path):
    need_browser()
    site = build_sitemap_site()
    base = site.url
    with site:
        first = ready(run_flow(site.url, tmp_path / "o", max_pages=3))
        mid = read_manifest(tmp_path / "o")
        assert len(mid["scheduled"]) == 3
        # Les liens ont la priorité sur le sitemap pour les places.
        done = {e["url"] for e in mid["pages"]}
        assert done == {base, base + "both", base + "links-only-page"}
        assert first["sitemap_not_analyzed"] == 4
        assert first["sitemap_urls_in_scope"] == 5
        assert first["suggested_max_pages"] == 7
        fetched = site.hits["/sitemap_index.xml"]

        second = ready(run_flow(
            site.url, tmp_path / "o", max_pages=10, resume=True
        ))
        assert site.hits["/sitemap_index.xml"] == fetched   # pas relu
    final = read_manifest(tmp_path / "o")
    urls = {e["url"] for e in final["pages"]}
    for name in "abcd":
        assert base + f"only-sitemap-{name}" in urls
    assert second["sitemap_not_analyzed"] == 0
    assert all(
        e["discovered_via"] == ["sitemap"] for e in final["pages"]
        if e["url"].startswith(base + "only-sitemap")
    )
    assert not any("only-sitemap" in e["target"] for e in final["edges"])


def test_missing_or_broken_sitemap_never_fails_the_crawl(tmp_path):
    need_browser()
    routes = {
        "/": lambda h, n: page("Accueil", '<a href="/x">x</a>'),
        "/x": lambda h, n: page("X"),
    }
    with Site(routes) as site:
        run_crawl(site.url, tmp_path / "a")
        assert site.hits["/sitemap.xml"] == 1
    block = read_manifest(tmp_path / "a")["sitemap"]
    assert block["sources"][0]["status"] == "absent"
    assert block["in_scope"] == [] and block["fetched_at"]
    assert len(read_manifest(tmp_path / "a")["pages"]) == 2

    routes["/sitemap.xml"] = (500, {}, b"boom")
    with Site(routes) as site:
        run_crawl(site.url, tmp_path / "b")
    block = read_manifest(tmp_path / "b")["sitemap"]
    assert block["sources"][0]["status"] == "error"
    assert "500" in block["sources"][0]["error"]
    assert len(read_manifest(tmp_path / "b")["pages"]) == 2

    routes["/sitemap.xml"] = (200, {}, b"<urlset><url>")
    with Site(routes) as site:
        run_crawl(site.url, tmp_path / "c")
    block = read_manifest(tmp_path / "c")["sitemap"]
    assert block["sources"][0]["status"] == "refused"
    assert len(read_manifest(tmp_path / "c")["pages"]) == 2

    with Site(routes) as site:
        run_crawl(site.url, tmp_path / "d", use_sitemap=False)
        assert site.hits["/sitemap.xml"] == 0
    data = read_manifest(tmp_path / "d")
    assert data["sitemap"]["sources"] == [] and data["sitemap"]["fetched_at"] is None
    assert len(data["pages"]) == 2


def test_sitemap_default_location_feeds_the_crawl(tmp_path):
    need_browser()
    site = Site({})
    site.routes.update({
        "/": lambda h, n: page("Accueil"),
        "/sitemap.xml": urlset(site.url + "hidden", site.url + "hidden"),
        "/hidden": lambda h, n: page("Caché"),
    })
    with site:
        run_crawl(site.url, tmp_path / "o")
    data = read_manifest(tmp_path / "o")
    assert data["sitemap"]["urls_in_scope"] == 1
    assert data["sitemap"]["urls_total"] == 1       # doublon compté une fois
    pages = by_request(tmp_path / "o")
    assert pages[site.url + "hidden"]["discovered_via"] == ["sitemap"]
    assert pages[site.url + "hidden"]["parent"] is None
    assert data["edges"] == []
