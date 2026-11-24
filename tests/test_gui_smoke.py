"""Tests de fumée de l'interface (Tk réel, sans pytest obligatoire).

Exécution : .venv/bin/python -I tests/test_gui_smoke.py
Sans affichage disponible, les tests sont ignorés avec un message.
"""

import hashlib
import json
import os
import sys
import tempfile
import time
import threading
import tkinter as tk
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import crawler_gui  # noqa: E402
import ui_preferences  # noqa: E402
import ui_theme  # noqa: E402
from PIL import Image  # noqa: E402
from site_map import build_site_map  # noqa: E402

FAKE_COOKIE = "sessionid=FAKE_123"

# Les préférences de l'utilisateur ne sont jamais touchées par les tests.
PREFS_FILE = Path(tempfile.mkdtemp(prefix="wc_prefs_")) / "preferences.json"
ui_preferences.preferences_path = lambda: PREFS_FILE


class Skip(Exception):
    pass


def make_app(run_dir=None):
    try:
        root = tk.Tk()
    except tk.TclError as exc:
        raise Skip(f"affichage indisponible : {exc}") from exc
    root.withdraw()
    PREFS_FILE.unlink(missing_ok=True)
    with mock.patch.object(crawler_gui, "load_preferences", return_value={
        "url_history": [], "output_history": [], "output_directory": "",
    }):
        app = crawler_gui.CrawlerApp(root, lambda argv: None)
    app.run_dir = Path(run_dir or tempfile.mkdtemp(prefix="wc_gui_"))
    return app


def record(path, status="success", error="", depth=1, screenshot=None):
    url = f"https://example.com/{path}"
    return {
        "url": url, "requested_url": url, "title": f"Page {path}",
        "depth": depth, "parent": "https://example.com/", "status": status,
        "error": error, "screenshot": screenshot, "thumbnail": None,
    }


def finish(app):
    app.root.update()
    app.destroy_window()


def test_same_record_twice_is_one_row():
    app = make_app()
    first = record("a")
    app.handle({"kind": "record", "record": first})
    app.handle({"kind": "record", "record": dict(first, title="Nouveau")})
    app.flush_ui()
    assert len(app.records) == 1
    assert len(app.history.get_children()) == 1
    assert app.history.item("0", "text") == "Nouveau"
    assert app.tally["analyzed"] == 1
    finish(app)


def test_approval_event_released_on_close():
    app = make_app()
    summary = {"pages": 3, "relations": 2, "captures": 2, "errors": 0,
               "blocked": 0, "not_analyzed": 1}
    decision = {"event": threading.Event(), "approved": True}
    app.handle({"kind": "analysis_ready", "summary": summary,
                "decision": decision})
    assert app.pending_decision is decision and not decision["event"].is_set()
    assert app.approval_frame.winfo_manager()
    app.busy = True
    with mock.patch.object(crawler_gui.messagebox, "askyesno",
                           return_value=True):
        app.close()
    assert app.closing and decision["event"].is_set()
    assert decision["approved"] is False
    finish(app)


def test_approval_buttons_and_exception_path():
    app = make_app()
    summary = {"pages": 1, "captures": 1, "errors": 0, "blocked": 0,
               "not_analyzed": 0, "relations": 0}
    decision = {"event": threading.Event(), "approved": False}
    app.handle({"kind": "analysis_ready", "summary": summary,
                "decision": decision})
    app.resolve_approval(True)
    assert decision["event"].is_set() and decision["approved"] is True
    assert not app.approval_frame.winfo_manager()

    broken = {"event": threading.Event(), "approved": True}
    with mock.patch.object(app, "show_approval", side_effect=RuntimeError):
        try:
            app.handle({"kind": "analysis_ready", "summary": summary,
                        "decision": broken})
        except RuntimeError:
            pass
    assert broken["event"].is_set() and broken["approved"] is False

    stopped = {"event": threading.Event(), "approved": False}
    app.handle({"kind": "analysis_ready", "summary": summary,
                "decision": stopped})
    app.operation = "crawl"
    app.request_stop()
    assert stopped["event"].is_set() and stopped["approved"] is False
    finish(app)


def test_filters_and_search_combined():
    app = make_app()
    app.handle({"kind": "record", "record": record("ok")})
    app.handle({"kind": "record", "record": record(
        "bad", "error", "HTTP 404 Not Found")})
    app.handle({"kind": "record", "record": record("robots", "blocked")})
    app.category.set("Erreurs")
    app.refresh_history()
    assert [app.records[i]["title"] for i in app.visible_indices] == [
        "Page bad"]
    app.category.set("Tout")
    app.search.set("robots")
    app.refresh_history()
    assert len(app.history.get_children()) == 1
    # une mise à jour incrémentale respecte le filtre courant
    app.handle({"kind": "record", "record": record("robots2", "blocked")})
    assert len(app.history.get_children()) == 2
    app.search.set("")
    app.category.set("Erreurs + bloquées")
    app.refresh_history()
    assert len(app.history.get_children()) == 3
    finish(app)


def test_fatal_secret_not_displayed_and_copy_matches():
    app = make_app()
    message = f"Echec reseau\nCookie: {FAKE_COOKIE}"
    app.handle({"kind": "fatal", "message": message})
    app.root.update()
    shown = []

    def walk(widget):
        for child in widget.winfo_children():
            if isinstance(child, (tk.Label, ttk_label())):
                shown.append(str(child.cget("text")))
            walk(child)
    walk(app.root)
    shown.append(app.logs.get("1.0", "end"))
    shown.append(app.status.get())
    assert not any(FAKE_COOKIE in text for text in shown)

    app.handle({"kind": "record", "record": record(
        "bad", "error", f"Cookie: {FAKE_COOKIE}")})
    app.handle({"kind": "record", "record": record(
        "bad2", "capture_error", "Timeout")})
    app.navigate("diagnostics")
    app.history.selection_set("0", "1")
    app.refresh_details(force=True)
    displayed = app.details.get("1.0", "end-1c")
    assert FAKE_COOKIE not in displayed
    with mock.patch.object(crawler_gui.messagebox, "askokcancel",
                           return_value=True):
        app.copy_details()
    assert app.root.clipboard_get() == displayed
    finish(app)


def ttk_label():
    from tkinter import ttk
    return ttk.Label


def test_map_positions_are_stable():
    app = make_app()
    records = [
        record("a", screenshot=None),
        record("b", status="success"),
    ]
    records[0]["parent"] = None
    records[0]["url"] = records[0]["requested_url"] = "https://example.com/"
    records[1]["parent"] = "https://example.com/"
    graph1 = build_site_map(app.run_dir, records)
    app.handle({"kind": "graph", "graph": graph1})
    app.root.update()
    before = dict(app.map.positions)
    more = records + [record("c")]
    more[2]["parent"] = "https://example.com/"
    graph2 = build_site_map(app.run_dir, more)
    app.handle({"kind": "graph", "graph": graph2})
    app.root.update()
    assert all(app.map.positions[k] == v for k, v in before.items())
    assert len(set(app.map.positions.values())) == len(app.map.positions)
    app.map.zoom_by(1.25)
    app.map.fit()
    for _ in range(6):
        time.sleep(0.05)
        app.root.update()
    assert app.map.job is None and app.map.hits
    finish(app)


# ---------------------------------------------------------------------------
# Phase C : consultation, exports, sitemap, options avancées
# ---------------------------------------------------------------------------
BASE = "https://example.com"


def fake_run(parent, schema=2, extra=None):
    run = Path(parent) / "run"
    (run / "shots").mkdir(parents=True)
    pages = []
    for index, name in enumerate(("", "a", "b")):
        url = f"{BASE}/{name}"
        shot = f"shots/{index}.png"
        Image.new("RGB", (320, 480), (40 * index, 90, 160)).save(run / shot)
        pages.append({
            "url": url, "title": f"Page {name or 'accueil'}",
            "depth": 0 if not name else 1, "screenshot": shot,
            "thumbnail": None, "width": 320, "height": 480,
            "parent": None if not name else f"{BASE}/",
            "requested_url": url, "status": "success", "error": "",
            "forms": [], "redirect_chain": [],
            "discovered_via": ["start" if not name else "links"],
        })
    manifest = {
        "schema": schema, "graph_version": 1,
        "config": {"url": f"{BASE}/", "max_pages": 50, "retries": 3},
        "scheduled": [p["url"] for p in pages], "pending": [],
        "active": None, "pages": pages,
        "edges": [{"source": f"{BASE}/", "target": p["url"]}
                  for p in pages[1:]],
        "attempts": [], "links_captured_for": [f"{BASE}/"], "warnings": [],
        "state": "completed", "sitemap": {}, "external_links": [],
        **(extra or {}),
    }
    (run / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return run


def snapshot(root):
    result = {}
    for path in sorted(Path(root).rglob("*")):
        stat = path.stat()
        digest = (hashlib.sha256(path.read_bytes()).hexdigest()
                  if path.is_file() else "")
        result[str(path.relative_to(root))] = (stat.st_mtime_ns, digest)
    return result


def pump(app, predicate, timeout=30.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        app.root.update()
        if predicate():
            return
        time.sleep(0.02)
    raise AssertionError("délai dépassé en attendant l'événement")


def state(widget):
    return str(widget.cget("state"))


def test_consultation_is_read_only_and_enables_exports():
    with tempfile.TemporaryDirectory() as tmp:
        run = fake_run(tmp)
        before = snapshot(run)
        app = make_app()
        app.load_exploration(run)
        pump(app, lambda: app.readonly)
        assert snapshot(run) == before
        assert len(app.records) == 3 and app.tally["captures"] == 3
        assert app.readonly_frame.winfo_manager()
        assert "Consultation seule" in app.readonly_label.cget("text")
        assert state(app.start_button) == "disabled"
        assert state(app.retry_button) == "disabled"
        for button in (app.project_button, app.figma_open_button,
                       app.figma_prepare_button, app.web_create_button,
                       app.gallery_button, app.consult_resume_button):
            assert state(button) == "normal", button
        assert app.retries.get() == "3"
        assert not app.busy and app.operation is None
        # « Reprendre cette exploration » passe par le chemin de reprise
        with mock.patch.object(app, "resume_directory") as resume:
            app.resume_consulted()
        resume.assert_called_once_with(Path(run).resolve())
        assert snapshot(run) == before
        finish(app)


def test_consultation_errors_are_clean():
    with tempfile.TemporaryDirectory() as tmp:
        app = make_app()
        secret = "Cookie: sessionid=FAKE_123"
        cases = {}
        empty = Path(tmp) / "empty"
        empty.mkdir()
        cases["manifest.json"] = empty
        corrupt = Path(tmp) / "corrupt"
        corrupt.mkdir()
        (corrupt / "manifest.json").write_text("{pas du json " + secret)
        cases["corrompu"] = corrupt
        invalid = Path(tmp) / "invalid"
        invalid.mkdir()
        (invalid / "manifest.json").write_text(
            json.dumps({"schema": 2, "config": secret}))
        cases["invalide"] = invalid
        cases["introuvable"] = Path(tmp) / "disparu"
        for needle, directory in cases.items():
            app.load_exploration(directory)
            pump(app, lambda: not app.busy)
            assert not app.readonly, needle
            assert needle in app.notice_text, (needle, app.notice_text)
            assert "FAKE_123" not in app.notice_text
        future = fake_run(Path(tmp) / "f_parent" if False else
                          tempfile.mkdtemp(dir=tmp), schema=99)
        app.load_exploration(future)
        pump(app, lambda: app.readonly)
        assert app.consult_future and len(app.records) == 3
        assert state(app.consult_resume_button) == "disabled"
        finish(app)


def test_web_map_export_from_ui():
    with tempfile.TemporaryDirectory() as tmp:
        run = fake_run(tmp)
        app = make_app()
        app.load_exploration(run)
        pump(app, lambda: app.readonly)
        assert app.web_dest.get() == str(Path(run).resolve() / "exports")
        destination = Path(tmp) / "out"
        app.web_dest.set(str(destination))
        app.web_dest_custom = True
        app.web_quality.set(80)
        threads = []
        real = crawler_gui.create_web_map

        def spy(*args, **kwargs):
            threads.append(threading.current_thread())
            return real(*args, **kwargs)

        with mock.patch.object(crawler_gui, "create_web_map", spy):
            app.create_web_pack()
            assert app.busy
            pump(app, lambda: app.web_result is not None
                 or "Échec" in app.web_report.cget("text"))
        assert app.web_result is not None, app.web_report.cget("text")
        assert threads and threads[0] is not threading.main_thread()
        result = app.web_result
        assert result.index_html.is_file()
        assert destination in result.path.parents
        report = app.web_report.cget("text")
        assert "Poids avant" in report and "Gain" in report
        assert "qualité 80" in report
        assert float(app.web_progress.cget("value")) >= 1
        for button in (app.web_open_button, app.web_reveal_button,
                       app.web_copy_button):
            assert state(button) == "normal"
        with mock.patch.object(crawler_gui.webbrowser, "open") as opened:
            app.open_web_map()
        opened.assert_called_once_with(result.index_html.as_uri())
        with mock.patch.object(crawler_gui.subprocess, "run") as ran, \
                mock.patch.object(crawler_gui.sys, "platform", "darwin"):
            app.reveal(result.path)
        assert ran.call_args.args[0] == ["open", "-R", str(result.path)]
        assert "shell" not in ran.call_args.kwargs
        app.copy_path(result.path)
        assert app.root.clipboard_get() == str(result.path)
        finish(app)


def test_figma_prepare_shows_path_without_dialog():
    with tempfile.TemporaryDirectory() as tmp:
        run = fake_run(tmp)
        app = make_app()
        app.load_exploration(run)
        pump(app, lambda: app.readonly)
        guide = " ".join(label.cget("text") for label in app.figma_guide)
        assert str(crawler_gui.FIGMA_PLUGIN_MANIFEST) in guide
        assert "Import plugin from manifest" in guide
        assert "bundle.json" in guide and "⌘⌥P" in guide
        boom = AssertionError("dialogue bloquant interdit")
        with mock.patch.object(crawler_gui.messagebox, "askyesno",
                               side_effect=boom), \
                mock.patch.object(crawler_gui.messagebox, "showinfo",
                                  side_effect=boom), \
                mock.patch.object(crawler_gui.webbrowser, "open") as opened:
            app.prepare_figma()
            pump(app, lambda: app.figma_result is not None or (
                not app.busy and app.operation is None))
            assert app.figma_result is not None, app.notice_text
        assert not opened.called  # Figma ne s'ouvre que sur clic
        info = app.figma_info.cget("text")
        assert app.figma_result["path"] in info
        assert "Compatibilité : OK" in info or "PROBLÈMES" in info
        assert "Lots" in info
        assert state(app.figma_reveal_button) == "normal"
        assert not app.bridge  # « préparer seulement » ne démarre aucun pont
        finish(app)


def sitemap_summary(**changes):
    return {"pages": 3, "relations": 2, "captures": 2, "errors": 0,
            "blocked": 0, "not_analyzed": 1, "sitemap_urls_in_scope": 120,
            "sitemap_only": 70, "links_only": 5, "in_both": 50,
            "sitemap_not_analyzed": 70, "suggested_max_pages": 125,
            **changes}


def test_sitemap_panel_and_use_limit_button():
    app = make_app()
    app.max_pages = 50
    app.maximum.set("50")
    decision = {"event": threading.Event(), "approved": True}
    with mock.patch.object(app, "launch") as launch, \
            mock.patch.object(app, "resume_directory") as resume:
        app.handle({"kind": "analysis_ready", "summary": sitemap_summary(),
                    "decision": decision})
        texts = []

        def walk(widget):
            for child in widget.winfo_children():
                try:
                    texts.append(str(child.cget("text")))
                except tk.TclError:
                    pass
                walk(child)
        walk(app.approval_frame)
        joined = "\n".join(texts)
        for expected in ("120 URL du sitemap", "70 dans le sitemap mais",
                         "5 trouvées par les liens", "70 non analysées",
                         "garantie d’exhaustivité", "Refuser et sauvegarder"):
            assert expected in joined, expected
        assert "Utiliser 125 comme limite" in joined
        app.use_limit_button.invoke()
        assert app.maximum.get() == "125"
        assert not launch.called and not resume.called
        assert app.pending_decision is decision
        assert not decision["event"].is_set() and not app.busy
        assert app.operation is None
        # suggestion inférieure ou égale à la limite : aucun bouton
        app.max_pages = 500
        app.handle({"kind": "analysis_ready", "summary": sitemap_summary(),
                    "decision": {"event": threading.Event(),
                                 "approved": True}})
        assert not app.suggested_limit
    finish(app)


def test_continue_with_limit_refuses_then_resumes():
    app = make_app()
    app.max_pages = 50
    decision = {"event": threading.Event(), "approved": True}
    app.handle({"kind": "analysis_ready", "summary": sitemap_summary(),
                "decision": decision})
    with mock.patch.object(app, "resume_directory") as resume:
        app.continue_limit_button.invoke()
        assert decision["event"].is_set() and decision["approved"] is False
        assert not resume.called  # attend la fin du moteur
        app.handle({"kind": "finished", "stats": {
            "screenshots": 0, "errors": 0, "blocked": 0},
            "stopped": False, "elapsed": 0.1})
    resume.assert_called_once_with(app.run_dir, max_pages=125)
    assert app.continue_limit is None
    finish(app)


def test_advanced_options_reach_config():
    import crawler
    with tempfile.TemporaryDirectory() as tmp:
        app = make_app()
        app.remember = lambda **_: None
        app.url.set("https://example.com")
        app.output.set(tmp)
        configs = []
        with mock.patch.object(app, "launch", configs.append):
            app.parse_config = crawler.parse_args
            app.start()
            app.retries.set("4")
            app.use_sitemap.set(False)
            app.capture_http.set(True)
            app.start()
        default, custom = configs
        assert (default.retries, default.use_sitemap,
                default.capture_http_errors) == (2, True, False)
        assert (custom.retries, custom.use_sitemap,
                custom.capture_http_errors) == (4, False, True)
        # reprise : réglages enregistrés conservés, limite relevée
        run = fake_run(tmp)
        configs.clear()
        with mock.patch.object(app, "launch", configs.append):
            app.settings_baseline = {"retries": "3", "capture": False,
                                     "sitemap": True, "max_pages": "50"}
            app.retries.set("3")
            app.use_sitemap.set(True)
            app.capture_http.set(False)
            app.resume_directory(run, max_pages=80)
            app.retries.set("5")
            app.resume_directory(run)
        first, second = configs
        assert first.resume and first.max_pages == 80 and first.retries == 3
        assert second.retries == 5 and second.max_pages == 50
        finish(app)


def test_capture_error_label_and_inspector_extras():
    assert ui_theme.status_info("capture_error")["label"] == "Échec de capture"
    assert ui_theme.status_info("degraded")["label"] == "Capture dégradée"
    item = record("p")
    item.update(
        redirect_chain=[{"url": "https://example.com/old", "status": 301},
                        {"url": "https://example.com/new?token=FAKE_TOKEN_9",
                         "status": None}],
        forms=[{"action": "https://pay.example.net/x?token=FAKE_TOKEN_9",
                "method": "POST", "field_count": 3, "has_password": True,
                "field_types": ["password"], "value": "SECRET_VALUE"}],
        discovered_via=["start", "sitemap"])
    text = crawler_gui.describe_page_extras(item)
    assert "FAKE_TOKEN_9" not in text and "SECRET_VALUE" not in text
    assert "POST" in text and "3 champ(s)" in text
    assert "mot de passe : oui" in text and "(301)" in text
    assert "page de départ, sitemap" in text
    app = make_app()
    app.inspector.show(item)
    assert "Formulaires : 1" in app.inspector.extra.cget("text")
    app.inspector.show(record("q"))
    assert not app.inspector.extra.winfo_manager()
    finish(app)


# ---------------------------------------------------------------------------
# Refonte : menu « Ouvrir le projet », Figma, navigation, tableau, thème
# ---------------------------------------------------------------------------
GOOD_FIGMA = "https://www.figma.com/design/AbCdEf123456/Mon-fichier?node-id=1-2"


def loaded_app(tmp):
    run = fake_run(tmp)
    app = make_app()
    app.load_exploration(run)
    pump(app, lambda: app.readonly)
    return app, run


def make_pack(run, name, mtime):
    folder = Path(run) / "exports" / name
    folder.mkdir(parents=True)
    index = folder / "index.html"
    index.write_text("<html></html>", encoding="utf-8")
    os.utime(index, (mtime, mtime))
    return index


def test_project_menu_labels_and_gating():
    with tempfile.TemporaryDirectory() as tmp:
        app = make_app()
        assert state(app.project_button) == "disabled"
        assert state(app.figma_open_button) == "disabled"
        menu = app.project_menu
        labels = [menu.entrycget(i, "label") for i in (0, 1, 3, 4, 6)]
        assert labels == [
            "Carte interactive (HTML)", "Dans Figma",
            "Modifier le lien Figma…", "Oublier le lien Figma",
            "Afficher le dossier de l’exploration"]
        # sans exploration chargée, aucune action ne fait quoi que ce soit
        with mock.patch.object(crawler_gui.webbrowser, "open") as opened:
            app.open_project_html()
            app.open_project_figma()
        assert not opened.called and not app.busy
        finish(app)
        app, _run = loaded_app(tmp)
        assert state(app.project_button) == "normal"  # consultation seule
        assert app.readonly
        app.operation = "crawl"
        app.set_busy(True)
        assert state(app.project_button) == "disabled"
        assert state(app.stop_button) == "normal"
        assert app.stop_button.winfo_manager() == "pack"
        app.operation = None
        app.set_busy(False)
        assert not app.stop_button.winfo_manager()
        finish(app)


def test_web_map_excel_checkbox_and_open_button():
    with tempfile.TemporaryDirectory() as tmp:
        app, run = loaded_app(tmp)
        assert app.web_excel.get() is True
        assert state(app.web_excel_button) == "disabled"
        pack = Path(tmp) / "pack"
        pack.mkdir()
        (pack / "index.html").write_text("<html></html>")
        (pack / "Web_Map_x.xlsx").write_bytes(b"x")

        def make_result(flag):
            result = crawler_gui.WebMapResult(
                path=pack, index_html=pack / "index.html",
                report=mock.MagicMock(),
                stats={"excel": "Web_Map_x.xlsx" if flag else None})
            result.report.format_report.return_value = "rapport"
            return result

        for flag in (True, False):
            app.web_excel.set(flag)
            with mock.patch.object(crawler_gui, "create_web_map",
                                   return_value=make_result(flag)) as created:
                app.create_web_pack()
                pump(app, lambda: app.web_result is not None)
            assert created.call_args.kwargs["include_excel"] is flag
            assert state(app.web_excel_button) == (
                "normal" if flag else "disabled")
            assert ("Web_Map_x.xlsx" in app.web_report.cget("text")) == flag
        app.show_web_result(make_result(True))
        with mock.patch.object(crawler_gui.subprocess, "run") as ran, \
                mock.patch.object(crawler_gui.sys, "platform", "darwin"):
            app.open_web_excel()
        assert ran.call_args.args[0] == ["open", str(pack / "Web_Map_x.xlsx")]
        finish(app)


def test_open_project_html_opens_latest_pack_without_recreating():
    with tempfile.TemporaryDirectory() as tmp:
        app, run = loaded_app(tmp)
        make_pack(run, "Web_Map_a_20260101-000000", 1_000_000)
        newest = make_pack(run, "Web_Map_a_20260301-000000", 2_000_000)
        make_pack(run, "Web_Map_a_20250101-000000", 500_000)
        with mock.patch.object(crawler_gui, "create_web_map") as created, \
                mock.patch.object(crawler_gui.webbrowser, "open") as opened:
            app.open_project_html()
        opened.assert_called_once_with(newest.resolve().as_uri())
        assert not created.called and not app.busy
        finish(app)


def test_open_project_html_creates_then_opens_in_worker_thread():
    with tempfile.TemporaryDirectory() as tmp:
        app, run = loaded_app(tmp)
        assert crawler_gui.latest_web_map(run) is None
        calls = []
        real = crawler_gui.create_web_map

        def spy(*args, **kwargs):
            calls.append((threading.current_thread(), kwargs))
            return real(*args, **kwargs)

        with mock.patch.object(crawler_gui, "create_web_map", spy), \
                mock.patch.object(crawler_gui.webbrowser, "open") as opened:
            app.open_project_html()
            assert app.busy and app.operation == "webmap"
            pump(app, lambda: opened.called or not app.busy)
            assert opened.call_count == 1
            thread, kwargs = calls[0]
            assert thread is not threading.main_thread()
            assert kwargs["quality"] == 75
            index = Path(app.web_result.index_html)
            opened.assert_called_once_with(index.as_uri())
            assert index.parent.parent.resolve() == (Path(run) / "exports").resolve()
            # deuxième appel : le pack existe, aucune nouvelle création
            opened.reset_mock()
            pump(app, lambda: not app.busy)
            app.open_project_html()
            assert len(calls) == 1
            opened.assert_called_once_with(index.resolve().as_uri())
        finish(app)


def test_figma_link_validation_storage_and_run_directory_untouched():
    with tempfile.TemporaryDirectory() as tmp:
        app, run = loaded_app(tmp)
        before = snapshot(run)
        got = []
        app.show_figma_link_panel(got.append)
        assert app.link_panel in app.banner_visible
        for bad in ("", "figma.com/design/ABCDEF123",
                    "http://www.figma.com/design/ABCDEF123",
                    "https://evil.example/design/ABCDEF123",
                    "https://www.figma.com.evil.example/design/ABCDEF123",
                    "https://www.figma.com@evil.example/design/ABCDEF123",
                    "https://www.figma.com/community/ABCDEF123",
                    "https://www.figma.com/design/",
                    "javascript:alert(1)"):
            assert app.submit_figma_link(bad) is False, bad
            assert "figma.com" in app.link_error.cget("text")
            assert "design/, file/, board/ ou proto/" in \
                app.link_error.cget("text")
        assert ui_preferences.figma_url_for(run) is None and not got
        assert app.link_panel in app.banner_visible
        assert app.submit_figma_link(GOOD_FIGMA) is True
        assert got == [GOOD_FIGMA]
        assert app.link_panel not in app.banner_visible
        assert ui_preferences.figma_url_for(run) == GOOD_FIGMA
        stored = json.loads(PREFS_FILE.read_text(encoding="utf-8"))
        assert stored["figma_files"] == {str(Path(run).resolve()): GOOD_FIGMA}
        assert GOOD_FIGMA in app.figma_link_label.cget("text") or \
            "figma.com" in app.figma_link_label.cget("text")
        assert state(app.figma_forget_button) == "normal"
        assert snapshot(run) == before  # jamais dans le dossier d'exploration
        # autres préférences préservées lors d'une mémorisation d'historique
        ui_preferences.remember_choices(url="https://example.com/")
        assert ui_preferences.figma_url_for(run) == GOOD_FIGMA
        # oublier
        app.forget_figma_link()
        assert ui_preferences.figma_url_for(run) is None
        assert state(app.figma_forget_button) == "disabled"
        # alternatives du dialogue
        got.clear()
        app.show_figma_link_panel(got.append)
        app.skip_figma_link()
        assert got == [None] and app.link_panel not in app.banner_visible
        app.show_figma_link_panel(got.append)
        app.cancel_figma_link()
        assert got == [None] and app.link_panel not in app.banner_visible
        assert snapshot(run) == before
        finish(app)


class FakeBridgeUnavailable(Exception):
    pass


def fake_bridge_module(box, fail_message=None):
    created = []

    class FakeBridge:
        def __init__(self, bundle_path, lot_paths=(), timeout=0):
            self.args = (bundle_path, tuple(lot_paths), timeout)
            self.stopped = 0
            created.append(self)

        def start(self):
            if fail_message:
                raise FakeBridgeUnavailable(fail_message)
            return self

        def status(self):
            return dict(box)

        def stop(self):
            self.stopped += 1

    import types
    module = types.ModuleType("figma_bridge")
    module.FigmaBridge = FakeBridge
    module.BridgeUnavailable = FakeBridgeUnavailable
    return module, created


def bridge_box(**changes):
    return {"active": True, "port": 4567, "url": "http://127.0.0.1:4567",
            "remaining_s": 298, "served": 0, "total": 2, "finished": False,
            "error": None, **changes}


def test_figma_flow_bridge_countdown_recovered_and_stopped_on_close():
    with tempfile.TemporaryDirectory() as tmp:
        app, run = loaded_app(tmp)
        box = bridge_box()
        module, created = fake_bridge_module(box)
        runs, threads = [], []
        real_bundle = crawler_gui.create_figma_bundle

        def bundle_spy(*args, **kwargs):
            threads.append(threading.current_thread())
            return real_bundle(*args, **kwargs)

        with mock.patch.dict(sys.modules, {"figma_bridge": module}), \
                mock.patch.object(crawler_gui, "create_figma_bundle",
                                  bundle_spy), \
                mock.patch.object(
                    crawler_gui.subprocess, "run",
                    side_effect=lambda *a, **k: runs.append((a, k))), \
                mock.patch.object(crawler_gui, "FIGMA_APP_PATH",
                                  SimpleNamespace(exists=lambda: True)), \
                mock.patch.object(crawler_gui.sys, "platform", "darwin"):
            app.open_project_figma()
            # premier usage : dialogue intégré, rien n'est encore préparé
            assert app.link_panel in app.banner_visible and not created
            assert app.submit_figma_link("https://www.figma.com/x") is False
            assert app.submit_figma_link(GOOD_FIGMA) is True
            assert app.busy and app.operation == "figma"
            pump(app, lambda: app.bridge is not None)
        assert threads and threads[0] is not threading.main_thread()
        bridge = created[0]
        assert bridge is app.bridge
        bundle, lots, timeout = bridge.args
        assert Path(bundle).name == "bundle.json" and timeout == 300
        assert lots == ()
        (command,), kwargs = runs[0]
        assert command == ["open", "-a", "Figma", GOOD_FIGMA]
        assert "shell" not in kwargs
        assert app.bridge_panel in app.banner_visible
        texts = []

        def walk(widget):
            for child in widget.winfo_children():
                try:
                    texts.append(str(child.cget("text")))
                except tk.TclError:
                    pass
                walk(child)
        walk(app.bridge_panel)
        joined = "\n".join(texts)
        assert "Figma s’ouvre." in joined and "⌘⌥P" in joined
        assert "ne démarre que lorsque vous lancez le plugin" in joined
        assert "Arrêter le pont" in joined
        assert "Le plugin n’est pas installé ?" in joined
        state_text = app.bridge_state.cget("text")
        assert "expire dans 4:58" in state_text and "en attente" in state_text
        # compte à rebours lu via status()
        app.root.after_cancel(app.bridge_job)
        box.update(remaining_s=120, served=1)
        app.refresh_bridge()
        assert "2:00" in app.bridge_state.cget("text")
        assert "1/2" in app.bridge_state.cget("text")
        # état « récupéré » quand served == total
        app.root.after_cancel(app.bridge_job)
        box.update(served=2, finished=True, active=False)
        app.refresh_bridge()
        assert "Import récupéré par le plugin" in app.bridge_state.cget("text")
        assert app.bridge_job is None
        # aide d'installation : chemin absolu du manifest + Finder
        app.toggle_bridge_help()
        assert app.bridge_help.winfo_manager() == "pack"
        help_texts = []
        for child in app.bridge_help.winfo_children():
            for sub in child.winfo_children():
                try:
                    help_texts.append(str(sub.cget("text")))
                except tk.TclError:
                    pass
        assert str(crawler_gui.FIGMA_PLUGIN_MANIFEST) in "\n".join(help_texts)
        # fermeture : le pont est arrêté
        app.close()
        assert app.closing and bridge.stopped >= 1 and app.bridge is None


def test_figma_flow_stop_button_and_error_redaction():
    with tempfile.TemporaryDirectory() as tmp:
        app, run = loaded_app(tmp)
        ui_preferences.remember_figma_url(run, GOOD_FIGMA)
        box = bridge_box(error=f"échec Cookie: {FAKE_COOKIE}")
        module, created = fake_bridge_module(box)
        with mock.patch.dict(sys.modules, {"figma_bridge": module}), \
                mock.patch.object(crawler_gui, "FIGMA_APP_PATH",
                                  SimpleNamespace(exists=lambda: False)), \
                mock.patch.object(crawler_gui.webbrowser, "open") as opened:
            app.open_project_figma()  # lien mémorisé : aucun dialogue
            assert app.link_panel not in app.banner_visible
            pump(app, lambda: app.bridge is not None)
        opened.assert_called_once_with(GOOD_FIGMA)  # repli navigateur
        assert FAKE_COOKIE not in app.bridge_state.cget("text")
        assert "Pont en erreur" in app.bridge_state.cget("text")
        app.bridge_stop_button.invoke()
        assert created[0].stopped == 1 and app.bridge is None
        assert app.bridge_panel not in app.banner_visible
        app.stop_bridge()  # idempotent
        assert created[0].stopped == 1
        finish(app)


def test_figma_bridge_missing_or_unavailable_falls_back():
    with tempfile.TemporaryDirectory() as tmp:
        app, run = loaded_app(tmp)
        ui_preferences.remember_figma_url(run, GOOD_FIGMA)
        no_app = SimpleNamespace(exists=lambda: False)
        with mock.patch.dict(sys.modules, {"figma_bridge": None}), \
                mock.patch.object(crawler_gui, "FIGMA_APP_PATH", no_app), \
                mock.patch.object(crawler_gui.webbrowser, "open") as opened:
            app.open_project_figma()
            pump(app, lambda: getattr(app, "notice_text", "")
                 and not app.busy)
        assert app.bridge is None
        assert "figma_bridge" in app.notice_text
        path = app.figma_result["path"]
        assert path in app.notice_text
        assert app.root.clipboard_get() == path  # chemin copié
        opened.assert_called_once_with(GOOD_FIGMA)
        # pont présent mais indisponible : message assaini
        app.hide_notice()
        del app.notice_text
        module, created = fake_bridge_module(
            bridge_box(), f"port occupé Cookie: {FAKE_COOKIE}")
        with mock.patch.dict(sys.modules, {"figma_bridge": module}), \
                mock.patch.object(crawler_gui, "FIGMA_APP_PATH", no_app), \
                mock.patch.object(crawler_gui.webbrowser, "open"):
            app.open_project_figma()
            pump(app, lambda: getattr(app, "notice_text", "")
                 and not app.busy)
        assert app.bridge is None
        assert "port occupé" in app.notice_text
        assert FAKE_COOKIE not in app.notice_text
        finish(app)


def test_open_figma_command_variants():
    present = SimpleNamespace(exists=lambda: True)
    absent = SimpleNamespace(exists=lambda: False)
    with mock.patch.object(crawler_gui.sys, "platform", "darwin"), \
            mock.patch.object(crawler_gui, "FIGMA_APP_PATH", present), \
            mock.patch.object(crawler_gui.subprocess, "run") as ran, \
            mock.patch.object(crawler_gui.webbrowser, "open") as opened:
        crawler_gui.open_figma(GOOD_FIGMA)
        assert ran.call_args.args[0] == ["open", "-a", "Figma", GOOD_FIGMA]
        crawler_gui.open_figma()
        assert ran.call_args.args[0] == ["open", "-a", "Figma"]
        assert "shell" not in ran.call_args.kwargs and not opened.called
    with mock.patch.object(crawler_gui.sys, "platform", "darwin"), \
            mock.patch.object(crawler_gui, "FIGMA_APP_PATH", absent), \
            mock.patch.object(crawler_gui.subprocess, "run") as ran, \
            mock.patch.object(crawler_gui.webbrowser, "open") as opened:
        crawler_gui.open_figma(GOOD_FIGMA)
        opened.assert_called_once_with(GOOD_FIGMA)
        assert not ran.called


def test_navigation_between_all_pages_without_exception():
    with tempfile.TemporaryDirectory() as tmp:
        app, run = loaded_app(tmp)
        assert set(app.pages) == {"configure", "map", "history",
                                  "diagnostics", "gallery", "export"}
        for _round in range(2):
            for name in app.pages:
                app.navigate(name)
                app.root.update()
                assert app.page == name
                assert app.pages[name].winfo_manager() == "pack"
                assert app.page_title.cget("text") == \
                    crawler_gui.PAGE_TEXT[name][0]
                assert app.crumb_page.cget("text") == \
                    crawler_gui.PAGE_TEXT[name][0]
                assert bool(app.search_field.winfo_manager()) == (
                    name in crawler_gui.SEARCH_PAGES)
                assert bool(app.inspector.frame.winfo_manager()) == (
                    name in {"map", "history"})
                assert app.nav_buttons[name].active
        assert app.crumb_domain.cget("text") == "example.com"
        assert app.project_name.cget("text") == "example.com"
        # ⌘F : ouvre la recherche des pages depuis une page sans recherche
        app.navigate("export")
        app.focus_search()
        assert app.page == "history"
        # barre latérale repliable
        app.toggle_sidebar()      # repli partiel : rail d'icônes
        assert app.sidebar.winfo_manager() == "pack"
        assert app.sidebar_collapsed
        app.toggle_sidebar()
        assert app.sidebar.winfo_manager() == "pack"
        assert not app.sidebar_collapsed
        finish(app)


def test_rich_table_selection_double_click_and_category_tabs():
    with tempfile.TemporaryDirectory() as tmp:
        app, run = loaded_app(tmp)
        app.set_readonly(False)
        app.reset_records()
        shot = record("a", screenshot="shots/0.png")
        for item in (shot, record("b", "error", "HTTP 500"),
                     record("c", "blocked"), record("d", "external"),
                     record("e", "resource")):
            app.handle({"kind": "record", "record": item})
        app.flush_ui()
        table = app.history
        assert table.get_children() == ("0", "1", "2", "3", "4")
        assert table.item("1", "text") == "Page b"
        click = SimpleNamespace
        with mock.patch.object(app, "open_row_capture"):
            table._click(click(x=100, y=table.ROW_H * 1 + 5, state=0))
            assert table.selection() == ("1",)
            table._click(click(x=100, y=table.ROW_H * 3 + 5, state=1))
            assert table.selection() == ("1", "2", "3")
            table._click(click(x=100, y=table.ROW_H * 2 + 5, state=4))
            assert table.selection() == ("1", "3")
        table.selection_set("1")
        pump(app, lambda: "Page b" in app.inspector.title.cget("text"))
        assert "HTTP 500" in app.inspector.error.cget("text")
        # sélection multiple -> diagnostics
        table.selection_set("1", "2")
        pump(app, lambda: app.page == "diagnostics")
        app.refresh_details(force=True)
        assert "HTTP 500" in app.details.get("1.0", "end")
        # double-clic / Entrée : ouvre la capture
        app.run_dir = Path(run)
        table.selection_set("0")
        with mock.patch.object(crawler_gui.webbrowser, "open") as opened:
            app.open_selected()
        opened.assert_called_once_with(
            (Path(run) / "shots/0.png").resolve().as_uri())
        # onglets segmentés à compteurs
        tabs = app.tab_bars[0]
        assert tabs.counts == {"Tout": 5, "Réussies": 1, "Erreurs": 1,
                               "Bloquées": 1, "Ressources": 1, "Externes": 1}
        for tab, expected in (("Erreurs", ["Page b"]),
                              ("Bloquées", ["Page c"]),
                              ("Ressources", ["Page e"]),
                              ("Externes", ["Page d"]),
                              ("Réussies", ["Page a"]),
                              ("Tout", ["Page a", "Page b", "Page c",
                                        "Page d", "Page e"])):
            tabs._select(tab)
            app.refresh_history()
            assert [app.records[i]["title"] for i in app.visible_indices] \
                == expected, tab
            assert [table.item(i, "text") for i in table.get_children()] \
                == expected
        # filtres historiques toujours valides
        app.category.set("Erreurs + bloquées")
        app.refresh_history()
        assert len(app.history.get_children()) == 2
        app.category.set("Tout")
        app.search.set("page d")
        app.refresh_history()
        assert app.history.get_children() == ("3",)
        finish(app)


def test_actions_matrix_retry_resume_stop_and_invalid_start():
    with tempfile.TemporaryDirectory() as tmp:
        app = make_app()
        for item in (record("ok"), record("bad", "error", "HTTP 404"),
                     record("rob", "blocked")):
            app.handle({"kind": "record", "record": item})
        app.flush_ui()
        assert state(app.retry_button) == "normal"
        app.parse_config = lambda argv: SimpleNamespace(argv=argv)
        with mock.patch.object(app, "launch") as launch, \
                mock.patch.object(crawler_gui.messagebox, "askyesno",
                                  return_value=True):
            app.retry_button.invoke()
        config = launch.call_args.args[0]
        assert config.argv[:2] == ["--resume", str(app.run_dir)]
        assert len(launch.call_args.kwargs["retry_urls"]) == 2
        # Reprendre : annulation du sélecteur = aucune action
        with mock.patch.object(crawler_gui.filedialog, "askdirectory",
                               return_value=""), \
                mock.patch.object(app, "resume_directory") as resume:
            app.resume_button.invoke()
            assert not resume.called
        with mock.patch.object(crawler_gui.filedialog, "askdirectory",
                               return_value=tmp), \
                mock.patch.object(app, "resume_directory") as resume:
            app.resume_button.invoke()
        resume.assert_called_once_with(tmp)
        # Analyser avec paramètres invalides : notice intégrée
        app.parse_config = lambda argv: (_ for _ in ()).throw(SystemExit(2))
        app.start_button.invoke()
        assert "Paramètres invalides" in app.notice_text
        assert app.notice_frame in app.banner_visible
        # robots.txt ignoré : confirmation demandée, refus = aucun lancement
        app.robots.set(False)
        with mock.patch.object(crawler_gui.messagebox, "askyesno",
                               return_value=False) as ask, \
                mock.patch.object(app, "launch") as launch:
            app.start()
        assert ask.called and not launch.called
        # Arrêter proprement
        app.operation = "crawl"
        app.set_busy(True)
        assert state(app.stop_button) == "normal"
        assert state(app.start_button) == "disabled"
        app.stop_button.invoke()
        assert app.stop.is_set()
        assert app.status.get().startswith("Arrêt demandé")
        finish(app)


def test_gallery_page_open_and_follow_live():
    with tempfile.TemporaryDirectory() as tmp:
        app, run = loaded_app(tmp)
        app.navigate("gallery")
        assert "Aucune galerie" in app.gallery_info.cget("text")
        (Path(run) / "gallery.html").write_text("<html></html>")
        app.navigate("export")
        app.navigate("gallery")
        assert "Galerie disponible" in app.gallery_info.cget("text")
        assert state(app.gallery_button) == "normal"
        with mock.patch.object(crawler_gui.webbrowser, "open") as opened:
            app.gallery_button.invoke()
        opened.assert_called_once_with(
            (Path(run) / "gallery.html").resolve().as_uri())
        app.follow = False
        app.map.set_selected("https://example.com/a")
        app.follow_live()
        assert app.follow and app.map.selected is None
        finish(app)


def test_map_search_cards_and_collapse():
    app = make_app()
    root_record = record("r")
    root_record["url"] = root_record["requested_url"] = "https://example.com/"
    root_record["parent"] = None
    records = [root_record, record("alpha"), record("beta")]
    for item in records[1:]:
        item["parent"] = "https://example.com/"
    graph = build_site_map(app.run_dir, records)
    app.handle({"kind": "graph", "graph": graph})
    app.navigate("map")
    app.root.update()
    # cartes de statistiques
    app.flush_ui()
    assert app.chips["discovered"].value == 3
    # recherche ⌘F de l'en-tête liée à la carte
    assert app.search_field._variable is app.map.search
    app.map.search.set("beta")
    assert "1 résultat" in app.map.search_info.get()
    app.search_return()
    assert app.map.selected == "https://example.com/beta"
    app.map.search.set("zzz")
    assert app.map.search_info.get() == "Aucun résultat"
    # repli / dépli et mini-carte
    app.map.toggle("https://example.com/")
    assert app.map.hidden_nodes()
    app.map.toggle_all()
    app.map.zoom_by(1.25)
    app.map.fit()
    for _ in range(6):
        time.sleep(0.03)
        app.root.update()
    assert app.map.job is None
    finish(app)


def test_recent_projects_and_identity():
    assert crawler_gui.run_identity(
        "/x/example-com/20261119_101500_desktop_ab12cd34") == (
        "example-com", "19 nov. 2026")
    assert crawler_gui.initials("www.example.com") == "EX"
    with tempfile.TemporaryDirectory() as tmp:
        app, run = loaded_app(tmp)
        assert str(Path(run).resolve()) in ui_preferences.recent_runs()
        assert len(app.recent_box.winfo_children()) == 1
        finish(app)


def test_design_tokens_contrast_and_svg_icons():
    pairs = [
        (ui_theme.INK, ui_theme.SURFACE), ("#FFFFFF", ui_theme.INK),
        (ui_theme.TEXT_SECONDARY, ui_theme.SURFACE),
        (ui_theme.TEXT_TERTIARY, ui_theme.SURFACE),
        (ui_theme.TEXT_TERTIARY, ui_theme.SIDEBAR),
        (ui_theme.SUCCESS, ui_theme.SUCCESS_SOFT),
        (ui_theme.WARNING, ui_theme.WARNING_SOFT),
        (ui_theme.DANGER, ui_theme.DANGER_SOFT),
        (ui_theme.INFO, ui_theme.INFO_SOFT),
        (ui_theme.NEUTRAL, ui_theme.NEUTRAL_SOFT),
        (ui_theme.ACCENT, ui_theme.ACCENT_SOFT),
    ]
    for foreground, background in pairs:
        assert ui_theme.contrast(foreground, background) >= 4.5, (
            foreground, background)
    for key in ("captured", "analyzed", "degraded", "capture_error",
                "blocked", "error", "external", "resource"):
        info = ui_theme.status_style(key)
        assert info["label"] and info["glyph"]
    assert [ui_theme.status_info(s)["label"] for s in (
        "success", "error", "blocked", "external", "resource",
        "degraded", "capture_error")] == [
        "Analysée seulement", "Erreur", "Bloquée par robots",
        "Destination externe", "Ressource", "Capture dégradée",
        "Échec de capture"]
    assert ui_theme.status_info("success", True)["label"] == "Capturée"
    app = make_app()
    for name in ui_theme.ICONS:
        image = app.theme.icon(name, 16)
        assert image.width() == 16 and image.height() == 16, name
    assert app.theme.icon("map", 16) is app.theme.icon("map", 16)  # cache
    # thème ttk 'clam' (aqua ignore les couleurs)
    assert ui_theme.ttk.Style(app.root).theme_use() == "clam"
    finish(app)


def test_window_fits_minimum_size_without_overflow():
    app = make_app()
    app.root.deiconify()
    app.root.geometry("1280x800+0+0")
    app.root.update()
    assert app.root.minsize() == (1280, 800)
    for name in app.pages:
        app.navigate(name)
        app.root.update()
        main_right = app.main.winfo_rootx() + app.main.winfo_width()
        for widget in (app.page_title, app.start_button, app.project_button):
            assert widget.winfo_rootx() + widget.winfo_width() <= main_right
        assert app.start_button.winfo_ismapped()
        assert app.console_button.winfo_rooty() + \
            app.console_button.winfo_height() <= \
            app.root.winfo_rooty() + app.root.winfo_height() + 1
    finish(app)


TESTS = [
    test_same_record_twice_is_one_row,
    test_approval_event_released_on_close,
    test_approval_buttons_and_exception_path,
    test_filters_and_search_combined,
    test_fatal_secret_not_displayed_and_copy_matches,
    test_map_positions_are_stable,
    test_consultation_is_read_only_and_enables_exports,
    test_consultation_errors_are_clean,
    test_web_map_export_from_ui,
    test_web_map_excel_checkbox_and_open_button,
    test_figma_prepare_shows_path_without_dialog,
    test_sitemap_panel_and_use_limit_button,
    test_continue_with_limit_refuses_then_resumes,
    test_advanced_options_reach_config,
    test_capture_error_label_and_inspector_extras,
    test_project_menu_labels_and_gating,
    test_open_project_html_opens_latest_pack_without_recreating,
    test_open_project_html_creates_then_opens_in_worker_thread,
    test_figma_link_validation_storage_and_run_directory_untouched,
    test_figma_flow_bridge_countdown_recovered_and_stopped_on_close,
    test_figma_flow_stop_button_and_error_redaction,
    test_figma_bridge_missing_or_unavailable_falls_back,
    test_open_figma_command_variants,
    test_navigation_between_all_pages_without_exception,
    test_rich_table_selection_double_click_and_category_tabs,
    test_actions_matrix_retry_resume_stop_and_invalid_start,
    test_gallery_page_open_and_follow_live,
    test_map_search_cards_and_collapse,
    test_recent_projects_and_identity,
    test_design_tokens_contrast_and_svg_icons,
    test_window_fits_minimum_size_without_overflow,
]


if __name__ == "__main__":
    failures = 0
    for test in TESTS:
        try:
            test()
            print(f"OK    {test.__name__}")
        except Skip as exc:
            print(f"SKIP  {test.__name__} : {exc}")
        except Exception as exc:  # noqa: BLE001
            failures += 1
            import traceback
            traceback.print_exc()
            print(f"FAIL  {test.__name__} : {exc!r}")
    sys.exit(1 if failures else 0)



def _within(widget):
    widget.update_idletasks()
    box = widget.bbox("all")
    assert box is not None
    w, h = widget.winfo_reqwidth(), widget.winfo_reqheight()
    assert box[0] >= 0 and box[1] >= 0, box
    assert box[2] <= w - 1 and box[3] <= h - 1, (box, w, h)


def test_switch_never_clipped_and_black_grey():
    import tkinter as tk
    app = make_app()
    var = tk.BooleanVar(master=app.root, value=False)
    sw = ui_theme.Switch(app.root, var)
    assert (sw.ON, sw.OFF) == (ui_theme.INK, "#E9E9EA")
    sw.pack()
    for value in (False, True):
        for focus in (False, True):
            sw.FRAME_MS = 0
            var.set(value)
            sw._anim_from = None
            sw._focus = focus
            sw._sync()
            sw.update()
            _within(sw)
    finish(app)


def test_thin_scrollbars_api_and_hiding():
    import tkinter as tk
    app = make_app()
    calls = []
    text = tk.Text(app.root, height=5)
    bar = ui_theme.ThinScrollbar(app.root, command=lambda *a: calls.append(a))
    bar.pack(side="right", fill="y")
    text.pack()
    app.root.update()
    assert bar.winfo_reqwidth() == 10
    bar.set(0, 1)
    assert bar.hidden and not bar.find_all()
    bar.set(0.0, 0.25)
    assert bar.find_all() and not bar.hidden
    bar.set(0.5, 0.75)
    bar.update()
    box = bar.bbox("all")
    assert box[0] >= 0 and box[2] <= 10
    start, end = bar._thumb()
    ev = lambda y: SimpleNamespace(x=5, y=y, delta=0)
    bar._press(ev((start + end) / 2))
    bar._motion(ev((start + end) / 2 + 5))
    bar._release(ev(0))
    assert calls[-1][0] == "moveto"
    bar._press(ev(end + 3))
    assert calls[-1] == ("scroll", 1, "pages")
    h = ui_theme.ThinScrollbar(app.root, orient="horizontal")
    h.set(0.1, 0.4)
    h._press(SimpleNamespace(x=1, y=1, delta=0))
    # barres réelles de l'application
    bars = []
    def walk(w):
        for c in w.winfo_children():
            if isinstance(c, ui_theme.ThinScrollbar):
                bars.append(c)
            walk(c)
    walk(app.root)
    assert bars
    for b in bars:
        b.set(0, 1)
        b.set(0.2, 0.6)
    finish(app)


def test_breadcrumb_order_separators_and_clicks():
    with tempfile.TemporaryDirectory() as tmp:
        app = make_app()
        app.run_dir = None
        app.url.set("")
        for name in app.pages:
            app.navigate(name)
            app.root.update()
            title = crawler_gui.PAGE_TEXT[name][0]
            assert app.breadcrumb_items() == \
                ["⌂", "›", "Web Capture", "›", title], name
        app.destroy_window()
        app, run = loaded_app(tmp)
        for name in app.pages:
            app.navigate(name)
            app.root.update()
            title = crawler_gui.PAGE_TEXT[name][0]
            items = app.breadcrumb_items()
            assert items == ["⌂", "›", "Web Capture", "›", "example.com",
                             "›", title], items
            assert items.count("›") == len(items) // 2
        for target in ("⌂", "Web Capture", "example.com"):
            app.navigate("history")
            links = {"⌂": app.crumb_home,
                     "Web Capture": [c for c in app.crumb_bar.pack_slaves()
                                     if getattr(c, "_crumb_name", "") == "app"][0],
                     "example.com": app.crumb_domain}
            # (un événement souris réel exige une fenêtre affichée)
            assert links[target].bind("<Button-1>")
            links[target]._crumb_command()
            app.root.update()
            assert app.page == ("map" if target == "example.com"
                                else "configure"), target
        assert str(app.crumb_home.cget("cursor")) == "pointinghand"
        app.destroy_window()


# ---------------------------------------------------------------------------
# Cartographie : cartes, zoom, infobulles, clic URL, plein écran, disposition
# ---------------------------------------------------------------------------
LONG_TITLE = ("Getting started with the developer portal and every public "
              "API reference available for partners worldwide ") * 4
LONG_PATH = "apis/" + "segment-" * 40 + "index?version=0.9"


def long_map_app(count=4, deep=0):
    app = make_app()
    root_record = record("r")
    root_record["url"] = root_record["requested_url"] = "https://example.com/"
    root_record["parent"] = None
    records = [root_record]
    for k in range(count):
        item = record(f"{LONG_PATH}{k}")
        item["title"] = f"{LONG_TITLE} {k}"
        item["parent"] = "https://example.com/"
        records.append(item)
    for k in range(deep):                  # petits-enfants : un vrai bloc
        item = record(f"sub{k}", depth=2)
        item["parent"] = records[1]["url"]
        records.append(item)
    graph = build_site_map(app.run_dir, records)
    app.handle({"kind": "graph", "graph": graph})
    app.navigate("map")
    app.root.update()
    app.map.relayout(animate=False)
    return app, records


def show_card(app, nid, zoom):
    """Dessine à ``zoom`` en mettant la carte ``nid`` en haut à gauche."""
    m = app.map
    m.fit_pending = False
    m.zoom = zoom
    x, y = m.positions[nid]
    m.ox, m.oy = 20 - x * zoom, 20 - y * zoom
    m.draw()
    return m.card_items[nid]


def union(canvas, ids):
    boxes = [canvas.bbox(i) for i in ids]
    return (min(b[0] for b in boxes), min(b[1] for b in boxes),
            max(b[2] for b in boxes), max(b[3] for b in boxes))


def inside(inner, outer, tol=0.5):
    return (inner[0] >= outer[0] - tol and inner[1] >= outer[1] - tol
            and inner[2] <= outer[2] + tol and inner[3] <= outer[3] + tol)


def test_map_card_zones_never_overlap_nor_overflow():
    app, records = long_map_app()
    m = app.map
    nid = records[1]["url"]
    sizes = {}
    for zoom in (0.5, 1.0, 2.0):
        items = show_card(app, nid, zoom)
        canvas = m.canvas
        assert 1 <= len(items["title"]) <= 2 and 1 <= len(items["url"]) <= 2
        title_box = union(canvas, items["title"])
        url_box = union(canvas, items["url"])
        assert title_box[3] <= url_box[1] + 0.5, (zoom, title_box, url_box)
        for ids in (items["title"], items["url"], items["text"]):
            for item in ids:
                assert inside(canvas.bbox(item), items["rect"]), (
                    zoom, canvas.itemcget(item, "text"))
        for ids in (items["title"], items["url"]):
            assert canvas.itemcget(ids[-1], "text").endswith("…"), zoom
        preview = items["preview"]
        assert inside(preview, items["rect"])
        assert preview[1] >= url_box[3]            # l'aperçu est sous l'URL
        sizes[zoom] = m.text_px(m.TITLE_PX)
        share = (preview[3] - preview[1]) / (items["rect"][3] - items["rect"][1])
        if zoom == 1.0:
            assert 0.45 <= share <= 0.65, share    # aperçu nettement plus haut
            assert len(items["title"]) == 2 == len(items["url"])
    assert 9 <= sizes[0.5] <= sizes[1.0] <= sizes[2.0] <= 15
    assert sizes[2.0] < 2 * sizes[1.0]
    assert sizes[1.0] == 13
    assert m.text_px(m.URL_PX) == 11 or m.zoom != 1.0
    finish(app)


def test_map_far_view_hides_text_but_keeps_preview():
    app, records = long_map_app()
    items = show_card(app, records[1]["url"], 0.3)
    assert not items["title"] and not items["url"] and not items["text"]
    assert items["preview"] and inside(items["preview"], items["rect"])
    assert not app.map.zones
    finish(app)


def test_map_fonts_and_wraps_are_cached():
    app, records = long_map_app()
    m = app.map
    assert m.font(13, "bold") is m.font(13, "bold")
    show_card(app, records[1]["url"], 1.0)
    cached = len(m.wraps)
    m.draw()
    assert len(m.wraps) == cached
    finish(app)


def test_wrap_lines_respects_width_and_ellipsis():
    app = make_app()
    font = app.theme.small
    lines = ui_theme.wrap_lines(font, LONG_TITLE, 120, 2)
    assert len(lines) == 2 and lines[-1].endswith("…")
    assert all(font.measure(line) <= 120 for line in lines)
    url = "developer.orange.com/" + "a" * 90
    lines = ui_theme.wrap_lines(font, url, 120, 2, by_chars=True)
    assert len(lines) == 2 and lines[1].endswith("…")
    assert all(font.measure(line) <= 120 for line in lines)
    assert ui_theme.wrap_lines(font, "Court", 120, 2) == ["Court"]
    assert ui_theme.wrap_lines(font, "", 120, 2) == []
    finish(app)


def test_map_tooltips_show_full_text_and_pointer_cursor():
    app, records = long_map_app()
    m = app.map
    nid = records[1]["url"]
    show_card(app, nid, 1.0)
    zones = {kind: box for *box, kind, n in m.zones if n == nid}
    tx, ty = [(b[0] + b[2]) / 2 for b in (zones["title"],)][0], \
        (zones["title"][1] + zones["title"][3]) / 2
    shown = m.hover_at(tx, ty, immediate=True)
    assert shown == records[1]["title"] == m.tip.text
    assert m.tip.visible
    ux, uy = (zones["url"][0] + zones["url"][2]) / 2, \
        (zones["url"][1] + zones["url"][3]) / 2
    shown = m.hover_at(ux, uy, immediate=True)
    assert shown == nid == m.tip.text
    assert str(m.canvas.cget("cursor")) == "pointinghand"
    m.zoom_by(1.1)                                 # le zoom ferme l'infobulle
    assert m.tip.text == "" and not m.tip.visible
    m.hover_at(ux, uy)                             # différée de ~400 ms
    assert m.tip_job is not None and not m.tip.visible
    m.hover_at(-5, -5)                             # sortie : annulée
    assert m.tip_job is None and str(m.canvas.cget("cursor")) == ""
    finish(app)


def test_map_url_click_opens_only_safe_http_urls():
    app, records = long_map_app()
    m = app.map
    nid = records[1]["url"]
    show_card(app, nid, 1.0)

    def click(kind, target=nid):
        box = [b for *b, k, n in m.zones if k == kind and n == target][0]
        event = SimpleNamespace(x=(box[0] + box[2]) / 2,
                                y=(box[1] + box[3]) / 2)
        m.on_press(event)
        m.on_release(event)

    with mock.patch.object(crawler_gui.webbrowser, "open") as opened:
        click("url")
        opened.assert_called_once_with(nid)
        assert m.selected is None                  # le clic URL ne sélectionne pas
        opened.reset_mock()
        m.nodes[nid]["url"] = "https://example.com/p?token=[MASQUÉ]"
        m.texts.pop(nid)
        m.draw()
        click("url")
        opened.assert_not_called()
        assert m.tip.text == "URL partiellement masquée"
        m.nodes[nid]["url"] = "ftp://example.com/file"
        m.texts.pop(nid)
        m.draw()
        click("url")
        opened.assert_not_called()
        # clic ailleurs sur la carte : sélection
        x1, y1, x2, y2 = m.card_items[nid]["preview"]
        # (coin de l'aperçu : le centre porte le bouton « Retenter »)
        event = SimpleNamespace(x=x1 + 3, y=y1 + 3)
        m.on_press(event)
        m.on_release(event)
        assert m.selected == nid
        opened.assert_not_called()
    finish(app)


def pack_snapshot(app):
    page = app.pages["map"]
    return {parent: [(w, w.pack_info()) for w in parent.pack_slaves()]
            for parent in (app.main, app.body_row, page, app.shell)}


def test_map_fullscreen_hides_chrome_and_restores_layout():
    app, _records = long_map_app()
    before = pack_snapshot(app)
    chrome = [w for w in app.main.pack_slaves() if w is not app.body_row]
    stats = [w for w in app.pages["map"].pack_slaves()
             if w is not app.map.frame.master.master]
    assert chrome and stats and app.inspector.frame.winfo_manager() == "pack"
    app.map.fs_button.invoke()
    assert app.map_fullscreen and app.map.fullscreen
    for widget in chrome + stats + [app.inspector.frame]:
        assert widget.winfo_manager() == "", widget
    assert app.body_row.winfo_manager() == "pack"
    assert app.map.frame.winfo_manager() == "pack"
    assert app.shell.pack_slaves() == [w for w, _ in before[app.shell]]
    app.root.update()
    app.map.fs_button.invoke()                     # bouton : bascule retour
    assert not app.map_fullscreen and not app.map.fullscreen
    assert pack_snapshot(app) == before
    app.toggle_map_fullscreen()                    # raccourci
    assert app.map_fullscreen
    app.root.event_generate("<Escape>")
    app.root.update()
    if app.map_fullscreen:                         # fenêtre sans focus clavier
        app.exit_map_fullscreen()
    assert not app.map_fullscreen
    assert pack_snapshot(app) == before
    app.toggle_map_fullscreen()
    app.navigate("history")                        # changer de page sort
    assert not app.map_fullscreen
    assert app.main.pack_slaves() == [w for w, _ in before[app.main]]
    app.navigate("history")
    app.toggle_map_fullscreen()                    # inactif hors Cartographie
    assert not app.map_fullscreen
    finish(app)


def test_map_layout_modes_and_settings():
    app, _records = long_map_app(count=30, deep=6)
    m = app.map
    assert m.mode == "clusters" and m.layout.blocks
    cards = {n: p for n, p in m.positions.items()}
    assert set(cards) == set(m.nodes)
    m.set_layout(L=3, H=4)
    assert (m.L, m.H) == (3, 4)
    deadline = time.time() + 2
    while m.anim and time.time() < deadline:
        app.root.update()
        time.sleep(0.02)
    assert m.positions == m.targets and len(set(m.positions.values())) == 37
    m.set_layout(mode="tree", L=0, H=0)
    assert m.mode == "tree" and not m.layout.blocks
    m.draw()
    assert m.canvas.find_all()
    finish(app)


def test_map_live_updates_are_debounced_and_keep_the_view():
    app, records = long_map_app(count=6)
    m = app.map
    first = dict(m.positions)
    more = records + [dict(record(f"live{k}"), parent="https://example.com/")
                      for k in range(5)]
    app.handle({"kind": "graph", "graph": build_site_map(app.run_dir, more)})
    assert m.layout_job is not None                # recalcul différé
    assert all(m.positions[n] == p for n, p in first.items())
    # vue conservée : le point d'ancrage ne bouge pas à l'écran
    m.fit_pending = False
    m.zoom, m.ox, m.oy = 0.8, 30.0, 30.0
    w, h = m.size()
    cx, cy = (w / 2 - m.ox) / m.zoom, (h / 2 - m.oy) / m.zoom
    anchor = min(first, key=lambda n: (first[n][0] + 120 - cx) ** 2
                 + (first[n][1] + 135 - cy) ** 2)
    screen = lambda: (m.positions[anchor][0] * m.zoom + m.ox,  # noqa: E731
                      m.positions[anchor][1] * m.zoom + m.oy)
    app.root.after_cancel(m.layout_job)
    m.layout_job = None
    before = screen()
    m.relayout(animate=True)
    deadline = time.time() + 2
    while time.time() < deadline:
        now = screen()
        assert abs(now[0] - before[0]) < 1.5 and abs(now[1] - before[1]) < 1.5
        if not m.anim:
            break
        app.root.update()
        time.sleep(0.02)
    assert not m.anim and set(m.positions) == set(m.nodes)
    assert m.positions == m.targets
    finish(app)


def test_render_thumbnail_crops_top_with_rounded_corners():
    from PIL import Image as PILImage
    tmp = Path(tempfile.mkdtemp(prefix="wc_thumb_"))
    source = PILImage.new("RGB", (400, 1600), (0, 0, 255))
    source.paste((255, 0, 0), (0, 0, 400, 300))
    path = tmp / "page.png"
    source.save(path)
    cache = {}
    image = crawler_gui.render_thumbnail(path, (216, 152), cache)
    assert image.size == (216, 152)
    assert image.getpixel((108, 140))[0] > 200 > image.getpixel((108, 140))[2]
    assert image.getpixel((0, 0)) == (0xF5, 0xF5, 0xF5)   # coin arrondi
    assert image.getpixel((108, 2))[0] > 200
    other = crawler_gui.render_thumbnail(path, (432, 300), cache)
    assert other.size == (432, 300) and len(cache) == 1
    for k in range(crawler_gui.THUMB_SOURCE_CACHE + 5):
        crawler_gui.render_thumbnail(path.with_name("page.png"), (64, 48),
                                     cache)
        cache[f"extra{k}"] = image
        while len(cache) > crawler_gui.THUMB_SOURCE_CACHE:
            cache.pop(next(iter(cache)))
    assert len(cache) <= crawler_gui.THUMB_SOURCE_CACHE


def test_map_thumbnail_cache_is_bounded():
    app, records = long_map_app()
    m = app.map
    m.THUMB_COUNT = 5
    for k in range(20):
        m.add_thumb((f"n{k}", 64, 48), Image.new("RGB", (64, 48), "white"))
    assert len(m.thumbs) == 5
    assert m.thumb_pixels == 5 * 64 * 48
    assert m.thumb_size(216, 151) == (216, 144)
    finish(app)


# --------------------------------------------------- Retenter la capture

def finish_quiet(app):
    """Ferme sans minuterie de redessin résiduelle (bruit Tcl au démontage)."""
    app.map.schedule = lambda *a, **k: None
    app.history.refresh = lambda: None
    for job in app.root.tk.splitlist(app.root.tk.call("after", "info")):
        if "draw" in str(app.root.tk.call("after", "info", job)):
            app.root.after_cancel(job)
    finish(app)


def capture_map_app():
    """Carte + liste avec pages : analysée seule, 404, 503, capturée, robots."""
    from crawl_state import Stats  # noqa: F401  (utilisé par les faux moteurs)
    app = make_app()
    root_record = record("r")
    root_record["url"] = root_record["requested_url"] = "https://example.com/"
    root_record["parent"] = None
    root_record["screenshot"] = "shots/root.png"
    records = [
        root_record,
        record("snap"),
        record("gone", "error", "Catégorie : http_404\nHTTP 404 Not Found"),
        record("flaky", "error", "Catégorie : http_5xx\nHTTP 503"),
        record("shot", screenshot="shots/shot.png"),
        record("rob", "blocked", "Catégorie : robots\nrobots.txt interdit"),
    ]
    for item in records:
        app.handle({"kind": "record", "record": item})
    app.handle({"kind": "graph",
                "graph": build_site_map(app.run_dir, records)})
    app.flush_ui()
    app.navigate("map")
    app.root.update()
    app.map.relayout(animate=False)
    app.remember = lambda **_: None
    app.parse_config = lambda argv: SimpleNamespace(
        argv=argv, robots="respect", url="https://example.com/",
        output_dir=app.run_dir, retries=2, max_pages=50,
        capture_http_errors=False, use_sitemap=True, resume=True)
    return app, {r["url"].rsplit("/", 1)[-1] or "r": r for r in records}


def card_zone(app, nid, kind="retry"):
    show_card(app, nid, 1.0)
    return [b for *b, k, n in app.map.zones if k == kind and n == nid]


def click_card_button(app, nid):
    box = card_zone(app, nid)[0]
    event = SimpleNamespace(x=(box[0] + box[2]) / 2, y=(box[1] + box[3]) / 2)
    app.map.on_press(event)
    app.map.on_release(event)


def fake_workflow(calls, hold=None, emit_records=()):
    from crawl_state import Stats

    async def fake(config, emit=None, stop=None, **kwargs):
        calls.append(dict(kwargs, _keys=set(kwargs)))
        if hold is not None:
            while not hold.is_set():
                import asyncio
                await asyncio.sleep(0.01)
        for item in emit_records:
            emit({"kind": "record", "record": item})
        return Stats()
    return fake


def test_retry_button_present_absent_disabled_for_card_and_row():
    app, recs = capture_map_app()
    index = {r["title"]: i for i, r in enumerate(app.records)}
    expected = {"snap": "enabled", "gone": "disabled", "flaky": "enabled",
                "shot": None, "rob": None}
    for name, state_ in expected.items():
        item = recs[name]
        action = app.row_capture_action(str(index[f"Page {name}"]))
        assert (action["state"] if action else None) == state_, name
        zones = card_zone(app, item["url"])
        assert bool(zones) == (state_ is not None), name
    gone = app.row_capture_action(str(index["Page gone"]))
    assert "404" in gone["tip"] and "même résultat" in gone["tip"]
    # carte : survol = raison / « Retenter la capture »
    nid = recs["snap"]["url"]
    box = card_zone(app, nid)[0]
    assert app.map.hover_at(
        (box[0] + box[2]) / 2, (box[1] + box[3]) / 2, immediate=True
    ) == "Retenter la capture"
    box = card_zone(app, recs["gone"]["url"])[0]
    assert "404" in app.map.hover_at(
        (box[0] + box[2]) / 2, (box[1] + box[3]) / 2, immediate=True)
    # placeholder « Aucune capture » dessiné
    show_card(app, nid, 1.0)
    texts = [app.map.canvas.itemcget(i, "text")
             for i in app.map.canvas.find_all()
             if app.map.canvas.type(i) == "text"]
    assert "Aucune capture" in texts
    # opération globale : désactivé, infobulle dédiée
    app.operation = "crawl"
    app.set_busy(True)
    action = app.row_capture_action(str(index["Page snap"]))
    assert action["state"] == "disabled"
    assert action["tip"] == "Une opération est en cours"
    assert app.request_capture(nid) is False and not app.capture_queue
    # la liste dessine l'icône sans exception
    app.history.refresh()
    app.root.update()
    finish_quiet(app)


def test_retry_click_calls_workflow_with_only_capture_only_urls():
    app, recs = capture_map_app()
    calls = []
    url = recs["snap"]["url"]
    with mock.patch.object(crawler_gui, "run_workflow",
                           fake_workflow(calls)):
        click_card_button(app, url)
        assert app.map.selected is None          # pas de sélection en plus
        assert app.capture_queue == [url] and calls == []
        assert app.capture_action(recs["snap"])["state"] == "queued"
        app.flush_capture_queue()
        assert app.operation == "capture" and app.busy
        assert app.capture_action(recs["snap"])["state"] == "running"
        pump(app, lambda: not app.busy)
    assert len(calls) == 1
    assert calls[0]["capture_only_urls"] == [url]
    assert calls[0]["_keys"] == {"capture_only_urls"}
    finish_quiet(app)


def test_retry_two_clicks_queue_and_follow_up_operation():
    app, recs = capture_map_app()
    calls = []
    hold = threading.Event()
    first, second = recs["snap"]["url"], recs["flaky"]["url"]
    with mock.patch.object(crawler_gui, "run_workflow",
                           fake_workflow(calls, hold=hold)):
        click_card_button(app, first)                 # carte
        index = [i for i, r in enumerate(app.records)
                 if r["url"] == second][0]
        app.history.on_retry(str(index))              # ligne
        app.flush_capture_queue()
        pump(app, lambda: len(calls) == 1)
        assert calls[0]["capture_only_urls"] == [first, second]
        # troisième clic pendant l'opération : opération suivante
        app.records[app.key_index[recs["gone"]["url"]]].update(
            status="error", error="Catégorie : timeout\nx")
        third = recs["gone"]["url"]
        click_card_button(app, third)
        assert app.capture_queue == [third] and len(calls) == 1
        hold.set()
        pump(app, lambda: len(calls) == 2 and not app.busy)
        assert calls[1]["capture_only_urls"] == [third]
    finish_quiet(app)


def test_retry_in_read_only_asks_confirmation_then_resumes():
    app, recs = capture_map_app()
    calls = []
    url = recs["snap"]["url"]
    app.set_readonly(True)
    with mock.patch.object(crawler_gui, "run_workflow",
                           fake_workflow(calls)):
        click_card_button(app, url)
        assert app.capture_confirm_frame in app.banner_visible
        assert calls == [] and app.readonly
        texts = [w.cget("text") for w in
                 app.capture_confirm_frame.winfo_children()
                 if isinstance(w, tk.Label)]
        assert any("Passer en mode reprise" in t for t in texts)
        app.answer_capture_confirm(False)               # non : rien
        assert calls == [] and app.readonly and not app.capture_queue
        assert app.capture_confirm_frame not in app.banner_visible
        click_card_button(app, url)
        app.answer_capture_confirm(True)                # oui : reprise
        pump(app, lambda: calls and not app.busy)
    assert calls[0]["capture_only_urls"] == [url]
    assert not app.readonly
    finish_quiet(app)


def test_retry_finished_shows_preview_or_sanitised_error():
    app, recs = capture_map_app()
    calls = []
    ok_url, bad_url = recs["snap"]["url"], recs["flaky"]["url"]
    done = dict(recs["snap"], screenshot="shots/snap.png",
                thumbnail="shots/snap.png")
    bad = dict(recs["flaky"], status="capture_error",
               error="Catégorie : timeout\nCookie: sessionid=FAKE_123")
    with mock.patch.object(crawler_gui, "run_workflow",
                           fake_workflow(calls, emit_records=[done, bad])):
        app.capture_queue.extend([ok_url, bad_url])
        app.flush_capture_queue()
        pump(app, lambda: calls and not app.busy)
    # succès : le bouton disparaît, l'aperçu est demandé à la place
    record_ok = app.record_for(ok_url)
    assert record_ok["screenshot"] and app.capture_action(record_ok) is None
    assert not card_zone(app, ok_url)
    assert ok_url not in app.capture_errors
    # échec : erreur assainie sur la carte et dans la console
    message = app.capture_errors[bad_url]
    assert "FAKE_123" not in message and "timeout" in message
    assert "FAKE_123" not in app.logs.get("1.0", "end")
    assert "Capture de" in app.logs.get("1.0", "end")
    zones = card_zone(app, bad_url)               # relance possible
    assert zones
    texts = [app.map.canvas.itemcget(i, "text")
             for i in app.map.canvas.find_all()
             if app.map.canvas.type(i) == "text"]
    assert "Échec de la capture" in texts
    assert any("Catégorie" in t for t in texts)
    finish_quiet(app)


def test_targeted_capture_keeps_export_results_marked_stale():
    """Après une capture ciblée, les packs créés restent affichés (à refaire),
    au lieu de « Aucun pack créé »."""
    import crawler_gui
    try:
        root = crawler_gui.tk.Tk()
    except crawler_gui.tk.TclError as exc:
        import unittest
        raise unittest.SkipTest(f"Affichage indisponible : {exc}")
    root.withdraw()
    try:
        app = crawler_gui.CrawlerApp(root, lambda argv: None)
        app.web_report.configure(text="Pack : 12 pages, 1,1 Mo")
        app.web_open_button.configure(state="normal")
        app.figma_info.configure(text="Aucun paquet préparé pour l’instant.")
        app.mark_exports_stale()
        app.mark_exports_stale()  # idempotent
        text = str(app.web_report.cget("text"))
        assert text.startswith("Pack : 12 pages")
        assert text.count(app.STALE_NOTE) == 1
        assert str(app.web_open_button.cget("state")) == "normal"
        assert app.STALE_NOTE not in str(app.figma_info.cget("text"))
    finally:
        root.destroy()


# ------------------------------------------- Barre latérale en rail d'icônes

def _under(widget, ancestor):
    while widget is not None:
        if widget is ancestor:
            return True
        widget = widget.master
    return False


def _packed(widget, ancestor):
    """Widget géré par un gestionnaire de géométrie jusqu'à ``ancestor``."""
    while widget is not None and widget is not ancestor:
        if not widget.winfo_manager():
            return False
        widget = widget.master
    return widget is ancestor


def _descendants(widget):
    for child in widget.winfo_children():
        yield child
        yield from _descendants(child)


def _rail_icons(app):
    return [app.side_logo, app.side_toggle, *app.nav_buttons.values(),
            app.open_button, app.doc_button, app.project_chip,
            *[c for c in _descendants(app.recent_box)
              if isinstance(c, tk.Canvas)]]


def _margins(app, widget):
    side = app.sidebar
    left = widget.winfo_rootx() - side.winfo_rootx()
    right = side.winfo_rootx() + side.winfo_width() - (
        widget.winfo_rootx() + widget.winfo_width())
    return left, right


def _sidebar_app():
    app = make_app()
    app.recent_paths = lambda: [str(app.run_dir)]
    app.refresh_recent()
    app.root.deiconify()
    app.root.geometry("1280x800+0+0")
    app.root.update()
    return app


def test_sidebar_collapses_to_centered_icon_rail():
    app = _sidebar_app()
    assert app.sidebar.winfo_width() == crawler_gui.SIDEBAR_WIDTH
    app.toggle_sidebar()
    app.root.update()
    assert app.sidebar_collapsed
    width = app.sidebar.winfo_width()
    assert abs(width - 64) <= 2, width
    icons = _rail_icons(app)
    assert len(icons) >= 11          # logo, repli, 6 entrées, ouvrir, aide…
    for widget in icons:
        assert widget.winfo_width() >= 20, widget
        left, right = _margins(app, widget)
        assert abs(left - right) <= 1, (widget, left, right)
    for item in (*app.nav_buttons.values(), app.open_button,
                 app.doc_button):
        assert item.compact
        center = item.winfo_width() / 2
        images = [i for i in item.find_all() if item.type(i) == "image"]
        assert len(images) == 1
        assert abs(item.coords(images[0])[0] - center) <= 1
        assert not [i for i in item.find_all() if item.type(i) == "text"]
    # aucun libellé texte visible dans la barre
    for widget in _descendants(app.sidebar):
        if isinstance(widget, tk.Label) and _packed(widget, app.sidebar):
            raise AssertionError(f"libellé visible : {widget.cget('text')}")
    assert not _packed(app.brand_title, app.sidebar)
    assert not _packed(app.version_pill, app.sidebar)
    assert not _packed(app.project_menu_button, app.sidebar)
    finish(app)


def test_sidebar_rail_tooltips_and_navigation_clicks():
    app = _sidebar_app()
    app.toggle_sidebar()
    app.root.update()
    labels = {"configure": "Configurer", "map": "Cartographie",
              "history": "Pages", "diagnostics": "Diagnostics",
              "gallery": "Galerie", "export": "Exporter"}
    for key, text in labels.items():
        item = app.nav_buttons[key]
        assert ui_theme.tooltip_text(item) == text
        item.event_generate("<Button-1>", x=5, y=5)
        app.root.update()
        assert app.page == key, key
        assert item.active
    assert ui_theme.tooltip_text(app.open_button) == "Ouvrir une exploration…"
    assert ui_theme.tooltip_text(app.doc_button) == "Documentation"
    assert ui_theme.tooltip_text(app.side_toggle) == \
        "Déplier la barre latérale"
    chips = [c for c in _descendants(app.recent_box)
             if isinstance(c, tk.Canvas)]
    assert chips and ui_theme.tooltip_text(chips[0])
    assert ui_theme.tooltip_text(app.project_chip)
    # l'infobulle s'affiche réellement
    ui_theme.attach_tooltip  # API publique
    app.side_tip.show(ui_theme.tooltip_text(app.nav_buttons["map"]), 10, 10)
    assert app.side_tip.visible and app.side_tip.text == "Cartographie"
    app.side_tip.hide()
    # plus d'infobulle superflue en mode complet
    app.toggle_sidebar()
    assert ui_theme.tooltip_text(app.nav_buttons["map"]) == ""
    assert ui_theme.tooltip_text(app.side_toggle) == \
        "Replier la barre latérale"
    finish(app)


def test_sidebar_rail_status_badges_are_dots():
    app = _sidebar_app()
    app.toggle_sidebar()
    app.root.update()
    app.operation, app.busy = "crawl", True
    app.refresh_chrome()
    app.record_count = None
    app.nav_buttons["diagnostics"].set_badge("3", "pill")
    app.root.update()
    for key in ("map", "diagnostics"):
        item = app.nav_buttons[key]
        kinds = [item.type(i) for i in item.find_all()]
        assert "oval" in kinds and "text" not in kinds, key
    assert app.nav_buttons["map"].badge == ("En cours", "live")
    app.busy = False
    finish(app)


def test_sidebar_round_trip_restores_full_state():
    app = _sidebar_app()

    def snapshot():
        widgets = [app.brand_title, app.version_pill, app.side_toggle,
                   app.side_logo, app.project_menu_button, app.card_texts,
                   app.project_chip, *app.nav_buttons.values(),
                   app.open_button, app.doc_button,
                   *[b for b in app.section_boxes],
                   *[b._label for b in app.section_boxes]]
        return [(w.winfo_manager(), w.pack_info() and {
            k: v for k, v in w.pack_info().items() if k != "in"
        }) if w.winfo_manager() else None for w in widgets], [
            w.winfo_width() for w in widgets]

    before = snapshot()
    texts = [b._label.cget("text") for b in app.section_boxes]
    app.toggle_sidebar()
    app.root.update()
    assert all(not _packed(b._label, app.sidebar) for b in app.section_boxes)
    assert all(b._rule.winfo_manager() for b in app.section_boxes)
    app.toggle_sidebar()
    app.root.update()
    assert not app.sidebar_collapsed
    assert app.sidebar.winfo_width() == crawler_gui.SIDEBAR_WIDTH
    assert snapshot() == before
    assert [b._label.cget("text") for b in app.section_boxes] == texts
    assert not any(b._rule.winfo_manager() for b in app.section_boxes)
    for item in (*app.nav_buttons.values(), app.open_button):
        assert not item.compact
        assert [item.itemcget(i, "text") for i in item.find_all()
                if item.type(i) == "text"]
    finish(app)


def test_sidebar_state_is_persisted_and_restored_at_launch():
    app = _sidebar_app()
    app.toggle_sidebar()
    assert json.loads(PREFS_FILE.read_text("utf-8"))[
        "sidebar_collapsed"] is True
    assert ui_preferences.sidebar_collapsed() is True
    finish(app)
    try:
        root = tk.Tk()
    except tk.TclError as exc:
        raise Skip(str(exc)) from exc
    root.withdraw()
    app = crawler_gui.CrawlerApp(root, lambda argv: None)   # préférences réelles
    root.deiconify()
    root.geometry("1280x800+0+0")
    app.root.update()
    assert app.sidebar_collapsed
    assert abs(app.sidebar.winfo_width() - 64) <= 2
    app.toggle_sidebar()
    assert ui_preferences.sidebar_collapsed() is False
    # clé additive : valeur invalide ou absente = faux, autres clés intactes
    PREFS_FILE.write_text(json.dumps({"schema": 1, "sidebar_collapsed": "x",
                                      "extra": 1}), "utf-8")
    assert ui_preferences.load_preferences()["sidebar_collapsed"] is False
    ui_preferences.remember_sidebar_collapsed(True)
    saved = json.loads(PREFS_FILE.read_text("utf-8"))
    assert saved["sidebar_collapsed"] is True and saved["extra"] == 1
    finish(app)
    PREFS_FILE.unlink(missing_ok=True)


# ----------------------------- Retenter la capture depuis l'inspecteur

def _select_page(app, url):
    app.select_node(url)
    app.root.update()


def test_inspector_retry_button_present_absent_disabled():
    app, recs = capture_map_app()
    inspector = app.inspector
    _select_page(app, recs["snap"]["url"])
    assert inspector.retry_row.winfo_manager()
    assert state(inspector.retry_button) == "normal"
    assert inspector.retry_button.cget("text") == "Retenter la capture"
    assert "Aperçu indisponible." in app.preview.cget("text")
    _select_page(app, recs["shot"]["url"])
    assert not inspector.retry_row.winfo_manager()
    _select_page(app, recs["rob"]["url"])
    assert not inspector.retry_row.winfo_manager()
    _select_page(app, recs["gone"]["url"])
    assert inspector.retry_row.winfo_manager()
    assert state(inspector.retry_button) == "disabled"
    assert "404" in inspector.retry_hint.cget("text")
    app.operation = "crawl"
    app.set_busy(True)
    _select_page(app, recs["snap"]["url"])
    assert state(inspector.retry_button) == "disabled"
    assert "opération" in inspector.retry_hint.cget("text")
    finish_quiet(app)


def test_inspector_retry_click_runs_targeted_capture_and_swaps_preview():
    app, recs = capture_map_app()
    url = recs["snap"]["url"]
    shots = app.run_dir / "shots"
    shots.mkdir()
    Image.new("RGB", (320, 200), "#336699").save(shots / "snap.png")
    done = dict(recs["snap"], screenshot="shots/snap.png",
                thumbnail="shots/snap.png")
    calls = []
    hold = threading.Event()
    _select_page(app, url)
    with mock.patch.object(crawler_gui, "run_workflow", fake_workflow(
            calls, hold=hold, emit_records=[done])):
        app.inspector.retry_button.invoke()
        assert app.capture_queue == [url]
        assert app.preview.cget("text") == "En file…"
        app.flush_capture_queue()
        pump(app, lambda: len(calls) == 1)
        assert app.preview.cget("text") == "Capture…"
        assert state(app.inspector.retry_button) == "disabled"
        hold.set()
        pump(app, lambda: not app.busy and str(app.preview.cget("image")))
    assert calls[0]["capture_only_urls"] == [url]
    assert str(app.preview.cget("image"))
    assert app.preview.cget("text") == ""
    assert not app.inspector.retry_row.winfo_manager()
    assert app.map.nodes[url]["screenshot"] == "shots/snap.png"
    finish_quiet(app)


def test_inspector_retry_failure_shows_sanitised_error_and_keeps_button():
    app, recs = capture_map_app()
    url = recs["flaky"]["url"]
    bad = dict(recs["flaky"], status="capture_error",
               error="Catégorie : timeout\nCookie: sessionid=FAKE_123")
    calls = []
    _select_page(app, url)
    with mock.patch.object(crawler_gui, "run_workflow", fake_workflow(
            calls, emit_records=[bad])):
        app.inspector.retry_button.invoke()
        app.flush_capture_queue()
        pump(app, lambda: calls and not app.busy)
    text = app.preview.cget("text")
    assert "Aperçu indisponible." in text and "timeout" in text
    assert "FAKE_123" not in text
    assert not str(app.preview.cget("image"))
    assert app.inspector.retry_row.winfo_manager()
    assert state(app.inspector.retry_button) == "normal"
    finish_quiet(app)
