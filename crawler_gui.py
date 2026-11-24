"""Interface Web Capture : cartographie en direct, diagnostics et export Figma."""

from __future__ import annotations

import asyncio
import json
import logging
import queue
import subprocess
import sys
import threading
import time
import tkinter as tk
import webbrowser
from bisect import bisect_left
from collections import Counter, OrderedDict, defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, replace
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from tkinter import font as tkfont
from urllib.parse import urlsplit

from PIL import Image, ImageDraw, ImageTk

import map_layout
import ui_theme as ui
from crawl_assets import PageRecord, safe_path, session_directory
from crawl_diagnostics import (
    capture_retry_state,
    ERROR_STATUSES, FILTERS, PROBLEM_STATUSES, diagnostic_path,
    format_cumulative, format_error_record, matches_record, redact_text,
)
from crawl_state import SCHEMA_VERSION, read_manifest, record_key
from crawl_workflow import run_workflow
from figma_bundle import create_figma_bundle
from image_optimize import DEFAULT_QUALITY, MAX_QUALITY, MIN_QUALITY
from preview_cache import PreviewCache
from site_map import build_site_map
from ui_preferences import (
    FIGMA_URL_HELP, figma_url_for, forget_figma_url, load_preferences,
    recent_runs, remember_choices, remember_figma_url, remember_run,
    remember_sidebar_collapsed,
)
from web_map import WebMapResult, create_web_map

__all__ = [
    "CrawlerApp", "FILTERS", "PROBLEM_STATUSES", "diagnostic_path",
    "format_cumulative", "format_error_record", "launch_gui",
    "matches_record",
]

LOGGER = logging.getLogger("crawler.gui")

CARD_WIDTH, CARD_HEIGHT = map_layout.CARD_W, map_layout.CARD_H

FLUSH_MS = 100
STEPS = (
    "Configurer", "Analyser", "Valider", "Capturer", "Examiner", "Exporter",
)
APP_VERSION = "v1.0"
SIDEBAR_WIDTH = 256
RAIL_WIDTH = 64   # barre latérale repliée : icônes seules
NAV_SECTIONS = (
    ("Exploration", (
        ("configure", "sliders", "Configurer"),
        ("map", "map", "Cartographie"),
        ("history", "file", "Pages"),
        ("diagnostics", "alert", "Diagnostics"),
    )),
    ("Résultats", (
        ("gallery", "image", "Galerie"),
        ("export", "export", "Exporter"),
    )),
)
NAV = tuple(entry for _title, entries in NAV_SECTIONS for entry in entries)
PAGE_TEXT = {
    "configure": ("Configurer", "Choisissez le site à explorer et réglez "
                  "l’analyse."),
    "map": ("Cartographie", "Structure du site, découverte en direct."),
    "history": ("Pages", "Toutes les pages rencontrées et leur statut."),
    "diagnostics": ("Diagnostics", "Erreurs, blocages et détails à copier."),
    "gallery": ("Galerie", "Parcourez les captures dans le navigateur."),
    "export": ("Exporter", "Carte interactive HTML ou import dans Figma."),
}
SEARCH_PAGES = {"map": "Rechercher", "history": "Rechercher",
                "diagnostics": "Rechercher"}
CATEGORY_TABS = (
    ("Tout", "Tout"), ("Réussies", "Réussies"), ("Erreurs", "Erreurs"),
    ("Bloquées", "Bloquées"), ("Ressources", "Ressources"),
    ("Externes", "Externes"),
)
LOCAL_STATUSES = {
    "Réussies": frozenset({"success"}), "Ressources": frozenset({"resource"}),
    "Externes": frozenset({"external"}),
}
COUNT_STATUSES = {
    **LOCAL_STATUSES, "Erreurs": ERROR_STATUSES,
    "Bloquées": frozenset({"blocked"}),
}
FIGMA_APP_PATH = Path("/Applications/Figma.app")
FIGMA_HOME = "https://www.figma.com/"
BRIDGE_REFRESH_MS = 500
WEB_MAP_DEFAULT_QUALITY = 75
DOC_PATH = Path(__file__).resolve().parent / "README.md"
FIGMA_PLUGIN_MANIFEST = Path(__file__).resolve().parent / "figma_plugin" / "manifest.json"
READONLY_TEXT = "Consultation seule — aucune modification de l’exploration"
DISCOVERY_LABELS = {
    "start": "page de départ", "links": "liens", "sitemap": "sitemap",
}
PHASES = {
    "analysis": (2, "Étape 2 · Analyse du site", "pages"),
    "approval": (3, "Étape 3 · Validation des captures", "pages"),
    "captures": (4, "Étape 4 · Captures", "captures"),
}
NOTICE_COLORS = {
    "info": (ui.INFO_SOFT, ui.INFO, "ⓘ"),
    "success": (ui.SUCCESS_SOFT, ui.SUCCESS_TEXT, "✓"),
    "warning": (ui.WARNING_SOFT, ui.WARNING, "⚠"),
    "danger": (ui.DANGER_SOFT, ui.DANGER, "✕"),
}
EMPTY_MAP = (
    "Aucune carte pour l’instant",
    "Renseignez l’adresse d’un site dans Configurer puis lancez « Analyser ».\n"
    "Les pages découvertes apparaîtront ici en direct.",
)


def analysis_outcome(summary, stopped=False, limit_reached=False, html=None):
    """Libellé de l'issue de l'analyse d'après les données disponibles."""
    if stopped:
        return "Analyse interrompue"
    if html == 0 and summary.get("errors", 0):
        return "Analyse échouée"
    if limit_reached:
        return "Analyse arrêtée : limite atteinte"
    if (summary.get("errors") or summary.get("blocked")
            or summary.get("not_analyzed")):
        return "Analyse partielle"
    return "Analyse terminée"


def tally_of(record):
    status = record.get("status")
    tally = Counter()
    if status in {"success", "capture_error"}:
        tally["analyzed"] += 1
    if record.get("screenshot"):
        tally["captures"] += 1
    if status in {"error", "capture_error"}:
        tally["errors"] += 1
    for key in ("blocked", "external", "resource"):
        if status == key:
            tally[key] += 1
    return tally


def record_matches(record, query, category):
    """Filtre de l'interface : onglets locaux + filtres du diagnostic."""
    statuses = LOCAL_STATUSES.get(category)
    if statuses is None:
        return matches_record(record, query, category)
    return (record.get("status") in statuses
            and matches_record(record, query, "Tout"))


def latest_web_map(run_dir):
    """Index du pack Web_Map le plus récent (par date puis par nom)."""
    found = []
    for index in (Path(run_dir) / "exports").glob("Web_Map_*/index.html"):
        try:
            if index.is_file():
                found.append((index.stat().st_mtime_ns, index.parent.name,
                              index))
        except OSError:
            continue
    return max(found)[2].resolve() if found else None


def open_figma(url=None):
    """Ouvre Figma Desktop si présent (liste d'arguments), sinon le navigateur.

    Lève OSError/SubprocessError si l'ouverture échoue."""
    if sys.platform == "darwin" and FIGMA_APP_PATH.exists():
        command = ["open", "-a", "Figma"] + ([url] if url else [])
        subprocess.run(command, check=False, timeout=10)
    else:
        webbrowser.open(url or FIGMA_HOME)


def run_identity(path):
    """Domaine et date lisibles d'un dossier d'exploration."""
    path = Path(path)
    months = ("janv.", "févr.", "mars", "avr.", "mai", "juin", "juil.",
              "août", "sept.", "oct.", "nov.", "déc.")
    stamp = path.name.split("_", 1)[0]
    date = ""
    if len(stamp) == 8 and stamp.isdigit():
        date = f"{int(stamp[6:])} {months[int(stamp[4:6]) - 1]} {stamp[:4]}" \
            if 1 <= int(stamp[4:6]) <= 12 else ""
    return path.parent.name or str(path), date


def initials(text):
    letters = [c for c in (text or "").replace("www.", "") if c.isalnum()]
    return "".join(letters[:2]).upper() or "··"


def is_web_url(value):
    try:
        return urlsplit(value or "").scheme in {"http", "https"}
    except ValueError:
        return False


def describe_page_extras(item):
    """Texte assaini : redirections, formulaires, découverte (jamais de valeur)."""
    lines = []
    chain = item.get("redirect_chain") or []
    if chain:
        steps = []
        for step in chain:
            if not isinstance(step, dict):
                continue
            text = ui.shorten_url(redact_text(str(step.get("url") or "")), 34)
            if step.get("status"):
                text += f" ({step['status']})"
            steps.append(text)
        if steps:
            lines.append("Redirection : " + " → ".join(steps))
    forms = [f for f in item.get("forms") or [] if isinstance(f, dict)]
    if forms:
        lines.append(f"Formulaires : {len(forms)}")
        for form in forms[:5]:
            action = ui.ellipsize(redact_text(str(form.get("action") or "")), 48)
            lines.append(
                f"  {form.get('method', 'GET')} · {action or '(même page)'} · "
                f"{int(form.get('field_count') or 0)} champ(s) · mot de passe : "
                f"{'oui' if form.get('has_password') else 'non'}")
    via = [DISCOVERY_LABELS.get(v, str(v)) for v in
           item.get("discovered_via") or []]
    if via:
        lines.append("Découverte : " + ", ".join(via))
    return "\n".join(lines)


def format_size(number):
    value = float(number or 0)
    for unit in ("o", "Ko", "Mo", "Go"):
        if value < 1024 or unit == "Go":
            return (f"{int(value)} {unit}" if unit == "o"
                    else f"{value:.1f} {unit}".replace(".", ","))
        value /= 1024


class ConsultError(Exception):
    """Dossier non consultable (message déjà lisible)."""


def consult_message(exc):
    """Message utilisateur assaini pour un échec d'ouverture."""
    if isinstance(exc, ConsultError):
        return redact_text(str(exc))
    if isinstance(exc, FileNotFoundError):
        return ("Dossier ou manifest.json introuvable (déplacé ou "
                "supprimé ?).")
    if isinstance(exc, json.JSONDecodeError):
        return "manifest.json est corrompu : le JSON est illisible."
    if isinstance(exc, (ValueError, TypeError, KeyError)):
        return "Manifeste invalide : " + ui.ellipsize(
            redact_text(str(exc)), 300)
    return "Lecture impossible : " + ui.ellipsize(redact_text(str(exc)), 300)


THUMB_SOURCE_WIDTH, THUMB_SOURCE_CACHE = 720, 24


def render_thumbnail(path, size, sources=None):
    """Aperçu recadré en haut de page, proportions respectées, coins
    arrondis. À appeler hors du thread Tk. ``sources`` : cache borné (propre
    au thread appelant) des hauts de page déjà décodés."""
    width, height = size
    base = sources.get(path) if sources is not None else None
    if base is None:
        with Image.open(path) as source:
            source = source.convert("RGB")
            if source.width > THUMB_SOURCE_WIDTH:
                ratio = THUMB_SOURCE_WIDTH / source.width
                source = source.resize(
                    (THUMB_SOURCE_WIDTH, max(1, round(source.height * ratio))),
                    Image.Resampling.BILINEAR)
            base = source.crop((0, 0, source.width, min(
                source.height, round(source.width * 1.6))))
        if sources is not None:
            sources[path] = base
            while len(sources) > THUMB_SOURCE_CACHE:
                sources.pop(next(iter(sources)))
    crop = min(base.height, max(1, round(base.width * height / width)))
    image = base.crop((0, 0, base.width, crop)).resize(
        size, Image.Resampling.LANCZOS)
    radius = max(2, min(8, height // 6))
    mask = Image.new("L", (width * 3, height * 3), 0)
    ImageDraw.Draw(mask).rounded_rectangle(
        (0, 0, width * 3 - 1, height * 3 - 1), radius * 3, fill=255)
    mask = mask.resize(size, Image.Resampling.LANCZOS)
    canvas = Image.new("RGB", size, ui.SURFACE_2)
    canvas.paste(image, mask=mask)
    return canvas


class MapView:
    """Cartographie en direct sur Canvas : clusters ou arbre, zoom,
    déplacement, recherche, repli de branches, mini-carte, infobulles.

    Positions stables pendant un crawl : le recalcul est regroupé (500 ms),
    les cartes glissent vers leur nouvelle place et la vue suit un point
    d'ancrage pour ne pas sauter."""

    MIN_ZOOM, MAX_ZOOM = 0.15, 2.0
    TEXT_ZOOM = 0.4            # en dessous : liseré + aperçu seulement
    TITLE_PX, URL_PX = 13, 11  # polices au zoom 1 (pixels)
    FONT_MIN, FONT_MAX, FONT_EXPONENT = 9, 15, 0.35
    LAYOUT_MS, ANIM_MS, TIP_MS = 500, 250, 400
    MINI_W, MINI_H = 176, 112
    MASKED = "[MASQUÉ]"
    THUMB_PIXELS, THUMB_COUNT = 10_000_000, 160

    def __init__(self, app, parent):
        self.app = app
        self.theme = app.theme
        self.root = app.root
        self.nodes, self.positions = {}, {}
        self.children, self.parent_of = {}, {}
        self.order, self.branch_of = {}, {}
        self.collapsed, self.selected = set(), None
        self.zoom, self.ox, self.oy = 0.7, 40.0, 40.0
        self.job = None
        self.hits, self.zones, self.card_items = [], [], {}
        self.thumbs = OrderedDict()
        self.thumb_pixels = 0
        self.thumb_pending = set()
        self.matches, self.match_index = [], -1
        self.fit_pending = True
        self.drag = None
        self.mini_xf = None
        self.mode, self.L, self.H = "clusters", 0, 0
        self.layout = map_layout.Layout()
        self.targets = {}
        self.layout_job = self.anim_job = None
        self.anim = None
        self.fonts, self.wraps, self.texts = {}, OrderedDict(), {}
        self.tip = ui.Tooltip(app.root, app.theme)
        self.tip_job, self.tip_key, self.tip_cursor = None, None, ""
        self.fullscreen = False
        self.search = tk.StringVar()
        self.search_info = tk.StringVar()
        self.fold_text = tk.StringVar(value="Replier les branches")
        self.mode_var = tk.StringVar(value=self.mode)
        self.L_var, self.H_var = tk.IntVar(value=0), tk.IntVar(value=0)
        self.frame = tk.Frame(parent, bg=ui.SURFACE)
        self.build()

    # -- construction ------------------------------------------------------
    def build(self):
        theme = self.theme
        bar = tk.Frame(self.frame, bg=ui.SURFACE)
        bar.pack(fill="x", padx=ui.SPACE_3, pady=(ui.SPACE_3, ui.SPACE_2))

        def tool(text, command, side="left", padx=(0, ui.SPACE_1), **options):
            button = ui.Button(bar, theme, text=text, command=command,
                               kind="muted", height=32, padx=10,
                               font=theme.small_bold, bg=ui.SURFACE, **options)
            button.pack(side=side, padx=padx)
            return button
        tool("−", lambda: self.zoom_by(0.8), min_width=32)
        tool("+", lambda: self.zoom_by(1.25), min_width=32)
        tool("Ajuster à la vue", self.fit)
        self.fold_button = tool("Replier les branches", self.toggle_all)
        tool("Réorganiser", self.reorganize)
        self.layout_button = tool("Disposition", self.show_layout_menu,
                                  caret=True)
        self.fs_button = tool("", self.app.toggle_map_fullscreen,
                              icon="maximize", min_width=36)
        tool("Suivre le direct", self.app.follow_live, side="right",
             padx=0, icon="play")
        self.fold_text.trace_add(
            "write", lambda *_: self.fold_button.configure(
                text=self.fold_text.get()))
        self.build_layout_menu()

        holder = tk.Frame(self.frame, bg=ui.SURFACE)
        holder.pack(fill="both", expand=True, padx=ui.SPACE_2,
                    pady=(0, ui.SPACE_2))
        self.canvas = tk.Canvas(
            holder, bg=ui.CANVAS, highlightthickness=2, takefocus=1,
            highlightbackground=ui.BORDER, highlightcolor=ui.ACCENT,
        )
        self.canvas.pack(fill="both", expand=True)
        self.info_label = tk.Label(
            self.canvas, textvariable=self.search_info, bg=ui.SURFACE,
            fg=ui.TEXT_SECONDARY, font=theme.small, padx=ui.SPACE_2,
            pady=ui.SPACE_1, highlightthickness=1,
            highlightbackground=ui.BORDER)
        self.search_info.trace_add("write", self.sync_info)
        self.mini = tk.Canvas(
            self.canvas, width=self.MINI_W, height=self.MINI_H,
            bg=ui.SURFACE, highlightthickness=1,
            highlightbackground=ui.BORDER, takefocus=0,
        )
        self.search.trace_add("write", lambda *_: self.refresh_matches())
        c = self.canvas
        c.bind("<Configure>", lambda _e: self.schedule(50))
        c.bind("<ButtonPress-1>", self.on_press)
        c.bind("<B1-Motion>", self.on_drag)
        c.bind("<ButtonRelease-1>", self.on_release)
        c.bind("<Double-Button-1>", self.on_double)
        c.bind("<Motion>", self.on_motion)
        c.bind("<Leave>", lambda _e: self.hover_at(-1, -1))
        c.bind("<MouseWheel>", self.on_wheel)
        c.bind("<Shift-MouseWheel>", self.on_hwheel)
        c.bind("<Control-MouseWheel>", self.on_wheel)
        try:
            c.bind("<TouchpadScroll>", self.on_touchpad)
        except tk.TclError:
            pass
        for key in ("plus", "equal", "KP_Add"):
            c.bind(f"<Key-{key}>", lambda _e: self.zoom_by(1.25))
        for key in ("minus", "KP_Subtract"):
            c.bind(f"<Key-{key}>", lambda _e: self.zoom_by(0.8))
        c.bind("<Key-0>", lambda _e: self.fit())
        for key in ("f", "F"):
            c.bind(f"<Key-{key}>",
                   lambda _e: self.app.toggle_map_fullscreen())
        for key, dx, dy in (("Left", 60, 0), ("Right", -60, 0),
                            ("Up", 0, 60), ("Down", 0, -60)):
            c.bind(f"<Key-{key}>", lambda _e, a=dx, b=dy: self.pan(a, b))
        c.bind("<Return>", lambda _e: self.app.open_node(self.selected))
        c.bind("<space>", lambda _e: self.toggle(self.selected))
        self.mini.bind("<ButtonPress-1>", self.on_mini)
        self.mini.bind("<B1-Motion>", self.on_mini)

    def build_layout_menu(self):
        menu = tk.Menu(self.root, tearoff=0, font=self.theme.small)
        for value, label in (("clusters", "Clusters (par rubrique)"),
                             ("tree", "Arbre")):
            menu.add_radiobutton(
                label=label, variable=self.mode_var, value=value,
                command=lambda v=value: self.set_layout(mode=v))
        for name, variable, caption in (
                ("L", self.L_var, "Cartes par rangée (L)"),
                ("H", self.H_var, "Rangées par colonne (H)")):
            sub = tk.Menu(menu, tearoff=0, font=self.theme.small)
            for value in range(0, 31):
                sub.add_radiobutton(
                    label="Auto" if value == 0 else str(value),
                    variable=variable, value=value, columnbreak=(
                        value and value % 11 == 0),
                    command=lambda n=name, v=value: self.set_layout(**{n: v}))
            if name == "L":
                menu.add_separator()
            menu.add_cascade(label=caption, menu=sub)
        self.layout_menu = menu

    def show_layout_menu(self):
        button = self.layout_button
        try:
            self.layout_menu.tk_popup(button.winfo_rootx(),
                                      button.winfo_rooty()
                                      + button.winfo_height())
        finally:
            self.layout_menu.grab_release()

    def sync_info(self, *_):
        if self.search_info.get():
            self.info_label.place(x=12, y=12)
        else:
            self.info_label.place_forget()

    def set_fullscreen(self, active):
        self.fullscreen = active
        self.fs_button.configure(icon="minimize" if active else "maximize")

    # -- données -----------------------------------------------------------
    def reset(self):
        for container in (self.nodes, self.positions, self.children,
                          self.parent_of, self.collapsed, self.thumbs,
                          self.thumb_pending, self.order, self.branch_of,
                          self.targets, self.texts, self.wraps):
            container.clear()
        self.thumb_pixels = 0
        self.selected = None
        self.zoom, self.ox, self.oy = 0.7, 40.0, 40.0
        self.fit_pending = True
        self.cancel_layout()
        self.layout = map_layout.Layout()
        self.fold_text.set("Replier les branches")
        self.refresh_matches()
        self.schedule(0)

    def set_graph(self, graph):
        """Mémorise le graphe ; la disposition est recalculée en différé
        (regroupé) pour que les cartes déjà placées ne sautent pas."""
        nodes = {node["id"]: node for node in graph["nodes"]}
        children, parent_of = defaultdict(list), {}
        for edge in graph["edges"]:
            if (edge["kind"] == "tree" and edge["source"] in nodes
                    and edge["target"] in nodes):
                children[edge["source"]].append(edge["target"])
                parent_of[edge["target"]] = edge["source"]
        first = not self.positions
        self.nodes, self.children = nodes, dict(children)
        self.parent_of = parent_of
        for nid in nodes:
            self.order.setdefault(nid, len(self.order))
        for nid in [n for n in self.positions if n not in nodes]:
            del self.positions[nid]
            self.targets.pop(nid, None)
        for nid in [n for n in self.texts if n not in nodes]:
            del self.texts[nid]
        self.compute_branches()
        if first:
            self.relayout(animate=False)
        else:
            self.schedule_layout()
        self.refresh_matches(redraw=False)
        self.schedule(FLUSH_MS)

    def compute_branches(self):
        """Branche = ancêtre de niveau 1 ; racine → None ; autre graine →
        elle-même (elle forme son propre bloc)."""
        roots = [n for n in self.nodes if n not in self.parent_of]
        root = min(roots, key=self.order.get) if roots else None
        branch = {}
        for nid in self.nodes:
            cursor, steps = nid, 0
            while (cursor in self.parent_of and steps < len(self.nodes)
                   and self.parent_of[cursor] != root):
                cursor, steps = self.parent_of[cursor], steps + 1
            branch[nid] = None if nid == root else cursor
        self.root_id, self.branch_of = root, branch

    # -- disposition ---------------------------------------------------------
    def layout_nodes(self):
        hidden = self.hidden_nodes()
        ordered = sorted((n for n in self.nodes if n not in hidden),
                         key=self.order.get)
        return [{
            "id": nid, "parent": self.parent_of.get(nid),
            "depth": self.nodes[nid].get("layout_depth") or 0,
            "branch": self.branch_of.get(nid),
        } for nid in ordered]

    def target_aspect(self):
        """Ratio L/H visé : 0,8 × celui de la zone visible (plus vertical)."""
        w, h = self.size()
        if w < 200 or h < 100:
            return 0.8
        return max(0.4, min(2.0, round(0.8 * w / h, 1)))

    def set_layout(self, mode=None, L=None, H=None):
        if mode in map_layout.MODES:
            self.mode = mode
        if L is not None:
            self.L = max(0, min(30, int(L)))
        if H is not None:
            self.H = max(0, min(30, int(H)))
        self.mode_var.set(self.mode)
        self.L_var.set(self.L)
        self.H_var.set(self.H)
        self.relayout(animate=True)
        self.fit_pending = True
        self.schedule(0)

    def schedule_layout(self, delay=None):
        """Un seul recalcul en attente (regroupement des arrivées)."""
        if self.layout_job is None:
            self.layout_job = self.root.after(
                self.LAYOUT_MS if delay is None else delay, self.relayout)

    def cancel_layout(self):
        for name in ("layout_job", "anim_job"):
            job = getattr(self, name)
            if job is not None:
                try:
                    self.root.after_cancel(job)
                except tk.TclError:
                    pass
                setattr(self, name, None)
        self.anim = None

    def relayout(self, animate=True):
        if self.layout_job is not None:
            try:
                self.root.after_cancel(self.layout_job)
            except tk.TclError:
                pass
            self.layout_job = None
        if not self.nodes:
            return
        layout = map_layout.compute_layout(
            self.layout_nodes(), mode=self.mode, L=self.L, H=self.H,
            aspect=self.target_aspect(), root=self.root_id)
        targets = layout.positions
        for nid in [n for n in self.positions if n not in targets]:
            del self.positions[nid]
        start = {n: self.positions[n] for n in targets if n in self.positions}
        moved = any(abs(start[n][0] - targets[n][0]) > 0.5
                    or abs(start[n][1] - targets[n][1]) > 0.5 for n in start)
        self.layout, self.targets = layout, targets
        self.anim = None
        if self.anim_job is not None:
            self.root.after_cancel(self.anim_job)
            self.anim_job = None
        for nid, spot in targets.items():
            if nid not in start:
                self.positions[nid] = spot       # nouvelle carte : en place
        if not (animate and moved):
            self.positions.update(targets)
            self.schedule(0)
            return
        anchor = None
        if not self.fit_pending:                 # garder le centre de la vue
            w, h = self.size()
            cx, cy = (w / 2 - self.ox) / self.zoom, (h / 2 - self.oy) / self.zoom
            anchor = min(start, key=lambda n: (
                start[n][0] + CARD_WIDTH / 2 - cx) ** 2 + (
                start[n][1] + CARD_HEIGHT / 2 - cy) ** 2)
        self.anim = {"from": start, "t0": time.monotonic(), "anchor": anchor}
        self.anim_step()

    def anim_step(self):
        self.anim_job = None
        anim = self.anim
        if not anim:
            return
        t = min(1.0, (time.monotonic() - anim["t0"]) * 1000 / self.ANIM_MS)
        ease = 1 - (1 - t) ** 3
        anchor = anim["anchor"]
        before = self.positions.get(anchor)
        for nid, (x0, y0) in anim["from"].items():
            tx, ty = self.targets.get(nid, (x0, y0))
            self.positions[nid] = (x0 + (tx - x0) * ease,
                                   y0 + (ty - y0) * ease)
        if before is not None and anchor in self.positions:
            after = self.positions[anchor]
            self.ox -= (after[0] - before[0]) * self.zoom
            self.oy -= (after[1] - before[1]) * self.zoom
        self.schedule(0)
        if t < 1.0:
            self.anim_job = self.root.after(16, self.anim_step)
        else:
            self.anim = None

    def reorganize(self):
        self.relayout(animate=True)
        self.fit()

    def hidden_nodes(self):
        hidden, stack = set(), []
        for nid in self.collapsed:
            stack.extend(self.children.get(nid, ()))
        while stack:
            nid = stack.pop()
            if nid not in hidden:
                hidden.add(nid)
                stack.extend(self.children.get(nid, ()))
        return hidden

    def toggle(self, nid):
        if nid and self.children.get(nid):
            self.collapsed ^= {nid}
            self.relayout(animate=True)

    def toggle_all(self):
        if self.collapsed:
            self.collapsed.clear()
            self.fold_text.set("Replier les branches")
        else:
            self.collapsed = {
                nid for nid in self.children if nid in self.parent_of
            }
            self.fold_text.set("Déplier tout")
        self.relayout(animate=True)

    def set_selected(self, nid):
        self.selected = nid
        self.schedule(0)

    # -- recherche ---------------------------------------------------------
    def refresh_matches(self, redraw=True):
        query = self.search.get().strip().lower()
        self.matches = [
            nid for nid, node in self.nodes.items()
            if query and query in f"{node.get('title', '')} {nid}".lower()
        ] if query else []
        self.match_index = -1
        if not query:
            self.search_info.set("")
        elif self.matches:
            self.search_info.set(f"{len(self.matches)} résultat(s) · Entrée")
        else:
            self.search_info.set("Aucun résultat")
        if redraw:
            self.schedule(FLUSH_MS)

    def next_match(self):
        if not self.matches:
            return
        self.match_index = (self.match_index + 1) % len(self.matches)
        self.reveal(self.matches[self.match_index], select=True)

    def reveal(self, nid, select=False):
        parent, opened = self.parent_of.get(nid), False
        while parent:
            opened = opened or parent in self.collapsed
            self.collapsed.discard(parent)
            parent = self.parent_of.get(parent)
        if opened:
            self.relayout(animate=False)
        if nid in self.positions:
            x, y = self.positions[nid]
            self.center_on(x + CARD_WIDTH / 2, y + CARD_HEIGHT / 2)
        if select:
            self.app.select_node(nid)

    # -- vue ---------------------------------------------------------------
    def size(self):
        return max(self.canvas.winfo_width(), 1), max(
            self.canvas.winfo_height(), 1)

    def center_on(self, wx, wy):
        w, h = self.size()
        self.ox, self.oy = w / 2 - wx * self.zoom, h / 2 - wy * self.zoom
        self.fit_pending = False
        self.hide_tip()
        self.schedule(0)

    def zoom_by(self, factor, cx=None, cy=None):
        w, h = self.size()
        cx = w / 2 if cx is None else cx
        cy = h / 2 if cy is None else cy
        new = max(self.MIN_ZOOM, min(self.MAX_ZOOM, self.zoom * factor))
        wx, wy = (cx - self.ox) / self.zoom, (cy - self.oy) / self.zoom
        self.zoom = new
        self.ox, self.oy = cx - wx * new, cy - wy * new
        self.fit_pending = False
        self.hide_tip()
        self.schedule(0)

    def pan(self, dx, dy):
        self.ox += dx
        self.oy += dy
        self.fit_pending = False
        self.hide_tip()
        self.schedule(0)

    def fit(self, redraw=True):
        hidden = self.hidden_nodes()
        spots = [p for n, p in self.positions.items() if n not in hidden]
        if not spots:
            return
        w, h = self.size()
        minx = min(x for x, _ in spots)
        miny = min(y for _, y in spots)
        maxx = max(x for x, _ in spots) + CARD_WIDTH
        maxy = max(y for _, y in spots) + CARD_HEIGHT
        zoom = min((w - 80) / (maxx - minx), (h - 80) / (maxy - miny), 1.0)
        self.zoom = max(self.MIN_ZOOM, zoom)
        self.ox = (w - (maxx - minx) * self.zoom) / 2 - minx * self.zoom
        self.oy = (h - (maxy - miny) * self.zoom) / 2 - miny * self.zoom
        self.fit_pending = False
        self.hide_tip()
        if redraw:
            self.schedule(0)

    # -- interactions ------------------------------------------------------
    def on_press(self, event):
        self.canvas.focus_set()
        self.hide_tip()
        self.drag = [event.x, event.y, event.x, event.y]

    def on_drag(self, event):
        if not self.drag:
            return
        self.ox += event.x - self.drag[2]
        self.oy += event.y - self.drag[3]
        self.drag[2:] = [event.x, event.y]
        self.fit_pending = False
        self.schedule(16)

    def hit(self, x, y):
        for x1, y1, x2, y2, nid, chevron in reversed(self.hits):
            if x1 <= x <= x2 and y1 <= y <= y2:
                cx1, cy1, cx2, cy2 = chevron or (1, 1, 0, 0)
                return nid, cx1 <= x <= cx2 and cy1 <= y <= cy2
        return None, False

    def zone_at(self, x, y):
        """Zone titre/URL sous le pointeur : (kind, nid) ou None."""
        for x1, y1, x2, y2, kind, nid in reversed(self.zones):
            if x1 <= x <= x2 and y1 <= y <= y2:
                return kind, nid
        return None

    def on_release(self, event):
        start, self.drag = self.drag, None
        if not start or abs(event.x - start[0]) + abs(event.y - start[1]) > 4:
            return
        zone = self.zone_at(event.x, event.y)
        if zone and zone[0] == "url":
            self.open_url(zone[1], event.x, event.y)
            return
        if zone and zone[0] == "retry":
            # Le bouton n'agit jamais sur la sélection de la carte.
            action = self.retry_action(zone[1])
            if action and action["state"] == "enabled":
                self.app.request_capture(self.capture_key(zone[1]))
            elif action:
                self.show_tip(action["tip"], event.x, event.y)
            return
        nid, chevron = self.hit(event.x, event.y)
        if nid and chevron:
            self.toggle(nid)
        elif nid:
            self.app.select_node(nid)

    def on_double(self, event):
        nid, chevron = self.hit(event.x, event.y)
        if nid and not chevron and not self.zone_at(event.x, event.y):
            self.app.open_node(nid)

    def on_wheel(self, event):
        self.zoom_by(1.1 if event.delta > 0 else 1 / 1.1, event.x, event.y)

    def on_hwheel(self, event):
        self.pan(40 if event.delta > 0 else -40, 0)

    def on_touchpad(self, event):
        try:
            dx, dy = self.canvas.tk.call("tk::PreciseScrollDeltas", event.delta)
            self.pan(int(dx), int(dy))
        except (tk.TclError, ValueError, TypeError):
            pass

    def on_mini(self, event):
        if not self.mini_xf:
            return
        minx, miny, scale, offx, offy = self.mini_xf
        self.center_on((event.x - offx) / scale + minx,
                       (event.y - offy) / scale + miny)

    # -- URL et infobulles -------------------------------------------------
    def url_of(self, nid):
        node = self.nodes.get(nid, {})
        return redact_text(node.get("url") or nid)

    def title_of(self, nid):
        return redact_text(self.nodes.get(nid, {}).get("title") or nid)

    def open_url(self, nid, x=None, y=None):
        """Ouvre l'URL dans le navigateur : http(s) sans « [MASQUÉ] »."""
        url = self.url_of(nid)
        if self.MASKED in url or not is_web_url(url):
            self.show_tip("URL partiellement masquée", x, y)
            return False
        self.hide_tip()
        webbrowser.open(url)
        return True

    def on_motion(self, event):
        if self.drag:
            return
        self.hover_at(event.x, event.y, x_root=event.x_root,
                      y_root=event.y_root)

    def capture_key(self, nid):
        record = self.app.record_for(nid)
        return record_key(record) if record else nid

    def retry_action(self, nid):
        """Action « Retenter la capture » de la carte (None si absente)."""
        record = self.app.record_for(nid) or self.nodes.get(nid)
        return self.app.capture_action(record)

    def hover_at(self, x, y, immediate=False, x_root=None, y_root=None):
        """Survol : curseur main sur l'URL, infobulle (titre ou URL
        complets) après ~400 ms. Retourne le texte de l'infobulle."""
        zone = self.zone_at(x, y)
        action = self.retry_action(zone[1]) if zone and zone[0] == "retry" \
            else None
        cursor = "pointinghand" if zone and (
            zone[0] == "url"
            or (action and action["state"] == "enabled")) else ""
        if cursor != self.tip_cursor:
            self.tip_cursor = cursor
            self.canvas.configure(cursor=cursor)
        if zone is None:
            self.hide_tip()
            return None
        kind, nid = zone
        if kind == "retry":
            text = action["tip"] if action else "Retenter la capture"
            if action and action.get("error"):
                text += "\n" + action["error"]
        else:
            text = self.url_of(nid) if kind == "url" else self.title_of(nid)
        if zone == self.tip_key:
            return text
        self.hide_tip()
        self.tip_key = zone
        if x_root is None:
            x_root = self.canvas.winfo_rootx() + int(x)
            y_root = self.canvas.winfo_rooty() + int(y)
        if immediate:
            self.tip.show(text, x_root, y_root)
        else:
            self.tip_job = self.root.after(
                self.TIP_MS, lambda: self.tip.show(text, x_root, y_root))
        return text

    def show_tip(self, text, x=None, y=None):
        self.hide_tip()
        if x is None:
            x, y = self.canvas.winfo_width() / 2, 20
        self.tip.show(text, self.canvas.winfo_rootx() + int(x),
                      self.canvas.winfo_rooty() + int(y))
        self.tip_job = self.root.after(2500, self.hide_tip)

    def hide_tip(self):
        if self.tip_job is not None:
            try:
                self.root.after_cancel(self.tip_job)
            except tk.TclError:
                pass
            self.tip_job = None
        self.tip_key = None
        self.tip.hide()

    # -- vignettes ---------------------------------------------------------
    @staticmethod
    def thumb_size(width, height):
        """Taille demandée au pool : multiple de 8 ≤ à la zone d'aperçu."""
        return (max(16, int(width) // 8 * 8), max(16, int(height) // 8 * 8))

    def refresh_capture(self, nid, record):
        """Une capture vient d'aboutir : la carte affiche son aperçu."""
        node = self.nodes.get(nid)
        if node is None:
            return
        for field in ("screenshot", "thumbnail"):
            if record.get(field):
                node[field] = record[field]
        self.thumb_pending = {k for k in self.thumb_pending if k[0] != nid}
        self.schedule()

    def add_thumb(self, key, image):
        self.thumb_pending.discard(key)
        if image is None:
            self.thumb_pending.add(key)
            return
        photo = ImageTk.PhotoImage(image, master=self.app.root)
        old = self.thumbs.pop(key, None)
        if old is not None:
            self.thumb_pixels -= old.width() * old.height()
        self.thumbs[key] = photo
        self.thumb_pixels += photo.width() * photo.height()
        while len(self.thumbs) > 1 and (
                len(self.thumbs) > self.THUMB_COUNT
                or self.thumb_pixels > self.THUMB_PIXELS):
            _key, evicted = self.thumbs.popitem(last=False)
            self.thumb_pixels -= evicted.width() * evicted.height()
        self.schedule(16)

    def best_thumb(self, nid, size):
        """Aperçu exact, sinon le plus grand déjà prêt qui tient dans la zone
        (évite le clignotement pendant un zoom)."""
        key = (nid, *size)
        photo = self.thumbs.get(key)
        if photo is not None:
            self.thumbs.move_to_end(key)
            return photo
        fits = [(k[1] * k[2], k) for k in self.thumbs
                if k[0] == nid and k[1] <= size[0] and k[2] <= size[1]]
        return self.thumbs[max(fits)[1]] if fits else None

    # -- polices et texte --------------------------------------------------
    def text_px(self, base):
        """Police du texte : base × zoom^0.35 bornée à 9–15 px, de sorte que
        le texte grandit bien moins vite que l'aperçu."""
        value = base * self.zoom ** self.FONT_EXPONENT
        return int(max(self.FONT_MIN, min(self.FONT_MAX, round(value))))

    def font(self, px, weight="normal"):
        key = (px, weight)
        if key not in self.fonts:
            self.fonts[key] = tkfont.Font(
                root=self.root, family=self.theme.family, size=-px,
                weight=weight)
        return self.fonts[key]

    def wrapped(self, font_key, text, width, max_lines, by_chars=False):
        key = (font_key, text, int(width), max_lines, by_chars)
        lines = self.wraps.get(key)
        if lines is None:
            lines = ui.wrap_lines(self.font(*font_key), text, int(width),
                                  max_lines, by_chars)
            self.wraps[key] = lines
            while len(self.wraps) > 4000:
                self.wraps.popitem(last=False)
        else:
            self.wraps.move_to_end(key)
        return lines

    def display_texts(self, nid, node):
        """(titre, URL sans schéma) assainis, mis en cache par nœud."""
        raw = (node.get("title"), node.get("url") or nid)
        cached = self.texts.get(nid)
        if cached is None or cached[0] != raw:
            title = redact_text(raw[0] or nid)
            url = redact_text(raw[1]).split("://", 1)[-1]
            cached = self.texts[nid] = (raw, title, url)
        return cached[1], cached[2]

    # -- dessin ------------------------------------------------------------
    def schedule(self, delay=FLUSH_MS):
        """Regroupe les redessins : un seul after() en attente."""
        if self.job is None:
            self.job = self.root.after(delay, self.draw)

    def draw(self):
        self.job = None
        canvas = self.canvas
        canvas.delete("all")
        self.hits, self.zones, self.card_items = [], [], {}
        w, h = self.size()
        if not self.nodes:
            self.mini.place_forget()
            title, hint = EMPTY_MAP
            canvas.create_text(w / 2, h / 2 - 16, text=title, fill=ui.TEXT,
                               font=self.theme.title)
            canvas.create_text(w / 2, h / 2 + 24, text=hint, fill=ui.MUTED,
                               font=self.theme.body, justify="center")
            return
        if self.fit_pending and w > 50:
            self.fit(redraw=False)
        z, ox, oy = self.zoom, self.ox, self.oy
        hidden = self.hidden_nodes()
        left, top = -ox / z - CARD_WIDTH, -oy / z - CARD_HEIGHT
        right, bottom = (w - ox) / z + CARD_WIDTH, (h - oy) / z + CARD_HEIGHT
        shown = [n for n in self.nodes if n not in hidden
                 and n in self.positions]
        if self.mode == "clusters":
            if not self.anim:
                self.draw_blocks(left, top, right, bottom)
        else:
            self.draw_edges(shown, hidden, left, top, right, bottom)
        for nid in shown:
            x, y = self.positions[nid]
            if x + CARD_WIDTH < left or x > right or y + CARD_HEIGHT < top \
                    or y > bottom:
                continue
            self.draw_card(nid, self.nodes[nid], x * z + ox, y * z + oy)
        self.draw_minimap(shown, w, h)

    def draw_edges(self, shown, hidden, left, top, right, bottom):
        canvas, z, ox, oy = self.canvas, self.zoom, self.ox, self.oy
        for nid in shown:
            parent = self.parent_of.get(nid)
            if not parent or parent in hidden or parent not in self.positions:
                continue
            ax, ay = self.positions[parent]
            bx, by = self.positions[nid]
            if (max(ax, bx) + CARD_WIDTH < left or min(ax, bx) > right
                    or by < top or ay > bottom):
                continue
            x1, y1 = (ax + CARD_WIDTH / 2) * z + ox, (ay + CARD_HEIGHT) * z + oy
            x2, y2 = (bx + CARD_WIDTH / 2) * z + ox, by * z + oy
            mid = (y1 + y2) / 2
            canvas.create_line(x1, y1, x1, mid, x2, mid, x2, y2, smooth=True,
                               fill=ui.EDGE, width=max(1, round(2 * z)))

    def draw_blocks(self, left, top, right, bottom):
        """Cadres de rubrique (liseré de couleur + titre) et étiquettes N."""
        canvas, z, ox, oy = self.canvas, self.zoom, self.ox, self.oy
        text_ok = z >= self.TEXT_ZOOM
        for block in self.layout.blocks:
            bx, by, bw, bh = block["x"], block["y"], block["w"], block["h"]
            if bx + bw < left or bx > right or by + bh < top or by > bottom:
                continue
            x1, y1 = bx * z + ox, by * z + oy
            x2, y2 = x1 + bw * z, y1 + bh * z
            head = self.nodes.get(block["branch"], {})
            color = head.get("color") or ui.MUTED
            ui.rounded_rect(canvas, x1, y1, x2, y2, 14 * z, fill="",
                            outline=ui.BORDER_STRONG, width=1)
            canvas.create_rectangle(x1 + 16 * z, y1 + 12 * z, x1 + 40 * z,
                                    y1 + 12 * z + max(2, 4 * z), fill=color,
                                    outline="")
            if not text_ok or map_layout.HEAD_H * z < 14:
                continue
            title = block["title"] or self.title_of(block["branch"])
            font = self.font(self.text_px(14), "bold")
            label = f"{ui.fit_text(font, title, int(bw * z - 32 * z - 70))}"
            canvas.create_text(x1 + 16 * z, y1 + 22 * z, anchor="nw",
                               text=label, fill=ui.TEXT, font=font)
            canvas.create_text(
                x2 - 16 * z, y1 + 22 * z, anchor="ne",
                text=f"{block['count']} p.", fill=ui.MUTED,
                font=self.font(self.text_px(self.URL_PX)))
        if not text_ok:
            return
        small = self.font(self.text_px(self.URL_PX), "bold")
        for label in self.layout.labels:
            if (label["x"] > right or label["x"] < left - CARD_WIDTH
                    or label["y"] > bottom or label["y"] < top):
                continue
            canvas.create_text(label["x"] * z + ox, label["y"] * z + oy,
                               anchor="nw", text=label["text"],
                               fill=ui.TEXT_TERTIARY, font=small)

    def draw_card(self, nid, node, x, y):
        canvas, z = self.canvas, self.zoom
        width, height = CARD_WIDTH * z, CARD_HEIGHT * z
        selected = nid == self.selected
        found = nid in self.matches
        outline = ui.ACCENT if selected or found else ui.BORDER
        ui.card_with_shadow(
            canvas, x, y, x + width, y + height, 14 * z, outline=outline,
            width=3 if selected else (2 if found else 1), shadow=max(1, 2 * z),
        )
        pad = max(6.0, 12 * z)
        inner = int(width - 2 * pad)
        stripe_y = y + max(3.0, 6 * z)
        stripe_h = max(2.0, 3 * z)
        canvas.create_rectangle(
            x + pad, stripe_y, x + width - pad, stripe_y + stripe_h,
            fill=node.get("color") or ui.BRANCH_PALETTE[0], outline="")
        info = ui.status_info(node.get("status"), bool(node.get("screenshot")))
        children = self.children.get(nid)
        items = self.card_items[nid] = {
            "rect": (x, y, x + width, y + height), "title": [], "url": [],
            "text": [], "preview": None,
        }
        self.hits.append((x, y, x + width, y + height, nid, None))
        top = stripe_y + stripe_h + max(3.0, 5 * z)
        bottom = y + height - max(5.0, 8 * z)
        if z < self.TEXT_ZOOM:      # vue éloignée : liseré + aperçu seulement
            box = (x + pad, top, x + width - pad, bottom)
            items["preview"] = box
            self.draw_thumb(nid, node, box)
            dot = max(6.0, 10 * z * 1.5)
            canvas.create_oval(box[0] + 2, box[3] - dot - 2, box[0] + 2 + dot,
                               box[3] - 2, fill=info["fg"], outline="")
            return
        title, url = self.display_texts(nid, node)
        title_key = (self.text_px(self.TITLE_PX), "bold")
        url_key = (self.text_px(self.URL_PX), "normal")
        foot_key = (url_key[0], "bold")
        title_font, url_font = self.font(*title_key), self.font(*url_key)
        url_lines_max = 2 if z >= 0.6 else 1
        title_lines = self.wrapped(title_key, title, inner, 2)
        url_lines = self.wrapped(url_key, url, inner, url_lines_max, True)
        # zones empilées : la hauteur réservée est celle des lignes utilisées
        ty = top
        t_line = title_font.metrics("linespace")
        for k, line in enumerate(title_lines):
            items["title"].append(canvas.create_text(
                x + pad, ty + k * t_line, anchor="nw", text=line,
                fill=ui.TEXT, font=title_font))
        title_h = t_line * len(title_lines)
        self.zones.append((x + pad, ty, x + pad + inner, ty + title_h,
                           "title", nid))
        uy = ty + title_h + max(2.0, 3 * z)
        u_line = url_font.metrics("linespace")
        for k, line in enumerate(url_lines):
            items["url"].append(canvas.create_text(
                x + pad, uy + k * u_line, anchor="nw", text=line,
                fill=ui.TEXT_SECONDARY, font=url_font))
        url_h = u_line * len(url_lines)
        self.zones.append((x + pad, uy, x + pad + inner, uy + url_h,
                           "url", nid))
        # pied : pastille de statut, niveau, pastille de repli
        foot_font = self.font(*foot_key)
        foot_h = max(foot_font.metrics("linespace") + 6, 22 * z)
        foot_y = bottom - foot_h
        box = (x + pad, uy + url_h + max(4.0, 6 * z), x + width - pad,
               foot_y - max(4.0, 6 * z))
        items["preview"] = box
        self.draw_thumb(nid, node, box)
        right_edge = x + width - pad
        if children:
            label = f"{'▸' if nid in self.collapsed else '▾'} {len(children)}"
            cw = foot_font.measure(label) + 14
            cx1 = right_edge - cw
            ui.rounded_rect(canvas, cx1, foot_y, right_edge, foot_y + foot_h,
                            foot_h / 2, fill=ui.SURFACE_2, outline="")
            items["text"].append(canvas.create_text(
                (cx1 + right_edge) / 2, foot_y + foot_h / 2, text=label,
                fill=ui.TEXT, font=foot_font))
            hit = (cx1, foot_y, right_edge, foot_y + foot_h)
            self.hits[-1] = (*self.hits[-1][:5], hit)
            right_edge = cx1 - 6
        level = (f"Niv. {node['depth']}" if node.get("depth") is not None
                 else "")
        level_w = foot_font.measure(level) if level else 0
        room = right_edge - (x + pad)
        pill_text = info["text"]
        pill_w = foot_font.measure(pill_text) + 16
        if level and pill_w + 8 + level_w > room:
            level, level_w = "", 0
        if pill_w > room:
            pill_text = ui.fit_text(foot_font, pill_text, int(room - 16))
            pill_w = foot_font.measure(pill_text) + 16
        ui.rounded_rect(canvas, x + pad, foot_y, x + pad + pill_w,
                        foot_y + foot_h, foot_h / 2, fill=info["bg"],
                        outline="")
        items["text"].append(canvas.create_text(
            x + pad + 8, foot_y + foot_h / 2, text=pill_text, anchor="w",
            fill=info["fg"], font=foot_font))
        if level:
            items["text"].append(canvas.create_text(
                right_edge, foot_y + foot_h / 2, anchor="e", text=level,
                fill=ui.MUTED, font=self.font(*url_key)))

    def draw_thumb(self, nid, node, box):
        canvas = self.canvas
        bx1, by1, bx2, by2 = box
        if by2 - by1 < 8 or bx2 - bx1 < 8:
            return
        ui.rounded_rect(canvas, bx1, by1, bx2, by2, min(8, (by2 - by1) / 4),
                        fill=ui.SURFACE_2, outline="")
        if bx2 - bx1 < 30:
            return
        size = self.thumb_size(bx2 - bx1, by2 - by1)
        photo = self.best_thumb(nid, size)
        key = (nid, *size)
        if photo is not None:
            canvas.create_image((bx1 + bx2) / 2, (by1 + by2) / 2, image=photo)
        if photo is not None and (photo.width(), photo.height()) == size:
            return
        if node.get("thumbnail") or node.get("screenshot"):
            if key not in self.thumb_pending:
                if self.app.request_thumbnail(nid, size):
                    self.thumb_pending.add(key)
        elif self.zoom >= 0.7:
            font = self.font(self.text_px(self.URL_PX))
            action = self.retry_action(nid)
            if action:
                self.draw_retry(nid, box, action, font)
                return
            canvas.create_text(
                (bx1 + bx2) / 2, (by1 + by2) / 2, fill=ui.MUTED, font=font,
                text=ui.fit_text(font, "Pas d’aperçu", int(bx2 - bx1 - 8)))

    def draw_retry(self, nid, box, action, font):
        """Placeholder « Aucune capture » + bouton rond « Retenter »."""
        canvas = self.canvas
        bx1, by1, bx2, by2 = box
        cx, cy = (bx1 + bx2) / 2, (by1 + by2) / 2
        width, height = bx2 - bx1, by2 - by1
        state, error = action["state"], action.get("error", "")
        line = font.metrics("linespace")
        if state in {"running", "queued"}:
            canvas.create_text(
                cx, cy, fill=ui.MUTED, font=font,
                text="Capture…" if state == "running" else "En file…")
            return
        label = "Échec de la capture" if error else "Aucune capture"
        size = int(max(18, min(28, height - 8)))
        with_label = height >= size + line + 8
        with_error = bool(error) and height >= size + 2 * line + 12
        total = size + (line + 4 if with_label else 0) \
            + (line + 2 if with_error else 0)
        y = cy - total / 2
        if with_label:
            canvas.create_text(
                cx, y, anchor="n", fill=ui.MUTED, font=font,
                text=ui.fit_text(font, label, int(width - 8)))
            y += line + 4
        if with_error:
            canvas.create_text(
                cx, y, anchor="n", fill=ui.TEXT_TERTIARY, font=font,
                text=ui.fit_text(font, error, int(width - 8)))
            y += line + 2
        off = state != "enabled"
        canvas.create_oval(
            cx - size / 2, y, cx + size / 2, y + size,
            fill=ui.DISABLED_FILL if off else ui.SURFACE,
            outline=ui.BORDER if off else ui.BORDER_STRONG)
        canvas.create_image(cx, y + size / 2, image=self.theme.icon(
            "refresh", max(12, size - 12),
            ui.DISABLED_TEXT if off else ui.TEXT_SECONDARY))
        self.zones.append((cx - size / 2, y, cx + size / 2, y + size,
                           "retry", nid))

    def draw_minimap(self, shown, w, h):
        mini = self.mini
        mini.delete("all")
        if len(shown) < 2:
            mini.place_forget()
            return
        mini.place(relx=1, rely=1, x=-12, y=-12, anchor="se")
        spots = [self.positions[n] for n in shown]
        minx, miny = min(x for x, _ in spots), min(y for _, y in spots)
        maxx = max(x for x, _ in spots) + CARD_WIDTH
        maxy = max(y for _, y in spots) + CARD_HEIGHT
        view = (-self.ox / self.zoom, -self.oy / self.zoom,
                (w - self.ox) / self.zoom, (h - self.oy) / self.zoom)
        minx, miny = min(minx, view[0]), min(miny, view[1])
        maxx, maxy = max(maxx, view[2]), max(maxy, view[3])
        scale = min((self.MINI_W - 8) / (maxx - minx),
                    (self.MINI_H - 8) / (maxy - miny))
        offx = (self.MINI_W - (maxx - minx) * scale) / 2
        offy = (self.MINI_H - (maxy - miny) * scale) / 2
        self.mini_xf = (minx, miny, scale, offx, offy)
        for nid in shown:
            x, y = self.positions[nid]
            color = self.nodes[nid].get("color") or ui.ACCENT
            if nid == self.selected:
                color = ui.TEXT
            mx, my = (x - minx) * scale + offx, (y - miny) * scale + offy
            mini.create_rectangle(mx, my, mx + max(2, CARD_WIDTH * scale),
                                  my + max(2, CARD_HEIGHT * scale),
                                  fill=color, outline="")
        mini.create_rectangle(
            (view[0] - minx) * scale + offx, (view[1] - miny) * scale + offy,
            (view[2] - minx) * scale + offx, (view[3] - miny) * scale + offy,
            outline=ui.ACCENT, width=2)


class Inspector:
    """Inspecteur de page : titre, URL cliquable, statut, niveau, aperçu."""

    WIDTH = 296
    WRAP = 264

    def __init__(self, app, parent):
        self.app = app
        theme = app.theme
        self.url = ""
        self.frame = ui.Card(parent, outer=ui.SURFACE, expand=True,
                             width=self.WIDTH)
        inner = tk.Frame(self.frame.body, bg=ui.SURFACE)
        inner.pack(fill="both", expand=True, padx=ui.SPACE_4, pady=ui.SPACE_4)
        tk.Label(inner, text="INSPECTEUR DE PAGE", bg=ui.SURFACE,
                 fg=ui.MUTED, font=theme.small_bold, anchor="w"
                 ).pack(fill="x")
        self.title = tk.Label(
            inner, bg=ui.SURFACE, fg=ui.TEXT, font=theme.title, anchor="w",
            justify="left", wraplength=self.WRAP,
        )
        self.title.pack(fill="x", pady=(ui.SPACE_3, ui.SPACE_1))
        self.link = tk.Label(
            inner, bg=ui.SURFACE, fg=ui.ACCENT, font=theme.link, anchor="w",
            justify="left", wraplength=self.WRAP, cursor="hand2",
            takefocus=1, highlightthickness=1,
            highlightbackground=ui.SURFACE, highlightcolor=ui.ACCENT,
        )
        self.link.pack(fill="x")
        self.link.bind("<Button-1>", self.open_url)
        self.link.bind("<Return>", self.open_url)
        self.link.bind("<space>", self.open_url)
        self.status = tk.Label(inner, font=theme.small_bold, padx=ui.SPACE_2,
                               pady=ui.SPACE_1)
        self.status.pack(anchor="w", pady=(ui.SPACE_3, ui.SPACE_1))
        self.meta = tk.Label(inner, bg=ui.SURFACE, fg=ui.MUTED,
                             font=theme.small, anchor="w")
        self.meta.pack(fill="x")
        self.extra = tk.Label(
            inner, bg=ui.SURFACE, fg=ui.TEXT, font=theme.small, anchor="w",
            justify="left", wraplength=self.WRAP)
        box = tk.Frame(inner, bg=ui.SURFACE_MUTED, height=170)
        box.pack(fill="x", pady=ui.SPACE_3)
        box.pack_propagate(False)
        # « Retenter la capture » : réservé en bas de l'encart (affiché
        # seulement si capture_retry_state le permet).
        self.retry_row = tk.Frame(box, bg=ui.SURFACE_MUTED)
        self.retry_button = ui.Button(
            self.retry_row, theme, text="Retenter la capture", icon="refresh",
            kind="secondary", height=32, bg=ui.SURFACE_MUTED,
            command=self.retry_capture)
        self.retry_button.pack()
        self.retry_hint = tk.Label(
            self.retry_row, bg=ui.SURFACE_MUTED, fg=ui.TEXT_SECONDARY,
            font=theme.small, wraplength=self.WRAP - 24, justify="center")
        self.capture_action = None
        self.preview = tk.Label(
            box, bg=ui.SURFACE_MUTED, fg=ui.TEXT_SECONDARY, font=theme.body,
            wraplength=self.WRAP - 24, justify="center",
        )
        self.preview.pack(fill="both", expand=True)
        self.live = False
        self.error = tk.Label(
            inner, bg=ui.DANGER_SOFT, fg=ui.DANGER, font=theme.small,
            anchor="w", justify="left", wraplength=self.WRAP - 16,
            padx=ui.SPACE_2, pady=ui.SPACE_2,
        )
        self.open_button = ui.Button(
            inner, theme, text="Ouvrir la capture", command=app.open_selected,
            icon="external", height=32, bg=ui.SURFACE)
        self.show_empty()

    def show_empty(self):
        self.url = ""
        self.title.configure(text="Aucune page sélectionnée")
        self.link.configure(text="Cliquez sur un nœud de la carte ou sur "
                            "une ligne de la liste des pages.", fg=ui.MUTED,
                            cursor="arrow", font=self.app.theme.body)
        self.status.configure(text="", bg=ui.SURFACE)
        self.meta.configure(text="")
        self.extra.pack_forget()
        self.error.pack_forget()
        self.open_button.pack_forget()
        self.live = False
        self.preview.configure(image="", text="Aperçu indisponible.")
        self.refresh_capture()

    def retry_capture(self):
        """Même chemin que le bouton des cartes (file de capture ciblée)."""
        if self.url:
            self.app.request_capture(self.url)

    def refresh_capture(self):
        """Encart sans capture : bouton « Retenter », attente ou erreur."""
        app = self.app
        record = app.record_for(self.url) if self.url and not self.live \
            else None
        action = None
        if record is not None and not record.get("screenshot"):
            action = app.capture_action(record)
        self.capture_action = action
        if action is None:
            self.retry_row.pack_forget()
            return
        state = action["state"]
        if not self.retry_row.winfo_manager():
            self.retry_row.pack(side="bottom", fill="x", pady=ui.SPACE_2,
                                before=self.preview)
        self.retry_button.configure(
            state="normal" if state == "enabled" else "disabled")
        if state == "enabled":
            self.retry_hint.pack_forget()
        else:
            self.retry_hint.configure(text=ui.ellipsize(action["tip"], 120))
            self.retry_hint.pack(pady=(ui.SPACE_1, 0))
        if self.preview.cget("image"):
            return      # un aperçu est affiché : ne pas l'écraser
        if state == "running":
            text = "Capture…"
        elif state == "queued":
            text = "En file…"
        else:
            text = "Aperçu indisponible."
            error = redact_text(action.get("error") or "")
            if error:
                text += "\n" + ui.ellipsize(error, 200)
        self.preview.configure(text=text)

    def show(self, item, live=False):
        """Affiche un enregistrement ou un nœud (dict avec title, url…)."""
        url = item.get("url") or ""
        self.url = url if is_web_url(url) else ""
        self.live = bool(live)
        self.title.configure(text=ui.ellipsize(
            item.get("title") or url or "Sans titre", 140))
        self.link.configure(
            text=ui.ellipsize(url, 160), fg=ui.ACCENT if self.url else ui.MUTED,
            cursor="hand2" if self.url else "arrow", font=self.app.theme.link
            if self.url else self.app.theme.body)
        info = ui.status_info(
            "live" if live else item.get("status"),
            bool(item.get("screenshot")),
        )
        self.status.configure(text=info["text"], fg=info["fg"], bg=info["bg"])
        depth = item.get("depth")
        parts = []
        if depth is not None:
            parts.append(f"Niveau {depth}")
        parts.append(f"Profil {self.app.device.get()}")
        self.meta.configure(text=" · ".join(parts))
        extras = "" if live else describe_page_extras(item)
        if extras:
            self.extra.configure(text=ui.ellipsize(extras, 700))
            self.extra.pack(fill="x", after=self.meta, pady=(ui.SPACE_1, 0))
        else:
            self.extra.pack_forget()
        message = redact_text(item.get("error") or "")
        if message and not live:
            self.error.configure(text=ui.ellipsize(message, 600))
            self.error.pack(fill="x", pady=(0, ui.SPACE_2))
        else:
            self.error.pack_forget()
        if item.get("screenshot") and not live:
            self.open_button.pack(anchor="w")
        else:
            self.open_button.pack_forget()
        self.refresh_capture()

    def open_url(self, _event=None):
        if self.url:
            webbrowser.open(self.url)
        return "break"


class CrawlerApp:
    """Tkinter dans le thread principal ; workers pour réseau et images."""

    CAPTURE_BATCH_MS = 150

    def __init__(self, root, parse_config, runner=None):
        self.root = root
        self.parse_config = parse_config
        self.events = queue.Queue()
        self.stop = threading.Event()
        self.worker = None
        self.busy = False
        self.closing = False
        self.operation = None
        self.run_dir = None
        self.records = []
        self.key_index = {}
        self.url_index = {}
        self.tally = Counter()
        self.visible_indices = []
        self.graph = None
        self.follow = True
        self.photo = None
        self.current_image = None
        self.preview_token = 0
        self.resize_job = None
        self.refreshing = False
        self.refresh_job = None
        self.filter_job = None
        self.details_job = None
        self.details_dirty = True
        self.details_sig = None
        self.pending_decision = None
        self.step = 1
        self.phase_name = ""
        self.phase_unit = "pages"
        self.attempted = self.maximum_seen = 0
        self.max_pages = 0
        self.page = "configure"
        self.nav_active = "configure"
        self.bridge = None
        self.bridge_job = None
        self.figma_continuation = None
        self.tab_bars = []
        self.readonly = False
        self.consult_future = False
        # « Retenter la capture » : file, lot en cours, dernières erreurs.
        self.capture_queue: list[str] = []
        self.capture_running: set[str] = set()
        self.capture_errors: dict[str, str] = {}
        self.capture_job = None
        self.continue_limit = None
        self.suggested_limit = None
        self.web_result = None
        self.figma_result = None
        self.web_dest_custom = False
        self.settings_baseline = {
            "retries": "2", "capture": False, "sitemap": True,
            "max_pages": "50",
        }
        self.cache = PreviewCache()
        self.preview_pool = ThreadPoolExecutor(max_workers=1)
        self.thumb_pool = ThreadPoolExecutor(max_workers=1)
        self.thumb_sources = {}   # cache de décodage, thread du pool seul
        self.map_fullscreen = None

        self.preferences = load_preferences()
        urls = self.preferences["url_history"]
        self.url = tk.StringVar(value=urls[0] if urls else "")
        self.output = tk.StringVar(
            value=self.preferences["output_directory"]
        )
        self.maximum = tk.StringVar(value="50")
        self.delay = tk.StringVar(value="1")
        self.device = tk.StringVar(value="desktop")
        self.viewport_width = tk.StringVar()
        self.viewport_height = tk.StringVar()
        self.robots = tk.BooleanVar(value=True)
        self.use_sitemap = tk.BooleanVar(value=True)
        self.retries = tk.StringVar(value="2")
        self.capture_http = tk.BooleanVar(value=False)
        self.web_quality = tk.IntVar(value=DEFAULT_QUALITY)
        self.web_full = tk.BooleanVar(value=True)
        self.web_excel = tk.BooleanVar(value=True)
        self.web_dest = tk.StringVar(value="")
        self.figma_details = tk.BooleanVar(value=False)
        self.search = tk.StringVar()
        self.category = tk.StringVar(value="Tout")
        self.status = tk.StringVar(value="Prêt à analyser")
        self.current = tk.StringVar(value="")
        self.counts = tk.StringVar(value="0 page affichée")
        self.phase = tk.StringVar(value="Étape 1 · Configurer")
        self.theme = ui.Theme(root)
        self.build()
        self.root.protocol("WM_DELETE_WINDOW", self.close)
        self.poll_job = self.root.after(100, self.poll)

    # ------------------------------------------------------------------
    # Construction de l'interface
    # ------------------------------------------------------------------
    def label(self, parent, text="", font=None, fg=ui.INK, bg=None, **options):
        options.setdefault("anchor", "w")
        options.setdefault("justify", "left")
        return tk.Label(parent, text=text, font=font or self.theme.body,
                        fg=fg, bg=bg or ui.parent_background(parent),
                        **options)

    def button(self, parent, text="", command=None, kind="secondary",
               **options):
        return ui.Button(parent, self.theme, text=text, command=command,
                         kind=kind, **options)

    def build(self):
        root, theme = self.root, self.theme
        root.title("Web Capture")
        width = min(1480, max(1280, root.winfo_screenwidth() - 80))
        height = min(920, max(800, root.winfo_screenheight() - 120))
        root.geometry(f"{width}x{height}")
        root.minsize(1280, 800)
        root.configure(bg=ui.SURFACE)
        self.sidebar_visible = True
        self.sidebar_collapsed = bool(
            self.preferences.get("sidebar_collapsed"))
        self.side_tip = ui.Tooltip(root, theme)
        self.banner_visible = set()
        self.shell = tk.Frame(root, bg=ui.SURFACE)
        self.shell.pack(fill="both", expand=True)
        self.build_sidebar(self.shell)
        self.sidebar_edge = tk.Frame(self.shell, bg=ui.BORDER, width=1)
        self.sidebar_edge.pack(side="left", fill="y")
        self.main = tk.Frame(self.shell, bg=ui.SURFACE)
        self.main.pack(side="left", fill="both", expand=True)
        self.build_console(self.main)
        self.build_topbar(self.main)
        self.build_header(self.main)
        self.build_strip(self.main)
        self.banner_host = tk.Frame(self.main, bg=ui.SURFACE)
        self.banner_host.pack(fill="x", padx=ui.SPACE_6)
        self.build_banners()
        self.body_row = tk.Frame(self.main, bg=ui.SURFACE)
        self.body_row.pack(fill="both", expand=True, padx=ui.SPACE_6,
                           pady=(ui.SPACE_2, ui.SPACE_4))
        self.inspector = Inspector(self, self.body_row)
        self.preview = self.inspector.preview
        self.preview.bind("<Configure>", self.schedule_resize)
        self.content = tk.Frame(self.body_row, bg=ui.SURFACE)
        self.content.pack(side="left", fill="both", expand=True)
        self.pages = {
            "configure": self.build_configure(self.content),
            "map": self.build_map_page(self.content),
            "history": self.build_history(self.content),
            "diagnostics": self.build_diagnostics(self.content),
            "gallery": self.build_gallery(self.content),
            "export": self.build_export(self.content),
        }
        self.search.trace_add("write", lambda *_: self.schedule_filter())
        self.category.trace_add("write", lambda *_: self.schedule_filter())
        self.navigate("configure")
        self.set_step(1)
        self.sync_empty()
        self.inspector.show_empty()
        self.refresh_recent()
        self.apply_sidebar_mode(persist=False)
        for index, (name, _g, _t) in enumerate(NAV, start=1):
            for modifier in ("Command", "Control"):
                root.bind(f"<{modifier}-Key-{index}>",
                          lambda _e, n=name: self.navigate(n))
        for modifier in ("Command", "Control"):
            root.bind(f"<{modifier}-f>", self.focus_search)
            root.bind(f"<{modifier}-Shift-Key-F>",
                      lambda _e: self.toggle_map_fullscreen())
        root.bind("<Escape>", self.exit_map_fullscreen, add="+")

    # -- barre latérale ----------------------------------------------------
    def section_label(self, parent, text):
        """Titre de section ; en mode rail il est remplacé par un filet."""
        box = tk.Frame(parent, bg=ui.SIDEBAR)
        box.pack(fill="x", padx=ui.SPACE_5, pady=(ui.SPACE_4, ui.SPACE_1))
        label = self.label(box, text, self.theme.small, ui.TEXT_TERTIARY,
                           bg=ui.SIDEBAR)
        label.pack(fill="x")
        rule = tk.Frame(box, bg=ui.BORDER, height=1)
        box._label, box._rule = label, rule
        self.section_boxes.append(box)
        return box

    def build_sidebar(self, parent):
        theme = self.theme
        side = tk.Frame(parent, bg=ui.SIDEBAR, width=SIDEBAR_WIDTH)
        side.pack(side="left", fill="y")
        side.pack_propagate(False)
        self.sidebar = side
        self.section_boxes = []
        head = tk.Frame(side, bg=ui.SIDEBAR)
        self.side_head = head
        head.pack(fill="x", padx=ui.SPACE_4, pady=(ui.SPACE_4, ui.SPACE_3))
        logo = tk.Canvas(head, width=34, height=34, bg=ui.SIDEBAR,
                         highlightthickness=0)
        ui.rounded_rect(logo, 1, 1, 33, 33, 9, fill=ui.INK, outline="")
        logo.create_image(17, 17, image=theme.icon("map", 20, "#FFFFFF"))
        self.side_logo = logo
        self.brand_title = self.label(head, "Web Capture", theme.title,
                                      bg=ui.SIDEBAR)
        self.version_pill = ui.Pill(
            head, theme, text=APP_VERSION, fg=ui.TEXT_SECONDARY,
            bg=ui.SURFACE, border=ui.BORDER_STRONG, radius=ui.RADIUS_PILL,
            height=22, padx=6, font=theme.small, outer=ui.SIDEBAR)
        self.side_toggle = self.button(
            head, kind="ghost", icon="sidebar", padx=8, height=32,
            command=self.toggle_sidebar, bg=ui.SIDEBAR)
        self.tip_for(self.side_toggle, lambda: (
            "Déplier la barre latérale" if self.sidebar_collapsed
            else "Replier la barre latérale"), always=True)
        tk.Frame(side, bg=ui.BORDER, height=1).pack(fill="x")

        # carte du projet courant, en bas (empaquetée d'abord)
        card = tk.Frame(side, bg=ui.SIDEBAR)
        card.pack(side="bottom", fill="x")
        tk.Frame(card, bg=ui.BORDER, height=1).pack(fill="x")
        row = tk.Frame(card, bg=ui.SIDEBAR)
        row.pack(fill="x", padx=ui.SPACE_4, pady=ui.SPACE_3)
        self.card_row = row
        self.project_chip = tk.Canvas(row, width=36, height=36,
                                      bg=ui.SIDEBAR, highlightthickness=0)
        self.project_menu_button = self.button(
            row, kind="ghost", icon="dots", padx=8, height=32,
            command=self.show_card_menu, bg=ui.SIDEBAR)
        texts = tk.Frame(row, bg=ui.SIDEBAR)
        self.card_texts = texts
        self.project_name = self.label(texts, "Aucun projet", theme.bold,
                                       bg=ui.SIDEBAR, width=1)
        self.project_name.pack(fill="x")
        self.project_path = self.label(texts, "Lancez une analyse",
                                       theme.small, ui.TEXT_TERTIARY,
                                       bg=ui.SIDEBAR, width=1)
        self.project_path.pack(fill="x")
        self.pack_card_row(False)
        self.project_chip.bind("<Button-1>", lambda _e: (
            self.show_card_menu() if self.sidebar_collapsed else None))
        self.tip_for(self.project_chip, lambda: (
            f"{self.project_name.cget('text')} — menu du projet"
            if self.sidebar_collapsed else None))

        self.nav_buttons = {}
        for title, entries in NAV_SECTIONS:
            self.section_label(side, title)
            for key, icon, text in entries:
                item = ui.NavItem(side, theme, text, icon,
                                  lambda k=key: self.navigate(k),
                                  bg=ui.SIDEBAR)
                item.pack(fill="x", padx=ui.SPACE_3, pady=1)
                self.nav_buttons[key] = item
                self.tip_for(item, lambda i=item: i.text)
        self.section_label(side, "Projets récents")
        self.recent_box = tk.Frame(side, bg=ui.SIDEBAR)
        self.recent_box.pack(fill="x", padx=ui.SPACE_3)
        self.open_button = ui.NavItem(
            side, theme, "Ouvrir une exploration…", "plus",
            self.open_exploration, bg=ui.SIDEBAR)
        self.open_button.pack(fill="x", padx=ui.SPACE_3, pady=1)
        self.tip_for(self.open_button, lambda: self.open_button.text)
        self.section_label(side, "Aide")
        doc = ui.NavItem(side, theme, "Documentation", "book",
                         self.open_documentation, bg=ui.SIDEBAR)
        doc.set_badge("↗", "text")
        doc.pack(fill="x", padx=ui.SPACE_3, pady=1)
        self.doc_button = doc
        self.tip_for(doc, lambda: doc.text)

    def tip_for(self, widget, text, always=False):
        """Infobulle de la barre latérale, active seulement en mode rail."""
        if always:
            getter = text
        else:
            getter = lambda: text() if self.sidebar_collapsed else None
        ui.attach_tooltip(widget, self.side_tip, getter)

    def pack_card_row(self, collapsed):
        row = self.card_row
        for child in (self.project_chip, self.project_menu_button,
                      self.card_texts):
            child.pack_forget()
        if collapsed:
            self.project_chip.pack(side="top")
        else:
            self.project_chip.pack(side="left")
            self.project_menu_button.pack(side="right")
            self.card_texts.pack(side="left", fill="x", expand=True,
                                 padx=(ui.SPACE_2, 0))

    def sidebar_widgets(self):
        """Éléments de la barre latérale (pour tests et mode rail)."""
        items = [*self.nav_buttons.values(), self.open_button,
                 self.doc_button]
        return items

    def apply_sidebar_mode(self, persist=True):
        """Bascule entre barre complète (256 px) et rail d'icônes (64 px)."""
        collapsed = self.sidebar_collapsed
        compact_pad = ui.SPACE_3
        self.sidebar.configure(width=RAIL_WIDTH if collapsed
                               else SIDEBAR_WIDTH)
        # en-tête : logo, titre, version, bouton de repli
        for child in (self.side_logo, self.brand_title, self.version_pill,
                      self.side_toggle):
            child.pack_forget()
        if collapsed:
            self.side_head.pack_configure(padx=compact_pad)
            self.side_logo.pack(side="top")
            self.side_toggle.pack(side="top", pady=(ui.SPACE_2, 0))
        else:
            self.side_head.pack_configure(padx=ui.SPACE_4)
            self.side_logo.pack(side="left")
            self.brand_title.pack(side="left", padx=(ui.SPACE_2, ui.SPACE_2))
            self.version_pill.pack(side="left")
            self.side_toggle.pack(side="right")
        self.card_row.pack_configure(
            padx=compact_pad if collapsed else ui.SPACE_4)
        self.pack_card_row(collapsed)
        # sections : filet au lieu du titre
        for box in self.section_boxes:
            if collapsed:
                box._label.pack_forget()
                box._rule.pack(fill="x", padx=ui.SPACE_1)
                box.pack_configure(padx=compact_pad)
            else:
                box._rule.pack_forget()
                box._label.pack(fill="x")
                box.pack_configure(padx=ui.SPACE_5)
        for item in self.sidebar_widgets():
            item.set_compact(collapsed)
        self.refresh_recent()
        if persist:
            self.preferences["sidebar_collapsed"] = collapsed
            try:
                remember_sidebar_collapsed(collapsed)
            except (OSError, ValueError, RuntimeError):
                pass   # préférence non mémorisée : l'état reste appliqué

    def toggle_sidebar(self):
        """Replie la barre en rail d'icônes, ou la déplie."""
        self.side_tip.hide()
        self.sidebar_collapsed = not self.sidebar_collapsed
        self.apply_sidebar_mode()

    def open_documentation(self):
        if DOC_PATH.exists():
            webbrowser.open(DOC_PATH.as_uri())

    def recent_paths(self):
        try:
            values = recent_runs()
        except (OSError, ValueError, RuntimeError):
            values = list(self.preferences.get("recent_runs", []))
        return [v for v in values if Path(v).is_dir()][:3]

    def refresh_recent(self):
        """Projets récents : domaine + date ; clic = consultation seule."""
        for child in self.recent_box.winfo_children():
            child.destroy()
        theme = self.theme
        for path in self.recent_paths():
            domain, date = run_identity(path)
            row = tk.Frame(self.recent_box, bg=ui.SIDEBAR, cursor="pointinghand")
            row.pack(fill="x", pady=1)
            chip = tk.Canvas(row, width=28, height=28, bg=ui.SIDEBAR,
                             highlightthickness=0)
            ui.rounded_rect(chip, 1, 1, 27, 27, 14, fill=ui.SURFACE_MUTED,
                            outline=ui.BORDER)
            chip.create_text(14, 14, text=initials(domain),
                             font=theme.small_bold, fill=ui.TEXT_SECONDARY)
            if self.sidebar_collapsed:   # rail : pastille d'initiales seule
                chip.pack(side="top", pady=ui.SPACE_1)
                for widget in (row, chip):
                    widget.bind("<Button-1>",
                                lambda _e, p=path: self.load_exploration(p))
                self.tip_for(chip, lambda d=domain, t=date: f"{d} — {t}")
                continue
            chip.pack(side="left", padx=(ui.SPACE_3, ui.SPACE_2),
                      pady=ui.SPACE_1)
            texts = tk.Frame(row, bg=ui.SIDEBAR)
            texts.pack(side="left", fill="x", expand=True)
            self.label(texts, ui.ellipsize(domain, 24), theme.body,
                       bg=ui.SIDEBAR).pack(fill="x")
            self.label(texts, date, theme.small, ui.TEXT_TERTIARY,
                       bg=ui.SIDEBAR).pack(fill="x")
            for widget in (row, chip, texts, *texts.winfo_children()):
                widget.bind("<Button-1>",
                            lambda _e, p=path: self.load_exploration(p))

    def show_card_menu(self):
        menu = tk.Menu(self.root, tearoff=0)
        has_run = bool(self.run_dir)
        idle = not self.busy
        menu.add_command(label="Afficher le dossier dans le Finder",
                         state="normal" if has_run else "disabled",
                         command=lambda: self.reveal(self.run_dir))
        menu.add_command(label="Copier le chemin",
                         state="normal" if has_run else "disabled",
                         command=lambda: self.copy_path(self.run_dir))
        menu.add_separator()
        menu.add_command(label="Reprendre une exploration…",
                         state="normal" if idle else "disabled",
                         command=self.resume)
        menu.add_command(label="Retenter les problèmes…",
                         state=str(self.retry_button.cget("state")),
                         command=self.retry)
        menu.add_command(label="Ouvrir une exploration…",
                         state="normal" if idle else "disabled",
                         command=self.open_exploration)
        self.card_menu = menu
        button = (self.project_chip if self.sidebar_collapsed
                  else self.project_menu_button)
        try:
            menu.tk_popup(button.winfo_rootx(),
                          button.winfo_rooty() + button.winfo_height())
        finally:
            menu.grab_release()

    # -- fil d'Ariane, en-tête de page, bandeau d'état ------------------------
    def build_topbar(self, parent):
        theme = self.theme
        bar = tk.Frame(parent, bg=ui.SURFACE, height=56)
        bar.pack(fill="x")
        bar.pack_propagate(False)
        tk.Frame(parent, bg=ui.BORDER, height=1).pack(fill="x")
        inner = tk.Frame(bar, bg=ui.SURFACE)
        inner.pack(fill="both", expand=True, padx=ui.SPACE_6)
        self.sidebar_toggle = self.button(
            inner, kind="ghost", icon="sidebar", padx=8, height=32,
            command=self.toggle_sidebar, bg=ui.SURFACE)
        self.crumb_bar = inner
        self.crumb_home = None
        self.crumb_domain = None
        self.crumb_page = None
        self._crumb_key = None
        self.crumb_home = self._crumb_link(
            "home", None, lambda: self.navigate("configure"), "Accueil")
        self.rebuild_breadcrumb()

    def _crumb_link(self, icon, text, command, name):
        """Élément cliquable du fil : curseur main, survol, clavier."""
        theme = self.theme
        if icon:
            label = tk.Label(
                self.crumb_bar, image=theme.icon(icon, 18, ui.TEXT_SECONDARY),
                bg=ui.SURFACE, cursor="pointinghand", takefocus=1)
            hover = theme.icon(icon, 18, ui.INK)
            normal = theme.icon(icon, 18, ui.TEXT_SECONDARY)
            enter = lambda _e: label.configure(image=hover)
            leave = lambda _e: label.configure(image=normal)
        else:
            label = tk.Label(
                self.crumb_bar, text=text, font=theme.body,
                fg=ui.TEXT_SECONDARY, bg=ui.SURFACE, cursor="pointinghand",
                takefocus=1)
            underlined = theme.body.copy()
            underlined.configure(underline=True)
            enter = lambda _e: label.configure(fg=ui.INK, font=underlined)
            leave = lambda _e: label.configure(fg=ui.TEXT_SECONDARY,
                                               font=theme.body)
        label._crumb_name = name
        label._crumb_command = command
        label.bind("<Enter>", enter)
        label.bind("<Leave>", leave)
        label.bind("<FocusIn>", enter)
        label.bind("<FocusOut>", leave)
        label.bind("<Button-1>", lambda _e: command())
        for key in ("<Return>", "<space>"):
            label.bind(key, lambda _e: command())
        label.pack(side="left")
        return label

    def rebuild_breadcrumb(self):
        """Reconstruit le fil : ⌂ › Web Capture › [domaine ›] Page."""
        theme = self.theme
        domain = self.project_domain() if hasattr(self, "records") else ""
        title = PAGE_TEXT[self.page][0] if getattr(self, "page", None) in \
            PAGE_TEXT else ""
        key = (domain, title)
        if key == self._crumb_key:
            return
        self._crumb_key = key
        for child in self.crumb_bar.pack_slaves():
            if child is not self.sidebar_toggle and child is not \
                    self.crumb_home:
                child.destroy()

        def sep():
            label = tk.Label(self.crumb_bar, image=theme.icon(
                "chevron-right", 14, ui.TEXT_TERTIARY), bg=ui.SURFACE)
            label._crumb_name = "sep"
            label.pack(side="left", padx=ui.SPACE_1)

        sep()
        self._crumb_link(None, "Web Capture",
                         lambda: self.navigate("configure"), "app")
        self.crumb_domain = None
        if domain:
            sep()
            self.crumb_domain = self._crumb_link(
                None, ui.ellipsize(domain, 40),
                lambda: self.navigate("map"), "domain")
        sep()
        self.crumb_page = tk.Label(
            self.crumb_bar, text=title, font=theme.bold, fg=ui.INK,
            bg=ui.SURFACE_MUTED, padx=ui.SPACE_2, pady=2)
        self.crumb_page._crumb_name = "page"
        self.crumb_page.pack(side="left")

    def breadcrumb_items(self):
        """Libellés du fil dans l'ordre d'affichage (« › » pour séparateur,
        « ⌂ » pour l'accueil)."""
        items = []
        for child in self.crumb_bar.pack_slaves():
            name = getattr(child, "_crumb_name", None)
            if name == "sep":
                items.append("›")
            elif name == "Accueil":
                items.append("⌂")
            elif name:
                items.append(child.cget("text"))
        return items

    def build_header(self, parent):
        theme = self.theme
        header = tk.Frame(parent, bg=ui.SURFACE)
        header.pack(fill="x", padx=ui.SPACE_6, pady=(ui.SPACE_4, ui.SPACE_2))
        actions = tk.Frame(header, bg=ui.SURFACE)
        actions.pack(side="right", anchor="s")
        left = tk.Frame(header, bg=ui.SURFACE)
        left.pack(side="left", fill="x", expand=True, anchor="w")
        self.page_title = self.label(left, "", theme.page_title)
        self.page_title.pack(fill="x")
        self.page_subtitle = self.label(
            left, "", theme.body, ui.TEXT_SECONDARY, width=1)
        self.page_subtitle.pack(fill="x", pady=(ui.SPACE_1, 0))
        self.header_actions = actions
        self.search_field = ui.SearchField(
            actions, theme, self.search, "Rechercher", width=240)
        self.search_field.entry.bind("<Return>", self.search_return)
        self.project_button = self.button(
            actions, "Ouvrir le projet", self.show_project_menu,
            kind="secondary", caret=True, height=40, state="disabled")
        self.stop_button = self.button(
            actions, "Arrêter", self.request_stop, kind="secondary",
            icon="stop", height=40, state="disabled")
        self.start_button = self.button(
            actions, "Analyser", self.start, kind="primary", icon="play",
            height=40)
        self.search_field.pack(side="left", padx=(0, ui.SPACE_2))
        self.project_button.pack(side="left", padx=(0, ui.SPACE_2))
        self.start_button.pack(side="left")
        self.search_visible = True
        self.stop_visible = False

        menu = tk.Menu(self.root, tearoff=0)
        menu.add_command(label="Carte interactive (HTML)",
                         command=self.open_project_html)
        menu.add_command(label="Dans Figma", command=self.open_project_figma)
        menu.add_separator()
        menu.add_command(label="Modifier le lien Figma…",
                         command=self.edit_figma_link)
        menu.add_command(label="Oublier le lien Figma",
                         command=self.forget_figma_link)
        menu.add_separator()
        menu.add_command(label="Afficher le dossier de l’exploration",
                         command=lambda: self.reveal(self.run_dir))
        self.project_menu = menu

    def build_strip(self, parent):
        theme = self.theme
        strip = tk.Frame(parent, bg=ui.SURFACE)
        strip.pack(fill="x", padx=ui.SPACE_6, pady=(ui.SPACE_1, 0))
        row = tk.Frame(strip, bg=ui.SURFACE)
        row.pack(fill="x")
        self.progress = ttk.Progressbar(row, length=240)
        self.progress.pack(side="right", pady=ui.SPACE_1)
        self.label(row, "", theme.bold, textvariable=self.phase, width=1
                   ).pack(side="left", fill="x", expand=True)
        row = tk.Frame(strip, bg=ui.SURFACE)
        row.pack(fill="x")
        self.label(row, "", theme.small, ui.TEXT_TERTIARY,
                   textvariable=self.current, width=48, anchor="e"
                   ).pack(side="right")
        self.label(row, "", theme.small, ui.TEXT_SECONDARY,
                   textvariable=self.status, width=1
                   ).pack(side="left", fill="x", expand=True)

    def build_banners(self):
        """Bandeaux intégrés (jamais de fenêtre modale) : notices, lecture
        seule, validation, lien Figma, pont Figma."""
        theme, host = self.theme, self.banner_host
        self.notice_frame = tk.Frame(host, bg=ui.SURFACE)
        self.approval_frame = tk.Frame(
            host, bg=ui.SURFACE, highlightthickness=1,
            highlightbackground=ui.ACCENT_BORDER)
        self.readonly_frame = tk.Frame(
            host, bg=ui.INFO_SOFT, highlightthickness=1,
            highlightbackground=ui.INFO)
        self.readonly_label = tk.Label(
            self.readonly_frame, text=f"ⓘ  {READONLY_TEXT}", bg=ui.INFO_SOFT,
            fg=ui.INFO, font=theme.bold, anchor="w")
        self.readonly_label.pack(side="left", padx=ui.SPACE_3, pady=ui.SPACE_2)
        self.consult_resume_button = self.button(
            self.readonly_frame, "Reprendre cette exploration",
            self.resume_consulted, kind="secondary", height=32,
            icon="refresh", bg=ui.INFO_SOFT)
        self.consult_resume_button.pack(side="right", padx=ui.SPACE_2,
                                        pady=ui.SPACE_1)
        self.capture_confirm_frame = tk.Frame(
            host, bg=ui.INFO_SOFT, highlightthickness=1,
            highlightbackground=ui.INFO)
        self.link_panel = tk.Frame(
            host, bg=ui.SURFACE, highlightthickness=1,
            highlightbackground=ui.BORDER_STRONG)
        self.bridge_panel = tk.Frame(
            host, bg=ui.SURFACE, highlightthickness=1,
            highlightbackground=ui.ACCENT_BORDER)
        self.banner_order = [
            self.notice_frame, self.readonly_frame,
            self.capture_confirm_frame, self.link_panel,
            self.bridge_panel, self.approval_frame,
        ]

    def show_banner(self, frame):
        self.banner_visible.add(frame)
        self.layout_banners()

    def hide_banner(self, frame):
        self.banner_visible.discard(frame)
        self.layout_banners()

    def layout_banners(self):
        for frame in self.banner_order:
            frame.pack_forget()
        for frame in self.banner_order:
            if frame in self.banner_visible:
                frame.pack(in_=self.banner_host, fill="x",
                           pady=(ui.SPACE_2, 0))

    # -- navigation et en-tête dynamique ----------------------------------
    def navigate(self, name):
        if name not in self.pages:
            return
        self.nav_active = name
        for key, item in self.nav_buttons.items():
            item.set_active(key == name)
        self.show_page(name)
        if name == "configure":
            self.url_dropdown.focus_set()

    def show_page(self, name):
        if name != "map":
            self.exit_map_fullscreen()
        self.page = name
        for frame in self.pages.values():
            frame.pack_forget()
        self.pages[name].pack(fill="both", expand=True)
        if name in {"map", "history"}:
            self.inspector.frame.pack(side="right", fill="y",
                                      padx=(ui.SPACE_4, 0),
                                      before=self.content)
        else:
            self.inspector.frame.pack_forget()
        self.refresh_chrome()
        if name == "diagnostics":
            self.refresh_details()
        elif name == "gallery":
            self.refresh_gallery()

    def project_domain(self):
        for record in self.records[:1]:
            host = urlsplit(record["url"]).hostname
            if host:
                return host
        if self.run_dir:
            return self.run_dir.parent.name
        try:
            return urlsplit(self.url.get().strip()).hostname or ""
        except ValueError:
            return ""

    def refresh_chrome(self):
        """Titre, fil d'Ariane, recherche, carte du projet, pastilles."""
        title, subtitle = PAGE_TEXT[self.page]
        self.page_title.configure(text=title)
        self.page_subtitle.configure(text=subtitle)
        domain = self.project_domain()
        self.rebuild_breadcrumb()
        # recherche contextuelle (⌘F)
        wanted = self.page in SEARCH_PAGES
        if wanted:
            variable = self.map.search if self.page == "map" else self.search
            if self.search_field._variable is not variable:
                self.search_field.bind_variable(
                    variable, SEARCH_PAGES[self.page])
            else:
                self.search_field.hint.configure(
                    text=SEARCH_PAGES[self.page])
        if wanted and not self.search_visible:
            self.search_field.pack(side="left", padx=(0, ui.SPACE_2),
                                   before=self.project_button)
        elif not wanted and self.search_visible:
            self.search_field.pack_forget()
        self.search_visible = wanted
        # carte du projet courant
        signature = (domain, str(self.run_dir))
        if signature != getattr(self, "_chrome_sig", None):
            self._chrome_sig = signature
            self.project_chip.delete("all")
            ui.rounded_rect(self.project_chip, 1, 1, 35, 35, 18,
                            fill=ui.SURFACE_MUTED, outline=ui.BORDER)
            self.project_chip.create_text(
                18, 18, text=initials(domain) if self.run_dir else "··",
                font=self.theme.small_bold, fill=ui.TEXT_SECONDARY)
        if self.run_dir:
            self.project_name.configure(text=domain or "Exploration")
            self.project_path.configure(text=self.run_dir.name)
        else:
            self.project_name.configure(text="Aucun projet")
            self.project_path.configure(text="Lancez une analyse")
        # pastilles de la barre latérale
        live = self.busy and self.operation == "crawl"
        self.nav_buttons["map"].set_badge(
            "En cours" if live else "Prêt", "live" if live else "ok")
        problems = sum(r["status"] in PROBLEM_STATUSES for r in self.records)
        self.nav_buttons["history"].set_badge(
            str(len(self.records)) if self.records else "", "pill")
        self.nav_buttons["diagnostics"].set_badge(
            str(problems) if problems else "", "pill")

    def focus_search(self, _event=None):
        if self.page not in SEARCH_PAGES:
            self.navigate("history")
        self.search_field.focus_entry()
        return "break"

    def search_return(self, _event=None):
        if self.page == "map":
            self.map.next_match()

    def refresh_header_actions(self):
        """« Arrêter » n'apparaît que pendant une exploration."""
        show = self.busy and self.operation == "crawl"
        if show and not self.stop_visible:
            self.stop_button.pack(side="left", padx=(0, ui.SPACE_2),
                                  before=self.start_button)
        elif not show and self.stop_visible:
            self.stop_button.pack_forget()
        self.stop_visible = show

    # -- page Configurer -------------------------------------------------
    def setting_row(self, parent, title, description):
        """Ligne « libellé + description | contrôle » séparée par un filet."""
        tk.Frame(parent, bg=ui.BORDER, height=1).pack(fill="x")
        grid = tk.Frame(parent, bg=ui.SURFACE)
        grid.pack(fill="x", pady=ui.SPACE_3)
        grid.columnconfigure(0, minsize=300)
        grid.columnconfigure(1, weight=1)
        left = tk.Frame(grid, bg=ui.SURFACE)
        left.grid(row=0, column=0, sticky="nw", padx=(0, ui.SPACE_5))
        self.label(left, title, self.theme.bold).pack(fill="x")
        self.label(left, description, self.theme.body, ui.TEXT_SECONDARY,
                   wraplength=290).pack(fill="x", pady=(2, 0))
        control = tk.Frame(grid, bg=ui.SURFACE)
        control.grid(row=0, column=1, sticky="w")
        return control

    def switch_row(self, parent, title, description, variable, caption):
        control = self.setting_row(parent, title, description)
        ui.Switch(control, variable, bg=ui.SURFACE).pack(side="left")
        self.label(control, caption, self.theme.body).pack(
            side="left", padx=(ui.SPACE_2, 0))

    def build_configure(self, parent):
        theme = self.theme
        scroll = ui.ScrollFrame(parent, bg=ui.SURFACE)
        body = scroll.body
        pad = tk.Frame(body, bg=ui.SURFACE)
        pad.pack(fill="x", padx=(0, ui.SPACE_4))

        self.label(pad, "Site à explorer", theme.title).pack(
            fill="x", pady=(0, ui.SPACE_2))
        control = self.setting_row(
            pad, "Adresse du site",
            "Page de départ de l’exploration (http ou https).")
        self.url_dropdown = ttk.Combobox(
            control, textvariable=self.url, width=46,
            values=self.preferences["url_history"], height=12)
        self.url_dropdown.pack(side="left")
        self.url_dropdown.bind("<Return>", lambda _e: self.start())

        control = self.setting_row(
            pad, "Dossier des résultats",
            "Où sont enregistrés captures, manifeste et diagnostics.")
        self.output_dropdown = ttk.Combobox(
            control, textvariable=self.output, width=36,
            values=self.preferences["output_history"], height=12)
        self.output_dropdown.pack(side="left")
        self.output_dropdown.bind(
            "<<ComboboxSelected>>",
            lambda _: self.remember(directory=self.output.get()))
        self.button(control, "Parcourir…", self.browse, height=36,
                    icon="folder").pack(side="left", padx=(ui.SPACE_2, 0))

        control = self.setting_row(pad, "Profil",
                                   "Appareil simulé pour les captures.")
        ui.Segmented(control, theme, self.device,
                     (("desktop", "Ordinateur"), ("mobile", "Mobile")),
                     bg=ui.SURFACE).pack(side="left")
        control = self.setting_row(
            pad, "Taille de la fenêtre",
            "Largeur × hauteur en pixels ; vide = valeurs du profil.")
        ttk.Entry(control, textvariable=self.viewport_width, width=8
                  ).pack(side="left")
        self.label(control, "×", theme.body, ui.TEXT_SECONDARY).pack(
            side="left", padx=ui.SPACE_2)
        ttk.Entry(control, textvariable=self.viewport_height, width=8
                  ).pack(side="left")

        self.label(pad, "Réglages avancés", theme.title).pack(
            fill="x", pady=(ui.SPACE_5, ui.SPACE_2))
        control = self.setting_row(pad, "Limite de pages",
                                   "Nombre maximal de pages analysées.")
        ttk.Entry(control, textvariable=self.maximum, width=8).pack(side="left")
        control = self.setting_row(pad, "Délai minimal",
                                   "Pause entre deux requêtes, en secondes.")
        ttk.Entry(control, textvariable=self.delay, width=8).pack(side="left")
        control = self.setting_row(
            pad, "Nouvelles tentatives",
            "0 à 5 essais supplémentaires par page en échec.")
        ttk.Spinbox(control, textvariable=self.retries, from_=0, to=5,
                    width=5, state="readonly").pack(side="left")
        self.switch_row(pad, "Sitemap", "Complète les liens trouvés avec le "
                        "sitemap du site.", self.use_sitemap,
                        "Lire le sitemap du site")
        self.switch_row(pad, "robots.txt", "Désactiver exige une "
                        "confirmation à chaque lancement.", self.robots,
                        "Respecter robots.txt")
        self.switch_row(
            pad, "Capture dégradée", "Capturer aussi les pages en erreur "
            "serveur, avec un statut distinct.", self.capture_http,
            "Capturer les pages en erreur serveur")
        control = self.setting_row(
            pad, "Reprendre une exploration",
            "Poursuivre depuis un dossier contenant manifest.json.")
        self.resume_button = self.button(
            control, "Reprendre…", self.resume, icon="refresh", height=36)
        self.resume_button.pack(side="left")
        control = self.setting_row(
            pad, "Retenter les problèmes",
            "Relance les pages en erreur ou bloquées (la sélection de "
            "Pages, sinon toutes).")
        self.retry_button = self.button(
            control, "Retenter les problèmes…", self.retry, height=36,
            state="disabled")
        self.retry_button.pack(side="left")
        tk.Frame(pad, bg=ui.BORDER, height=1).pack(fill="x")
        self.label(
            pad, "Profondeur, domaines autorisés, chemins inclus/exclus et "
            "paramètres d’URL : non encore pris en charge par le moteur.",
            theme.small, ui.TEXT_TERTIARY, wraplength=640
        ).pack(fill="x", pady=ui.SPACE_3)
        return scroll

    # -- page Cartographie -----------------------------------------------
    def build_map_page(self, parent):
        page = tk.Frame(parent, bg=ui.SURFACE)
        stats = tk.Frame(page, bg=ui.SURFACE)
        stats.pack(fill="x")
        self.chips = {}
        for column, (key, caption) in enumerate((
            ("discovered", "Découvertes"), ("captures", "Captures"),
            ("errors", "Erreurs"), ("excluded", "Exclusions"),
        )):
            stats.columnconfigure(column, weight=1, uniform="stat")
            card = ui.StatCard(stats, self.theme, caption)
            card.grid(row=0, column=column, sticky="ew",
                      padx=(0 if column == 0 else ui.SPACE_2, 0))
            self.chips[key] = card
        card = ui.Card(page, outer=ui.SURFACE, expand=True)
        card.pack(fill="both", expand=True, pady=(ui.SPACE_3, 0))
        self.map = MapView(self, card.body)
        self.map.frame.pack(fill="both", expand=True)
        self.canvas = self.map.canvas
        return page

    # -- plein écran de la carte -----------------------------------------
    def map_fullscreen_groups(self):
        """Parents dont certains enfants sont masqués en plein écran."""
        page = self.pages["map"]
        keep_main = {self.body_row}
        card = self.map.frame.master.master      # Card contenant la carte
        return (
            (self.main, [w for w in self.main.pack_slaves()
                         if w not in keep_main]),
            (self.body_row, [self.inspector.frame]),
            (page, [w for w in page.pack_slaves()
                    if w is not card]),
        )

    def toggle_map_fullscreen(self):
        if self.map_fullscreen:
            self.exit_map_fullscreen()
        elif self.page == "map":
            self.enter_map_fullscreen()

    def enter_map_fullscreen(self):
        """La carte occupe toute la partie droite : seule la barre latérale
        reste. L'inspecteur est masqué ; la sélection reste active."""
        if self.map_fullscreen or self.page != "map":
            return
        saved = []
        for parent, hidden in self.map_fullscreen_groups():
            slaves = parent.pack_slaves()
            infos = {w: w.pack_info() for w in slaves}
            saved.append((parent, slaves, infos))
            for widget in hidden:
                widget.pack_forget()
        body_info = self.body_row.pack_info()
        self.body_row.pack_configure(padx=0, pady=0)
        self.map_fullscreen = {"saved": saved, "body": body_info}
        self.map.set_fullscreen(True)
        self.root.after_idle(self.refit_map)

    def exit_map_fullscreen(self, _event=None):
        state = self.map_fullscreen
        if not state:
            return
        self.map_fullscreen = None
        for parent, slaves, infos in state["saved"]:
            for widget in slaves:
                widget.pack_forget()
            for widget in slaves:
                options = dict(infos[widget])
                options.pop("in", None)
                widget.pack(**options)
        self.map.set_fullscreen(False)
        self.root.after_idle(self.refit_map)

    def refit_map(self):
        self.root.update_idletasks()
        self.map.fit()

    # -- pages Pages et Diagnostics --------------------------------------
    def category_tabs(self, parent):
        tabs = ui.Segmented(parent, self.theme, self.category,
                            CATEGORY_TABS, bg=ui.SURFACE)
        self.tab_bars.append(tabs)
        return tabs

    def build_history(self, parent):
        page = tk.Frame(parent, bg=ui.SURFACE)
        bar = tk.Frame(page, bg=ui.SURFACE)
        bar.pack(fill="x", pady=(0, ui.SPACE_3))
        self.category_tabs(bar).pack(side="left")
        self.label(bar, "", self.theme.small, ui.TEXT_TERTIARY,
                   textvariable=self.counts, anchor="e", width=1
                   ).pack(side="left", fill="x", expand=True,
                          padx=(ui.SPACE_3, 0))
        card = ui.Card(page, outer=ui.SURFACE, expand=True)
        card.pack(fill="both", expand=True)
        self.history = ui.RichTable(card.body, self.theme,
                                    on_action=self.open_row_capture)
        self.history.retry_state = self.row_capture_action
        self.history.on_retry = self.request_capture_row
        self.history.pack(fill="both", expand=True)
        self.history.bind("<<TreeviewSelect>>", self.select_history)
        self.history.bind("<Double-1>", self.open_selected)
        self.history.bind("<Return>", self.open_selected)
        self.empty_history = tk.Label(
            self.history.canvas, bg=ui.SURFACE, fg=ui.TEXT_SECONDARY,
            font=self.theme.body, justify="center")
        return page

    def request_capture_row(self, iid):
        try:
            self.request_capture(record_key(self.records[int(iid)]))
        except (ValueError, IndexError):
            pass

    def open_row_capture(self, iid):
        self.open_capture(self.records[int(iid)])

    def build_diagnostics(self, parent):
        page = tk.Frame(parent, bg=ui.SURFACE)
        bar = tk.Frame(page, bg=ui.SURFACE)
        bar.pack(fill="x", pady=(0, ui.SPACE_3))
        self.category_tabs(bar).pack(side="left")
        self.button(bar, "Copier les détails", self.copy_details,
                    icon="copy", height=36).pack(side="right")
        card = ui.Card(page, outer=ui.SURFACE, expand=True)
        card.pack(fill="both", expand=True)
        holder = tk.Frame(card.body, bg=ui.SURFACE)
        holder.pack(fill="both", expand=True)
        self.details = tk.Text(
            holder, wrap="word", state="disabled", bg=ui.SURFACE,
            fg=ui.INK, font=self.theme.body, relief="flat", borderwidth=0,
            padx=ui.SPACE_4, pady=ui.SPACE_3, highlightthickness=0,
        )
        scroll = ui.ThinScrollbar(holder, command=self.details.yview)
        self.details.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.details.pack(fill="both", expand=True)
        return page

    # -- page Galerie ------------------------------------------------------
    def build_gallery(self, parent):
        theme = self.theme
        page = tk.Frame(parent, bg=ui.SURFACE)
        card = ui.Card(page, outer=ui.SURFACE)
        card.pack(fill="x")
        inner = tk.Frame(card.body, bg=ui.SURFACE)
        inner.pack(fill="x", padx=ui.SPACE_5, pady=ui.SPACE_5)
        self.label(inner, "Galerie des captures", theme.title).pack(fill="x")
        self.label(inner, "Une page HTML autonome (gallery.html) générée "
                   "avec les captures : grille, aperçus et architecture du "
                   "site, à ouvrir dans le navigateur.", theme.body,
                   ui.TEXT_SECONDARY, wraplength=620).pack(
            fill="x", pady=(ui.SPACE_1, ui.SPACE_3))
        self.gallery_info = self.label(inner, "", theme.body)
        self.gallery_info.pack(fill="x", pady=(0, ui.SPACE_3))
        row = tk.Frame(inner, bg=ui.SURFACE)
        row.pack(fill="x")
        self.gallery_button = self.button(
            row, "Ouvrir la galerie", self.open_gallery, kind="primary",
            icon="image", state="disabled")
        self.gallery_button.pack(side="left")
        self.gallery_reveal_button = self.button(
            row, "Afficher dans le Finder", self.reveal_gallery,
            icon="folder", state="disabled")
        self.gallery_reveal_button.pack(side="left", padx=ui.SPACE_2)
        return page

    def gallery_path(self):
        return (self.run_dir / "gallery.html") if self.run_dir else None

    def refresh_gallery(self):
        path = self.gallery_path()
        if path and path.exists():
            self.gallery_info.configure(
                text=f"Galerie disponible : {path}", fg=ui.SUCCESS)
        elif self.run_dir:
            self.gallery_info.configure(
                text="Aucune galerie dans ce dossier : elle est créée par "
                "les captures (reprenez l’exploration pour la générer).",
                fg=ui.TEXT_SECONDARY, wraplength=620)
        else:
            self.gallery_info.configure(
                text="Aucune exploration chargée.", fg=ui.TEXT_SECONDARY)
        self.set_busy(self.busy)

    def reveal_gallery(self):
        path = self.gallery_path()
        if path and path.exists():
            self.reveal(path)

    def build_console(self, parent):
        frame = tk.Frame(parent, bg=ui.SURFACE)
        frame.pack(side="bottom", fill="x")
        tk.Frame(frame, bg=ui.BORDER, height=1).pack(fill="x")
        self.console_open = False
        bar = tk.Frame(frame, bg=ui.SURFACE)
        bar.pack(fill="x", padx=ui.SPACE_6, pady=ui.SPACE_1)
        self.console_button = self.button(
            bar, "Console", self.toggle_console, kind="ghost",
            icon="chevron-up", height=28, padx=8, font=self.theme.small_bold,
            bg=ui.SURFACE)
        self.console_button.pack(side="left")
        self.console_body = tk.Frame(frame, bg=ui.CONSOLE_BG, height=140,
                                     highlightthickness=1,
                                     highlightbackground=ui.BORDER)
        self.console_body.pack_propagate(False)
        scroll = ui.ThinScrollbar(self.console_body)
        scroll.pack(side="right", fill="y")
        self.logs = tk.Text(
            self.console_body, state="disabled", bg=ui.CONSOLE_BG,
            fg=ui.CONSOLE_FG, font=self.theme.mono, relief="flat",
            borderwidth=0, highlightthickness=0, padx=ui.SPACE_2,
            pady=ui.SPACE_2, yscrollcommand=scroll.set, wrap="word",
        )
        scroll.configure(command=self.logs.yview)
        self.logs.pack(fill="both", expand=True)

    def toggle_console(self):
        self.console_open = not self.console_open
        if self.console_open:
            self.console_body.pack(fill="x", padx=ui.SPACE_6,
                                   pady=(0, ui.SPACE_2))
        else:
            self.console_body.pack_forget()
        self.console_button.configure(
            icon="chevron-down" if self.console_open else "chevron-up")

    # ------------------------------------------------------------------
    # Messages, journal, préférences
    # ------------------------------------------------------------------
    def append_log(self, text):
        self.logs.configure(state="normal")
        self.logs.insert("end", text + "\n")
        if int(self.logs.index("end-1c").split(".")[0]) > 2400:
            self.logs.delete("1.0", "501.0")
        self.logs.see("end")
        self.logs.configure(state="disabled")

    def show_notice(self, kind, message):
        """Bandeau de message intégré (texte + glyphe, jamais couleur seule)."""
        background, foreground, glyph = NOTICE_COLORS[kind]
        for child in self.notice_frame.winfo_children():
            child.destroy()
        box = tk.Frame(self.notice_frame, bg=background)
        box.pack(fill="x")
        tk.Label(
            box, text=f"{glyph}  {message}", bg=background, fg=foreground,
            font=self.theme.body, anchor="w", justify="left",
            wraplength=720,
        ).pack(side="left", fill="x", expand=True, padx=ui.SPACE_3,
               pady=ui.SPACE_2)
        self.button(box, "Fermer", self.hide_notice, kind="ghost",
                    height=28, padx=8, font=self.theme.small_bold,
                    bg=background).pack(side="right", padx=ui.SPACE_2)
        self.show_banner(self.notice_frame)
        self.notice_text = message

    def hide_notice(self):
        for child in self.notice_frame.winfo_children():
            child.destroy()
        self.hide_banner(self.notice_frame)

    def remember(self, **values):
        try:
            self.preferences = remember_choices(**values)
            self.url_dropdown.configure(
                values=self.preferences["url_history"]
            )
            self.output_dropdown.configure(
                values=self.preferences["output_history"]
            )
        except (OSError, ValueError, RuntimeError) as exc:
            LOGGER.exception("Préférences non enregistrées")
            self.append_log(redact_text(str(exc)))

    def browse(self):
        selected = filedialog.askdirectory(parent=self.root)
        if selected:
            self.output.set(selected)
            self.remember(directory=selected)

    def set_busy(self, busy):
        self.busy = busy
        state = "disabled" if busy or self.closing else "normal"
        edit_state = ("disabled" if busy or self.closing or self.readonly
                      else "normal")
        self.start_button.configure(state=edit_state)
        self.resume_button.configure(state=state)
        self.consult_resume_button.configure(
            state="disabled" if self.consult_future else state)
        self.open_button.configure(state=state)
        self.stop_button.configure(
            state="normal"
            if busy and self.operation in {"crawl", "capture"}
            else "disabled"
        )
        self.retry_button.configure(
            state="normal"
            if not busy and not self.closing and not self.readonly and any(
                r["status"] in PROBLEM_STATUSES for r in self.records
            ) else "disabled"
        )
        idle = not busy and not self.closing and bool(self.run_dir)
        has_shot = any(r.get("screenshot") for r in self.records)
        figma_state = "normal" if idle and has_shot else "disabled"
        web_state = "normal" if idle and self.records else "disabled"
        project_state = "normal" if self.project_ready() else "disabled"
        self.project_button.configure(state=project_state)
        self.figma_open_button.configure(state=project_state)
        self.figma_prepare_button.configure(state=figma_state)
        self.web_create_button.configure(state=web_state)
        gallery = self.gallery_path()
        gallery_ready = bool(idle and gallery and gallery.exists())
        self.gallery_button.configure(
            state=state if self.readonly else (
                "normal" if gallery_ready else "disabled"))
        self.gallery_reveal_button.configure(
            state="normal" if gallery_ready else "disabled")
        self.refresh_header_actions()
        self.refresh_chrome()
        self.refresh_capture_buttons()

    # ------------------------------------------------------------------
    # Retenter la capture (carte et liste)
    # ------------------------------------------------------------------
    def record_for(self, url):
        """Enregistrement courant d'une page (clé ou URL), sinon None."""
        index = self.key_index.get(url)
        if index is None:
            index = self.url_index.get(url)
        return self.records[index] if index is not None else None

    def capture_action(self, record):
        """État du bouton : None (absent) ou {state, tip, error}.

        state : enabled, disabled, running, queued. Le texte `tip` est
        toujours fourni : l'état ne repose jamais sur la couleur seule.
        """
        if not record or not self.run_dir:
            return None
        state, reason = capture_retry_state(record)
        if state is None:
            return None
        key = record_key(record)
        error = self.capture_errors.get(key, "")
        action = {"state": "enabled", "tip": reason, "error": error,
                  "key": key}
        if state == "disabled":
            action.update(state="disabled", tip=reason)
        elif key in self.capture_running:
            action.update(state="running", tip="Capture en cours")
        elif key in self.capture_queue:
            action.update(state="queued", tip="En attente de capture")
        elif self.closing:
            action.update(state="disabled", tip="Fermeture en cours")
        elif self.busy and self.operation != "capture":
            action.update(state="disabled", tip="Une opération est en cours")
        elif self.readonly and self.consult_future:
            action.update(
                state="disabled",
                tip="Reprise indisponible : exploration d’une version "
                    "plus récente.")
        return action

    def refresh_capture_buttons(self):
        """Redessine les boutons de la carte et de la liste."""
        try:
            self.map.schedule()
            self.history.refresh()
            self.inspector.refresh_capture()
        except (AttributeError, tk.TclError):
            pass    # appelé pendant la construction ou la fermeture

    def row_capture_action(self, iid):
        try:
            return self.capture_action(self.records[int(iid)])
        except (ValueError, IndexError):
            return None

    def request_capture(self, url):
        """Clic sur « Retenter la capture » : met la page en file."""
        record = self.record_for(url)
        action = self.capture_action(record)
        if not action or action["state"] != "enabled":
            return False
        key = action["key"]
        self.capture_errors.pop(key, None)
        self.capture_queue.append(key)
        self.refresh_capture_buttons()
        if self.readonly:
            self.show_capture_confirm()
        else:
            self.schedule_capture_flush()
        return True

    def schedule_capture_flush(self):
        """Regroupe les clics rapprochés dans une même opération."""
        if self.capture_job is None:
            self.capture_job = self.root.after(
                self.CAPTURE_BATCH_MS, self.flush_capture_queue)

    def flush_capture_queue(self, confirmed=False):
        if self.capture_job is not None:
            try:
                self.root.after_cancel(self.capture_job)
            except tk.TclError:
                pass
            self.capture_job = None
        if not self.capture_queue or self.closing or self.busy:
            return      # `finished` relance la file restante
        if self.readonly and not confirmed:
            self.show_capture_confirm()
            return
        urls, self.capture_queue = list(self.capture_queue), []
        self.capture_running = set(urls)
        self.resume_directory(self.run_dir, capture_only_urls=urls)
        if self.operation != "capture":     # reprise refusée ou impossible
            self.capture_running = set()
        self.refresh_capture_buttons()

    def show_capture_confirm(self):
        frame = self.capture_confirm_frame
        if not frame.winfo_children():
            tk.Label(
                frame, text="Cette action modifie l’exploration (nouvelle "
                "capture). Passer en mode reprise ?", bg=ui.INFO_SOFT,
                fg=ui.INFO, font=self.theme.bold, anchor="w",
            ).pack(side="left", padx=ui.SPACE_3, pady=ui.SPACE_2)
            self.button(frame, "Annuler",
                        lambda: self.answer_capture_confirm(False),
                        kind="secondary", height=32, bg=ui.INFO_SOFT
                        ).pack(side="right", padx=ui.SPACE_2, pady=ui.SPACE_1)
            self.button(frame, "Passer en mode reprise",
                        lambda: self.answer_capture_confirm(True),
                        kind="primary", height=32, bg=ui.INFO_SOFT
                        ).pack(side="right", padx=ui.SPACE_2, pady=ui.SPACE_1)
        self.show_banner(frame)

    def answer_capture_confirm(self, accepted):
        self.hide_banner(self.capture_confirm_frame)
        if accepted:
            self.flush_capture_queue(confirmed=True)
        else:
            self.capture_queue.clear()
            self.refresh_capture_buttons()

    @staticmethod
    def capture_error_text(record):
        """Erreur assainie et courte d'un enregistrement sans capture."""
        text = redact_text(str((record or {}).get("error") or ""))
        lines = [line.strip() for line in text.splitlines() if line.strip()]
        return ui.ellipsize(" · ".join(lines[:2]), 300)

    def finish_capture(self, event):
        """Fin d'une opération « capture » : aperçu affiché ou erreur."""
        batch, self.capture_running = self.capture_running, set()
        stopped = bool(event.get("stopped"))
        failures = 0
        for key in sorted(batch):
            record = self.record_for(key)
            if record and record.get("screenshot"):
                self.capture_errors.pop(key, None)
                self.adopt_capture(record)
                continue
            failures += 1
            message = (self.capture_error_text(record)
                       or "Capture non réalisée.")
            if stopped:
                message = "Capture interrompue."
            self.capture_errors[key] = message
            self.append_log(redact_text(f"Capture de {key} : {message}"))
        self.release_decision(False)
        self.finish_operation()
        done = len(batch) - failures
        self.status.set(
            f"Capture : {done} réussie(s), {failures} échec(s)."
            if batch else "Capture terminée.")
        self.set_step(5)
        self.phase_name = "Étape 5 · Examiner"
        self.refresh_phase()
        self.flush_ui()
        if failures and not self.closing:
            self.show_notice(
                "warning", f"{failures} capture(s) n’ont pas abouti : "
                "voir la carte et la console.")
        if stopped:
            self.capture_queue.clear()
        self.refresh_capture_buttons()
        if self.capture_queue and not self.closing:
            self.schedule_capture_flush()

    def adopt_capture(self, record):
        """Capture réussie : carte et inspecteur affichent le nouvel aperçu
        sans nouvelle sélection (image chargée via le pool, hors thread Tk)."""
        url = record.get("url")
        for nid in {url, record.get("requested_url")}:
            if nid in self.map.nodes:
                self.map.refresh_capture(nid, record)
        if not url or self.inspector.url != url or not self.run_dir:
            return
        index = self.url_index.get(url)
        if index is None:
            return
        self.inspector.show(self.item_for(index))
        self.preview.configure(image="", text="Chargement de l’aperçu…")
        self.show_record_preview(record)

    def fail_capture(self, message):
        """Échec fatal d'une opération « capture »."""
        batch, self.capture_running = self.capture_running, set()
        for key in batch:
            self.capture_errors[key] = ui.ellipsize(redact_text(message), 300)
        self.capture_queue.clear()
        self.refresh_capture_buttons()

    # ------------------------------------------------------------------
    # Actions
    # ------------------------------------------------------------------
    def start(self):
        if self.busy or self.closing or self.readonly:
            return
        if not self.robots.get() and not messagebox.askyesno(
            "robots.txt", "Confirmez-vous être autorisé à l'ignorer ?",
            parent=self.root,
        ):
            return
        try:
            directory = str(Path(
                self.output.get().strip() or "./output"
            ).expanduser().resolve())
            arguments = [
                "--url", self.url.get().strip(),
                "--output-dir", directory,
                "--max-pages", self.maximum.get(),
                "--delay", self.delay.get(),
                "--device", self.device.get(),
                "--robots", "respect" if self.robots.get() else "ignore",
            ]
            if self.viewport_width.get().strip():
                arguments += ["--viewport-width",
                              self.viewport_width.get().strip()]
            if self.viewport_height.get().strip():
                arguments += ["--viewport-height",
                              self.viewport_height.get().strip()]
            arguments += self.advanced_arguments(resume=False)
            config = self.parse_config(arguments)
        except (SystemExit, OSError, ValueError, RuntimeError):
            self.show_notice(
                "warning",
                "Paramètres invalides : vérifiez l’adresse (http ou https), "
                "le dossier, la limite de pages, le délai, le viewport et "
                "les nouvelles tentatives (0 à 5).",
            )
            return
        self.hide_notice()
        self.url.set(config.url)
        self.output.set(directory)
        self.remember(url=config.url, directory=directory)
        self.launch(replace(
            config,
            output_dir=session_directory(
                config.output_dir, config.url, config.device
            ),
        ))

    def advanced_arguments(self, resume=False, max_pages=None):
        """Options avancées → arguments CLI.

        Nouvelle exploration : toujours explicites. Reprise : seulement ce qui
        diffère des réglages enregistrés (``settings_baseline``), pour ne
        jamais écraser silencieusement la configuration du dossier.
        """
        base = self.settings_baseline
        arguments = []
        retries = self.retries.get().strip()
        if not resume or retries != base["retries"]:
            arguments += ["--retries", retries]
        if self.capture_http.get() and not (resume and base["capture"]):
            arguments.append("--capture-http-errors")
        if not self.use_sitemap.get() and not (
                resume and not base["sitemap"]):
            arguments.append("--no-sitemap")
        wanted = (str(int(max_pages)) if max_pages is not None
                  else self.maximum.get().strip())
        if resume and (max_pages is not None
                       or wanted != base["max_pages"]):
            arguments += ["--max-pages", wanted]
        return arguments

    def sync_settings(self, values):
        """Aligne les réglages affichés sur une configuration enregistrée."""
        try:
            retries = str(int(values.get("retries", 2)))
            max_pages = str(int(values.get("max_pages", 50)))
        except (TypeError, ValueError):
            retries, max_pages = "2", "50"
        self.retries.set(retries)
        self.maximum.set(max_pages)
        self.capture_http.set(bool(values.get("capture_http_errors", False)))
        self.use_sitemap.set(bool(values.get("use_sitemap", True)))
        self.settings_baseline = {
            "retries": retries, "max_pages": max_pages,
            "capture": bool(values.get("capture_http_errors", False)),
            "sitemap": bool(values.get("use_sitemap", True)),
        }

    def resume(self):
        if self.busy or self.closing:
            return
        selected = filedialog.askdirectory(
            parent=self.root, title="Dossier contenant manifest.json"
        )
        if not selected:
            return
        self.resume_directory(selected)

    def resume_directory(self, selected, max_pages=None,
                         capture_only_urls=None):
        """Chemin unique de reprise (bouton, consultation, poursuite).

        `capture_only_urls` : reprise limitée à la capture de ces pages."""
        if self.busy or self.closing:
            return
        arguments = ["--resume", str(selected)]
        arguments += self.advanced_arguments(
            resume=True, max_pages=max_pages)
        try:
            config = self.parse_config(arguments)
        except SystemExit:
            self.show_notice(
                "warning",
                "Reprise impossible : ce dossier ne contient pas de "
                "manifeste valide, ou les paramètres sont invalides "
                "(limite inférieure aux pages déjà découvertes, "
                "tentatives hors de 0–5).",
            )
            return
        if config.robots == "ignore" and not messagebox.askyesno(
            "robots.txt", "Cette exploration ignore robots.txt. Continuer ?",
            parent=self.root,
        ):
            return
        self.hide_notice()
        self.remember(url=config.url)
        if capture_only_urls is None:
            self.launch(config)
        else:
            self.launch(config, capture_only_urls=capture_only_urls)

    def retry(self):
        if self.busy or not self.run_dir or self.readonly:
            return
        selected = [
            self.records[int(item)] for item in self.history.selection()
        ]
        candidates = selected or self.records
        urls = [
            record_key(record) for record in candidates
            if record["status"] in PROBLEM_STATUSES
        ]
        if not urls:
            self.show_notice(
                "info",
                "Aucun problème à retenter. Sélectionnez des pages en "
                "erreur ou bloquées dans Pages.",
            )
            return
        if not messagebox.askyesno(
            "Retenter les problèmes",
            f"{len(urls)} page(s) seront retentées.\n\n"
            "Les anciennes tentatives sont conservées.\n"
            "robots.txt sera relu et ses interdictions resteront applicables.\n"
            "Les domaines externes ne seront pas autorisés automatiquement.",
            parent=self.root,
        ):
            return
        try:
            config = self.parse_config(
                ["--resume", str(self.run_dir)]
                + self.advanced_arguments(resume=True))
        except SystemExit:
            return
        self.launch(config, retry_urls=urls)

    def reset_records(self):
        self.records.clear()
        self.key_index.clear()
        self.url_index.clear()
        self.tally.clear()
        self.visible_indices = []
        self.refreshing = True
        try:
            self.history.delete(*self.history.get_children())
        finally:
            self.refreshing = False
        self.details_sig = None

    def launch(self, config, retry_urls=None, capture_only_urls=None):
        capture = capture_only_urls is not None
        if capture:
            # Capture ciblée : l'affichage courant (cartes, lignes, aperçu,
            # sélection) est conservé ; seuls les enregistrements changent.
            self.release_decision(False)
            self.set_readonly(False)
        else:
            self.reset_records()
            self.release_decision(False)
            self.graph = None
            self.map.reset()
            self.inspector.show_empty()
            self.set_readonly(False)
        previous_run = self.run_dir
        self.run_dir = config.output_dir.resolve()
        if capture and previous_run is not None and \
                Path(previous_run).resolve() == self.run_dir:
            # Capture ciblée sur la même exploration : les packs déjà créés
            # existent toujours ; on les signale comme à refaire.
            self.mark_exports_stale()
        else:
            self.reset_exports()
        self.note_run()
        if not capture:
            self.navigate("map")
        self.sync_settings({
            "retries": config.retries, "max_pages": config.max_pages,
            "capture_http_errors": config.capture_http_errors,
            "use_sitemap": config.use_sitemap,
        })
        self.follow = False if capture else True
        self.stop.clear()
        if not capture:
            self.current_image = None
            self.preview_token += 1
        self.operation = "capture" if capture else "crawl"
        self.max_pages = config.max_pages
        self.attempted, self.maximum_seen = 0, 0
        self.set_busy(True)
        if not capture:
            self.refresh_history()
            self.flush_ui()
        self.progress.configure(maximum=config.max_pages, value=0)
        self.apply_phase("captures" if capture else "analysis")
        self.append_log(f"Résultats : {self.run_dir}")

        def work():
            started = time.monotonic()
            try:
                if capture:
                    options = {"capture_only_urls": list(capture_only_urls)}
                else:
                    options = {"retry_urls": retry_urls}
                stats = asyncio.run(run_workflow(
                    config, emit=self.events.put, stop=self.stop, **options,
                ))
                self.events.put({
                    "kind": "finished", "stats": asdict(stats),
                    "stopped": self.stop.is_set(),
                    "elapsed": time.monotonic() - started,
                })
            except Exception as exc:
                LOGGER.exception("Échec de l'exploration")
                self.events.put({
                    "kind": "fatal", "message": redact_text(str(exc)),
                })

        self.worker = threading.Thread(target=work, daemon=False)
        self.worker.start()

    # ------------------------------------------------------------------
    # Enregistrements : mise à jour incrémentale
    # ------------------------------------------------------------------
    def row_values(self, record):
        info = ui.status_info(record["status"], bool(record.get("screenshot")))
        return (record["title"] or record["url"],
                (record["depth"], info["text"], record["url"], info["key"],
                 bool(record.get("screenshot"))))

    def upsert(self, record):
        key = record_key(record)
        index = self.key_index.get(key)
        if index is None:
            index = len(self.records)
            self.records.append(record)
            self.key_index[key] = index
        else:
            self.tally.subtract(tally_of(self.records[index]))
            self.records[index] = record
        self.tally.update(tally_of(record))
        for url in (record["url"], record.get("requested_url")):
            if url and (record["status"] != "duplicate"
                        or url not in self.url_index):
                self.url_index[url] = index
        self.update_row(index)
        self.schedule_refresh()
        if self.selected_index() == index:
            self.inspector.show(record)

    def update_row(self, index):
        """Met à jour la seule ligne concernée (pas de reconstruction)."""
        record = self.records[index]
        iid = str(index)
        exists = self.history.exists(iid)
        self.refreshing = True
        try:
            if record_matches(record, self.search.get(), self.category.get()):
                text, values = self.row_values(record)
                if exists:
                    self.history.item(iid, text=text, values=values)
                else:
                    position = bisect_left(self.visible_indices, index)
                    self.visible_indices.insert(position, index)
                    self.history.insert("", position, iid=iid, text=text,
                                        values=values)
            elif exists:
                self.history.delete(iid)
                self.visible_indices.remove(index)
        finally:
            self.refreshing = False

    def schedule_filter(self):
        if self.filter_job is None:
            self.filter_job = self.root.after(150, self.refresh_history)

    def refresh_history(self):
        """Reconstruction complète, réservée aux changements de filtre."""
        if self.filter_job is not None:
            self.root.after_cancel(self.filter_job)
            self.filter_job = None
        selected = self.history.selection()
        children = self.history.get_children()
        search, category = self.search.get(), self.category.get()
        self.refreshing = True
        try:
            if children:
                self.history.delete(*children)
            self.visible_indices = []
            for index, record in enumerate(self.records):
                if not record_matches(record, search, category):
                    continue
                self.visible_indices.append(index)
                text, values = self.row_values(record)
                self.history.insert("", "end", iid=str(index), text=text,
                                    values=values)
            retained = [
                item for item in selected if self.history.exists(item)
            ]
            if retained:
                self.history.selection_set(*retained)
        finally:
            self.refreshing = False
        self.schedule_refresh()
        self.schedule_details()

    def schedule_refresh(self):
        if self.refresh_job is None:
            self.refresh_job = self.root.after(FLUSH_MS, self.flush_ui)

    def flush_ui(self):
        """Indicateurs, compteurs et boutons : une fois par ~100 ms."""
        if self.refresh_job is not None:
            self.root.after_cancel(self.refresh_job)
            self.refresh_job = None
        t = self.tally
        discovered = (len(self.graph["nodes"]) if self.graph
                      else len(self.records))
        total = max(discovered, len(self.records))
        self.chips["discovered"].set(
            total, f"{t['analyzed']} analysées", "info")
        share = round(100 * t["captures"] / total) if total else 0
        self.chips["captures"].set(
            t["captures"], f"{share} %",
            "success" if t["captures"] else "neutral")
        self.chips["errors"].set(
            t["errors"], f"{t['blocked']} bloquées",
            "danger" if t["errors"] else "neutral")
        self.chips["excluded"].set(
            t["blocked"] + t["external"] + t["resource"],
            f"{t['blocked']} robots", "neutral")
        self.counts.set(
            f"{len(self.visible_indices)}/{len(self.records)} pages affichées"
            f" · {t['captures']} captures · {t['errors']} erreurs"
            f" · {t['blocked']} bloquées"
        )
        status_counts = Counter(r["status"] for r in self.records)
        tab_counts = {"Tout": len(self.records)}
        for name, statuses in COUNT_STATUSES.items():
            tab_counts[name] = sum(status_counts[k] for k in statuses)
        for bar in self.tab_bars:
            bar.set_counts(tab_counts)
        self.set_busy(self.busy)
        self.sync_empty()
        self.schedule_details()

    def sync_empty(self):
        if self.visible_indices:
            self.empty_history.place_forget()
            return
        text = ("Aucune page ne correspond à la recherche ou au filtre."
                if self.records else
                "Aucune page pour l’instant.\nLancez une analyse depuis "
                "Configurer pour remplir la liste.")
        self.empty_history.configure(text=text)
        self.empty_history.place(relx=0.5, rely=0.4, anchor="center")

    # -- sélection, détails ------------------------------------------------
    def selected_index(self):
        selection = self.history.selection()
        return int(selection[0]) if len(selection) == 1 else None

    def details_records(self):
        selection = self.history.selection()
        if selection:
            return [self.records[int(item)] for item in selection]
        return [
            self.records[index] for index in self.visible_indices
            if self.records[index]["status"] in PROBLEM_STATUSES
        ]

    def schedule_details(self):
        """Le cumul lit des report.json : seulement si l'onglet est visible,
        regroupé, et plus lentement pendant une exploration."""
        self.details_dirty = True
        if self.page != "diagnostics" or self.details_job is not None:
            return
        delay = 1500 if self.busy and not self.history.selection() else 150
        self.details_job = self.root.after(delay, self.refresh_details)

    def refresh_details(self, force=False):
        if self.details_job is not None:
            self.root.after_cancel(self.details_job)
            self.details_job = None
        records = self.details_records()
        signature = (str(self.run_dir), tuple(
            (record_key(r), r["status"], r.get("error"),
             bool(r.get("screenshot"))) for r in records
        ))
        if not force and signature == self.details_sig:
            return
        self.details_sig = signature
        self.details_dirty = False
        text = (
            format_cumulative(records, self.run_dir)
            if records else
            "Aucun problème à afficher.\n"
            "Sélectionnez une ou plusieurs pages dans Pages pour "
            "voir leurs diagnostics."
        )
        self.details.configure(state="normal")
        self.details.delete("1.0", "end")
        self.details.insert("1.0", text)
        self.details.configure(state="disabled")

    def update_details(self):
        self.refresh_details(force=True)

    def item_for(self, index):
        record = self.records[index]
        node = self.map.nodes.get(record["url"], {})
        return {**node, **record}

    def select_history(self, _event=None):
        if self.refreshing:
            return
        self.schedule_details()
        selection = self.history.selection()
        if not selection:
            return
        self.follow = False
        if len(selection) > 1:
            self.navigate("diagnostics")
            return
        index = int(selection[0])
        record = self.records[index]
        self.current.set(f"{record['title']} — {record['url']}")
        self.inspector.show(self.item_for(index))
        self.map.set_selected(record["url"])
        self.show_record_preview(record)

    def show_record_preview(self, record):
        if record.get("screenshot"):
            self.current_image = safe_path(
                self.run_dir, record["screenshot"]
            )
            self.request_preview()
        else:
            self.preview_token += 1
            self.current_image = None
            self.photo = None
            self.preview.configure(image="", text="Aperçu indisponible.")
            self.inspector.refresh_capture()

    def select_node(self, nid):
        """Sélection depuis la carte : synchronise liste et inspecteur."""
        self.follow = False
        self.map.set_selected(nid)
        index = self.url_index.get(nid)
        if index is not None:
            iid = str(index)
            if self.history.exists(iid):
                self.history.selection_set(iid)
                self.history.see(iid)
            else:
                self.inspector.show(self.item_for(index))
                self.show_record_preview(self.records[index])
            self.current.set(
                f"{self.records[index]['title']} — {nid}")
        else:
            node = self.map.nodes.get(nid, {"url": nid})
            self.inspector.show(node)
            self.show_record_preview(node)

    def open_node(self, nid):
        index = self.url_index.get(nid)
        if index is not None:
            self.open_capture(self.records[index])

    def copy_details(self):
        if not messagebox.askokcancel(
            "Confidentialité",
            "Le texte peut contenir des URL et données privées.\n"
            "Vérifiez-le avant de le partager. Copier ?",
            parent=self.root,
        ):
            return
        try:
            self.refresh_details()
            self.root.clipboard_clear()
            self.root.clipboard_append(
                self.details.get("1.0", "end-1c")
            )
            self.status.set("Détails copiés — collez avec ⌘V.")
        except tk.TclError as exc:
            messagebox.showerror(
                "Copie impossible", redact_text(str(exc)), parent=self.root)

    def open_capture(self, record):
        if record.get("screenshot") and self.run_dir:
            webbrowser.open(
                safe_path(self.run_dir, record["screenshot"]).as_uri()
            )

    def open_selected(self, _event=None):
        selection = self.history.selection()
        if selection:
            self.open_capture(self.records[int(selection[0])])
        elif self.map.selected:
            self.open_node(self.map.selected)

    def follow_live(self):
        self.follow = True
        selection = self.history.selection()
        if selection:
            self.history.selection_remove(*selection)
        self.map.set_selected(None)
        self.inspector.show_empty()

    # ------------------------------------------------------------------
    # Aperçus et vignettes (travail image hors du thread Tk)
    # ------------------------------------------------------------------
    def schedule_resize(self, _event=None):
        if self.resize_job:
            self.root.after_cancel(self.resize_job)
        self.resize_job = self.root.after(180, self.resize_preview)

    def resize_preview(self):
        self.resize_job = None
        if self.current_image:
            self.request_preview()

    def request_preview(self, acknowledged=None):
        if not self.current_image:
            if acknowledged:
                acknowledged.set()
            return
        self.preview_token += 1
        token = self.preview_token
        path = self.current_image
        width = max(64, self.preview.winfo_width() - 20)
        height = max(64, self.preview.winfo_height() - 20)

        def prepare():
            try:
                image, cached, elapsed = self.cache.get(path, width, height)
                self.events.put({
                    "kind": "preview", "token": token, "image": image,
                    "cached": cached, "elapsed": elapsed,
                    "acknowledged": acknowledged,
                })
            except Exception as exc:
                self.events.put({
                    "kind": "preview_error", "token": token,
                    "message": redact_text(str(exc)),
                    "acknowledged": acknowledged,
                })

        try:
            self.preview_pool.submit(prepare)
        except RuntimeError:
            if acknowledged:
                acknowledged.set()
            return
        if acknowledged:
            self.root.after(5000, acknowledged.set)

    def request_thumbnail(self, nid, size):
        """Demande une vignette (largeur, hauteur) en pixels ; False si aucun
        fichier connu. Tout le travail image se fait sur le pool."""
        index = self.url_index.get(nid)
        if index is None or not self.run_dir:
            return False
        record = self.records[index]
        relative = record.get("thumbnail") or record.get("screenshot")
        if not relative:
            return False
        try:
            path = safe_path(self.run_dir, relative)
        except (ValueError, OSError):
            return False
        size = (int(size[0]), int(size[1]))
        key = (nid, *size)

        def prepare():
            image = None
            try:
                image = render_thumbnail(path, size, self.thumb_sources)
            except Exception:
                LOGGER.debug("Vignette indisponible", exc_info=True)
            self.events.put({"kind": "thumb", "key": key, "image": image})

        try:
            self.thumb_pool.submit(prepare)
        except RuntimeError:
            return False
        return True

    # ------------------------------------------------------------------
    # Galerie, Figma, opérations
    # ------------------------------------------------------------------
    def open_gallery(self):
        path = self.gallery_path()
        if path and path.exists():
            webbrowser.open(path.as_uri())
        else:
            self.show_notice(
                "info",
                "Aucune galerie disponible dans ce dossier : elle est créée "
                "par les captures (reprenez l’exploration pour la générer).",
            )

    # ------------------------------------------------------------------
    # Consultation seule d'une ancienne exploration
    # ------------------------------------------------------------------
    def set_readonly(self, value):
        self.readonly = bool(value)
        if not value:
            self.consult_future = False
        if self.readonly:
            self.show_banner(self.readonly_frame)
        else:
            self.hide_banner(self.readonly_frame)
        self.set_busy(self.busy)

    def open_exploration(self):
        if self.busy or self.closing:
            return
        selected = filedialog.askdirectory(
            parent=self.root,
            title="Dossier d’une exploration (contient manifest.json)")
        if selected:
            self.load_exploration(selected)

    def load_exploration(self, selected):
        """Lecture seule : aucun verrou, navigateur, checkpoint ni écriture."""
        if self.busy or self.closing:
            return
        directory = Path(selected).expanduser()
        self.operation = "consult"
        self.set_busy(True)
        self.status.set("Ouverture en consultation seule…")

        def work():
            try:
                if not directory.is_dir():
                    raise FileNotFoundError(str(directory))
                if not (directory / "manifest.json").is_file():
                    raise ConsultError(
                        "Ce dossier ne contient pas de manifest.json : "
                        "choisissez le dossier d’une exploration "
                        "(ex. output/<site>/<date>_desktop_…).")
                data = read_manifest(directory, read_only=True)
                records = [
                    asdict(PageRecord(**entry)) for entry in data["pages"]
                ]
                try:
                    graph = build_site_map(directory, records)
                except Exception:
                    LOGGER.exception("Carte indisponible en consultation")
                    graph = None
                self.events.put({
                    "kind": "consult", "directory": directory.resolve(),
                    "records": records, "graph": graph,
                    "config": dict(data.get("config", {})),
                    "future": int(data.get("schema", 0)) > SCHEMA_VERSION,
                })
            except Exception as exc:
                LOGGER.debug("Consultation impossible", exc_info=True)
                self.events.put({
                    "kind": "consult_error",
                    "message": consult_message(exc),
                })

        self.worker = threading.Thread(target=work, daemon=False)
        self.worker.start()

    def apply_consultation(self, event):
        self.reset_records()
        self.release_decision(False)
        self.graph = None
        self.map.reset()
        self.inspector.show_empty()
        self.run_dir = Path(event["directory"])
        self.reset_exports()
        self.note_run()
        self.sync_settings(event["config"])
        self.follow = False
        self.current_image = None
        self.preview_token += 1
        self.attempted = self.maximum_seen = 0
        self.max_pages = int(self.settings_baseline["max_pages"])
        self.progress.configure(maximum=1, value=0)
        for entry in event["records"]:
            self.upsert(entry)
        if event["graph"]:
            self.graph = event["graph"]
            self.map.set_graph(self.graph)
        self.consult_future = bool(event["future"])
        self.set_readonly(True)
        self.finish_operation()
        self.set_step(5)
        self.phase_name = "Consultation seule"
        self.refresh_phase()
        self.status.set(f"{len(self.records)} page(s) chargée(s).")
        self.current.set(str(self.run_dir))
        self.append_log(f"Consultation seule : {self.run_dir}")
        self.refresh_history()
        self.flush_ui()
        if self.consult_future:
            self.show_notice(
                "warning",
                "Cette exploration vient d’une version plus récente de "
                "l’application : consultation possible, reprise désactivée.")
        else:
            self.hide_notice()

    def resume_consulted(self):
        if self.readonly and self.run_dir and not self.consult_future:
            self.resume_directory(self.run_dir)

    # ------------------------------------------------------------------
    # Écran Exporter : Web_Map et Figma
    # ------------------------------------------------------------------
    def build_export(self, parent):
        theme = self.theme
        scroll = ui.ScrollFrame(parent, bg=ui.SURFACE)
        body = scroll.body
        grid = tk.Frame(body, bg=ui.SURFACE)
        grid.pack(fill="x", padx=(0, ui.SPACE_4))
        grid.columnconfigure((0, 1), weight=1, uniform="export")
        wrap = 380

        def card(column, title, subtitle):
            frame = ui.Card(grid, outer=ui.SURFACE)
            frame.grid(row=0, column=column, sticky="new",
                       padx=(0 if column == 0 else ui.SPACE_3, 0))
            inner = tk.Frame(frame.body, bg=ui.SURFACE)
            inner.pack(fill="both", expand=True, padx=ui.SPACE_4,
                       pady=ui.SPACE_4)
            self.label(inner, title, theme.title).pack(fill="x")
            self.label(inner, subtitle, theme.body, ui.TEXT_SECONDARY,
                       wraplength=wrap).pack(fill="x", pady=(2, ui.SPACE_3))
            return inner

        def text(inner, value, secondary=True, small=False, **options):
            label = self.label(
                inner, value, theme.small if small else theme.body,
                ui.TEXT_SECONDARY if secondary else ui.INK,
                wraplength=wrap, **options)
            label.pack(fill="x", pady=(ui.SPACE_1, 0))
            return label

        # -- carte Web_Map ---------------------------------------------
        web = card(0, "Carte interactive Web_Map",
                   "Un dossier HTML autonome à ouvrir dans le navigateur, "
                   "sans connexion : carte du site, vignettes et captures "
                   "JPEG allégées.")
        self.label(web, "Qualité JPEG (60 = léger, 95 = fidèle)",
                   theme.bold).pack(fill="x")
        self.quality_scale = tk.Scale(
            web, from_=MIN_QUALITY, to=MAX_QUALITY, orient="horizontal",
            variable=self.web_quality, resolution=1, showvalue=True,
            bg=ui.SURFACE, fg=ui.INK, font=theme.small, bd=0,
            highlightthickness=0, troughcolor=ui.OFF_TRACK,
            activebackground=ui.INK, length=wrap)
        self.quality_scale.pack(fill="x")
        row = tk.Frame(web, bg=ui.SURFACE)
        row.pack(fill="x", pady=ui.SPACE_2)
        ui.Switch(row, self.web_full, bg=ui.SURFACE).pack(side="left")
        self.label(row, "Inclure les images complètes", theme.body).pack(
            side="left", padx=(ui.SPACE_2, 0))
        row = tk.Frame(web, bg=ui.SURFACE)
        row.pack(fill="x", pady=ui.SPACE_2)
        ui.Switch(row, self.web_excel, bg=ui.SURFACE).pack(side="left")
        self.label(row, "Générer le fichier Excel", theme.body).pack(
            side="left", padx=(ui.SPACE_2, 0))
        self.label(web, "Dossier de destination", theme.bold).pack(fill="x")
        row = tk.Frame(web, bg=ui.SURFACE)
        row.pack(fill="x", pady=(ui.SPACE_1, 0))
        row.columnconfigure(0, weight=1)
        self.web_dest_entry = ttk.Entry(row, textvariable=self.web_dest)
        self.web_dest_entry.grid(row=0, column=0, sticky="ew")
        self.web_dest_entry.bind(
            "<KeyRelease>", lambda _e: setattr(self, "web_dest_custom", True))
        self.button(row, "Parcourir…", self.browse_web_dest, height=36,
                    icon="folder").grid(row=0, column=1,
                                        padx=(ui.SPACE_2, 0))
        self.web_create_button = self.button(
            web, "Créer le pack Web_Map", self.create_web_pack,
            kind="primary", icon="export", state="disabled")
        self.web_create_button.pack(anchor="w", pady=(ui.SPACE_3, 0))
        self.web_progress = ttk.Progressbar(web)
        self.web_progress.pack(fill="x", pady=(ui.SPACE_2, 0))
        self.web_report = text(web, "Aucun pack créé pour l’instant.",
                               secondary=False)
        self.web_warnings = text(web, "", small=True)
        actions = tk.Frame(web, bg=ui.SURFACE)
        actions.pack(fill="x", pady=(ui.SPACE_2, 0))
        self.web_open_button = self.button(
            actions, "Ouvrir la carte", self.open_web_map, kind="muted",
            icon="external", height=32, state="disabled", padx=10,
            font=theme.small_bold)
        self.web_open_button.pack(side="left")
        self.web_excel_button = self.button(
            actions, "Ouvrir le fichier Excel", self.open_web_excel,
            kind="muted", icon="external", height=32, state="disabled",
            padx=10, font=theme.small_bold)
        self.web_excel_button.pack(side="left", padx=ui.SPACE_1)
        self.web_reveal_button = self.button(
            actions, "Afficher dans le Finder",
            lambda: self.reveal(self.web_result_path()), kind="muted",
            icon="folder", height=32, state="disabled", padx=10,
            font=theme.small_bold)
        self.web_reveal_button.pack(side="left", padx=ui.SPACE_1)
        self.web_copy_button = self.button(
            actions, "Copier le chemin",
            lambda: self.copy_path(self.web_result_path()), kind="muted",
            icon="copy", height=32, state="disabled", padx=10,
            font=theme.small_bold)
        self.web_copy_button.pack(side="left")

        # -- Figma -------------------------------------------------------
        figma = card(1, "Figma", "Préparez la cartographie puis importez-la "
                     "dans Figma Desktop avec le plugin Web Capture.")
        self.figma_guide = []
        steps = (
            "Cliquez « Ouvrir dans Figma » : le paquet est préparé, Figma "
            "s’ouvre et un pont local attend le plugin (la case « planches "
            "détaillées » est optionnelle).",
            "Une seule fois : dans Figma Desktop, menu Plugins › "
            "Development › Import plugin from manifest… puis choisissez "
            f"{FIGMA_PLUGIN_MANIFEST}",
            "Dans votre fichier Figma, lancez le plugin Web Capture (⌘⌥P ou "
            "Plugins › Development › Web Capture) : il importe "
            "automatiquement la cartographie.",
            "Secours : si le pont est indisponible, choisissez bundle.json "
            "(puis les fichiers details_NNN.json un par un, s’il y en a) "
            "dans le plugin.",
        )
        for number, step in enumerate(steps, start=1):
            row = tk.Frame(figma, bg=ui.SURFACE)
            row.pack(fill="x", pady=(0, ui.SPACE_2))
            badge = tk.Canvas(row, width=24, height=24, bg=ui.SURFACE,
                              highlightthickness=0)
            ui.rounded_rect(badge, 1, 1, 23, 23, 12, fill=ui.SURFACE_MUTED,
                            outline=ui.BORDER)
            badge.create_text(12, 12, text=str(number), font=theme.small_bold,
                              fill=ui.INK)
            badge.pack(side="left", anchor="n", padx=(0, ui.SPACE_2))
            label = self.label(row, step, theme.body, ui.INK,
                               wraplength=wrap - 36)
            label.pack(side="left", fill="x", expand=True)
            self.figma_guide.append(label)
        self.button(figma, "Afficher le plugin dans le Finder",
                    lambda: self.reveal(FIGMA_PLUGIN_MANIFEST), kind="muted",
                    icon="folder", height=32, padx=10,
                    font=theme.small_bold).pack(anchor="w")
        text(figma, "À savoir : l’import ne démarre que lorsque vous "
                    "lancez le plugin. Le plugin n’a été testé que contre un "
                    "simulateur, pas dans Figma réel ; l’identifiant du "
                    "manifest est provisoire.", small=True)
        tk.Frame(figma, bg=ui.BORDER, height=1).pack(
            fill="x", pady=ui.SPACE_3)
        self.label(figma, "Fichier Figma de cette exploration",
                   theme.bold).pack(fill="x")
        self.figma_link_label = text(figma, "Aucun lien mémorisé.",
                                     secondary=False)
        row = tk.Frame(figma, bg=ui.SURFACE)
        row.pack(fill="x", pady=(ui.SPACE_1, 0))
        self.figma_edit_button = self.button(
            row, "Modifier le lien…", self.edit_figma_link, kind="muted",
            icon="link", height=32, padx=10, font=theme.small_bold,
            state="disabled")
        self.figma_edit_button.pack(side="left")
        self.figma_forget_button = self.button(
            row, "Oublier le lien", self.forget_figma_link, kind="ghost",
            height=32, padx=10, font=theme.small_bold, state="disabled")
        self.figma_forget_button.pack(side="left", padx=ui.SPACE_1)
        row = tk.Frame(figma, bg=ui.SURFACE)
        row.pack(fill="x", pady=(ui.SPACE_3, 0))
        ui.Switch(row, self.figma_details, bg=ui.SURFACE).pack(side="left")
        self.label(row, "Inclure les planches détaillées (par lots)",
                   theme.body).pack(side="left", padx=(ui.SPACE_2, 0))
        row = tk.Frame(figma, bg=ui.SURFACE)
        row.pack(fill="x", pady=(ui.SPACE_3, 0))
        self.figma_open_button = self.button(
            row, "Ouvrir dans Figma", self.open_project_figma, kind="primary",
            icon="external", state="disabled")
        self.figma_open_button.pack(side="left")
        self.figma_prepare_button = self.button(
            row, "Préparer le paquet seulement", self.prepare_figma,
            icon="export", state="disabled")
        self.figma_prepare_button.pack(side="left", padx=ui.SPACE_2)
        self.figma_info = text(figma, "Aucun paquet préparé pour l’instant.",
                               secondary=False)
        actions = tk.Frame(figma, bg=ui.SURFACE)
        actions.pack(fill="x", pady=(ui.SPACE_2, 0))
        self.figma_reveal_button = self.button(
            actions, "Afficher dans le Finder",
            lambda: self.reveal(self.figma_result_path()), kind="muted",
            icon="folder", height=32, state="disabled", padx=10,
            font=theme.small_bold)
        self.figma_reveal_button.pack(side="left")
        self.figma_copy_button = self.button(
            actions, "Copier le chemin",
            lambda: self.copy_path(self.figma_result_path()), kind="muted",
            icon="copy", height=32, state="disabled", padx=10,
            font=theme.small_bold)
        self.figma_copy_button.pack(side="left", padx=ui.SPACE_1)
        return scroll

    def reset_exports(self):
        self.web_result = None
        self.figma_result = None
        self.stop_bridge()
        if not self.web_dest_custom:
            self.web_dest.set(
                str(self.run_dir / "exports") if self.run_dir else "")
        self.web_progress.configure(value=0, maximum=1)
        self.web_report.configure(text="Aucun pack créé pour l’instant.")
        self.web_warnings.configure(text="")
        self.figma_info.configure(text="Aucun paquet préparé pour l’instant.")
        for button in (self.web_open_button, self.web_reveal_button,
                       self.web_copy_button, self.web_excel_button,
                       self.figma_reveal_button,
                       self.figma_copy_button):
            button.configure(state="disabled")
        self.refresh_figma_link_row()

    STALE_NOTE = ("Une nouvelle capture a été faite depuis : recréez le pack "
                  "pour l’inclure.")

    def mark_exports_stale(self):
        """Conserve les résultats d'export et signale qu'ils sont à refaire."""
        self.stop_bridge()
        for label in (self.web_report, self.figma_info):
            text = str(label.cget("text"))
            if text.startswith("Aucun") or self.STALE_NOTE in text:
                continue
            label.configure(text=f"{text}\n\n{self.STALE_NOTE}")

    def web_result_path(self):
        return self.web_result.path if self.web_result else None

    def figma_result_path(self):
        return Path(self.figma_result["path"]) if self.figma_result else None

    def browse_web_dest(self):
        selected = filedialog.askdirectory(parent=self.root)
        if selected:
            self.web_dest.set(selected)
            self.web_dest_custom = True

    def current_quality(self, default=WEB_MAP_DEFAULT_QUALITY):
        try:
            quality = int(self.web_quality.get())
        except (tk.TclError, ValueError):
            quality = default
        return min(MAX_QUALITY, max(MIN_QUALITY, quality))

    def create_web_pack(self, open_after=False):
        """Crée un pack Web_Map (thread de travail). ``open_after`` : pack
        par défaut du menu « Ouvrir le projet », ouvert une fois créé."""
        if self.busy or self.closing or not self.run_dir:
            return
        run_dir = self.run_dir
        quality = self.current_quality()
        full = bool(self.web_full.get())
        excel = bool(self.web_excel.get())
        destination = Path(
            self.web_dest.get().strip() or str(run_dir / "exports")
        ).expanduser()
        self.operation = "webmap"
        self.web_result = None
        for button in (self.web_open_button, self.web_reveal_button,
                       self.web_copy_button, self.web_excel_button):
            button.configure(state="disabled")
        self.web_report.configure(text="Création du pack en cours…")
        self.web_warnings.configure(text="")
        self.web_progress.configure(value=0, maximum=1)
        self.progress.configure(value=0, maximum=1)
        self.set_busy(True)
        self.status.set("Création du pack Web_Map…")

        def progress(done, total):
            self.events.put({"kind": "webmap_progress", "done": done,
                             "total": total})

        def export():
            try:
                if open_after:
                    result = create_web_map(
                        run_dir, quality=quality, progress=progress,
                        include_excel=excel)
                else:
                    result = create_web_map(
                        run_dir, destination_root=destination,
                        quality=quality, include_full_images=full,
                        progress=progress, include_excel=excel)
                self.events.put({"kind": "webmap", "result": result,
                                 "open": open_after})
            except Exception as exc:
                LOGGER.exception("Export Web_Map impossible")
                self.events.put({
                    "kind": "webmap_error",
                    "message": redact_text(str(exc)),
                })

        self.worker = threading.Thread(target=export, daemon=False)
        self.worker.start()

    def show_web_result(self, result):
        self.web_result = result
        stats = result.stats
        lines = [
            f"Pack créé : {result.path}",
            redact_text(result.report.format_report()),
            f"Pages : {stats.get('pages', 0)} · images : "
            f"{stats.get('images', 0)} · vignettes : "
            f"{stats.get('thumbnails', 0)}",
            f"Poids avant → après : {format_size(stats.get('images_before'))}"
            f" → {format_size(stats.get('images_after'))} (gain "
            f"{str(stats.get('saved_percent', 0)).replace('.', ',')} %)",
            f"Poids du pack : {format_size(stats.get('pack_bytes'))}",
        ]
        excel = self.web_excel_path()
        if excel:
            lines.append(f"Fichier Excel : {excel.name}")
        self.web_report.configure(text=ui.ellipsize("\n".join(lines), 2000))
        warnings = [redact_text(str(w)) for w in result.warnings]
        self.web_warnings.configure(
            text=ui.ellipsize("Avertissements : " + " ; ".join(warnings[:8]),
                              800) if warnings else "")
        for button in (self.web_open_button, self.web_reveal_button,
                       self.web_copy_button):
            button.configure(state="normal")
        self.web_excel_button.configure(
            state="normal" if excel else "disabled")

    def web_excel_path(self):
        """Classeur Excel du pack créé, s'il existe."""
        result = self.web_result
        name = (result.stats or {}).get("excel") if result else None
        if not name:
            return None
        path = Path(result.path) / name
        return path if path.is_file() else None

    def open_web_excel(self):
        path = self.web_excel_path()
        if not path:
            return
        try:
            if sys.platform == "darwin":
                subprocess.run(["open", str(path)], check=False, timeout=10)
            else:
                webbrowser.open(path.as_uri())
        except (OSError, subprocess.SubprocessError) as exc:
            self.show_notice("warning", "Impossible d’ouvrir Excel : "
                             + ui.ellipsize(redact_text(str(exc)), 200))

    def open_web_map(self):
        if self.web_result:
            webbrowser.open(self.web_result.index_html.as_uri())

    def reveal(self, path):
        """Affiche un fichier dans le Finder (liste d'arguments, sans shell)."""
        if not path:
            return
        path = Path(path)
        try:
            if sys.platform == "darwin":
                subprocess.run(["open", "-R", str(path)], check=False,
                               timeout=10)
            else:
                webbrowser.open((path if path.is_dir() else path.parent
                                 ).as_uri())
        except (OSError, subprocess.SubprocessError) as exc:
            self.show_notice("warning", "Impossible d’ouvrir le Finder : "
                             + ui.ellipsize(redact_text(str(exc)), 200))

    def copy_path(self, path):
        if not path:
            return
        try:
            self.root.clipboard_clear()
            self.root.clipboard_append(str(path))
            self.status.set("Chemin copié — collez avec ⌘V.")
        except tk.TclError as exc:
            self.show_notice("warning", "Copie impossible : "
                             + redact_text(str(exc)))

    # ------------------------------------------------------------------
    # Menu « Ouvrir le projet » : carte HTML et Figma
    # ------------------------------------------------------------------
    def project_ready(self):
        return bool(self.run_dir and self.records and not self.busy
                    and not self.closing)

    def show_project_menu(self):
        if self.project_button.cget("state") != "normal":
            return
        menu = self.project_menu
        menu.entryconfigure(4, state="normal" if self.figma_link()
                            else "disabled")
        button = self.project_button
        try:
            menu.tk_popup(button.winfo_rootx(),
                          button.winfo_rooty() + button.winfo_height())
        finally:
            menu.grab_release()

    def open_project_html(self):
        """Ouvre le pack Web_Map le plus récent ; le crée au besoin."""
        if not self.project_ready():
            return
        try:
            index = latest_web_map(self.run_dir)
        except OSError:
            index = None
        if index is not None:
            webbrowser.open(index.as_uri())
            self.status.set("Carte interactive ouverte dans le navigateur.")
            return
        self.create_web_pack(open_after=True)

    # -- lien Figma mémorisé par exploration -------------------------------
    def figma_link(self):
        if not self.run_dir:
            return None
        try:
            return figma_url_for(self.run_dir)
        except (OSError, ValueError, RuntimeError):
            return None

    def refresh_figma_link_row(self):
        url = self.figma_link()
        self.figma_link_label.configure(
            text=ui.shorten_url(url, 60) if url else "Aucun lien mémorisé.")
        has_run = bool(self.run_dir)
        self.figma_edit_button.configure(
            state="normal" if has_run else "disabled")
        self.figma_forget_button.configure(
            state="normal" if url else "disabled")

    def forget_figma_link(self):
        if not self.run_dir:
            return
        try:
            forgotten = forget_figma_url(self.run_dir)
        except (OSError, ValueError, RuntimeError) as exc:
            self.show_notice("warning", "Lien Figma non modifié : "
                             + ui.ellipsize(redact_text(str(exc)), 200))
            return
        self.refresh_figma_link_row()
        self.status.set("Lien Figma oublié." if forgotten
                        else "Aucun lien Figma mémorisé.")

    def edit_figma_link(self):
        if not self.run_dir:
            return
        self.show_figma_link_panel(
            lambda url: self.status.set("Lien Figma enregistré."),
            prefill=self.figma_link() or "", allow_skip=False)

    def show_figma_link_panel(self, on_done, prefill="", allow_skip=True):
        """Dialogue intégré (non modal) pour coller le lien du fichier."""
        theme = self.theme
        self.figma_continuation = on_done
        for child in self.link_panel.winfo_children():
            child.destroy()
        inner = tk.Frame(self.link_panel, bg=ui.SURFACE)
        inner.pack(fill="x", padx=ui.SPACE_4, pady=ui.SPACE_3)
        self.label(inner, "Collez le lien de votre fichier Figma",
                   theme.title).pack(fill="x")
        self.label(
            inner, "Dans Figma : Partager › Copier le lien. Il est mémorisé "
            "pour cette exploration, uniquement dans vos préférences (jamais "
            "dans le dossier de l’exploration).", theme.small,
            ui.TEXT_SECONDARY, wraplength=760).pack(fill="x", pady=(2, 8))
        self.link_var = tk.StringVar(value=prefill)
        self.link_entry = ttk.Entry(inner, textvariable=self.link_var)
        self.link_entry.pack(fill="x")
        self.link_entry.bind("<Return>", lambda _e: self.submit_figma_link())
        self.link_entry.bind("<Escape>", lambda _e: self.cancel_figma_link())
        self.link_error = self.label(inner, "", theme.small, ui.DANGER,
                                     wraplength=760)
        self.link_error.pack(fill="x", pady=(ui.SPACE_1, 0))
        row = tk.Frame(inner, bg=ui.SURFACE)
        row.pack(fill="x", pady=(ui.SPACE_2, 0))
        self.link_save_button = self.button(
            row, "Enregistrer le lien", self.submit_figma_link,
            kind="primary", height=36, icon="check")
        self.link_save_button.pack(side="left")
        if allow_skip:
            self.link_skip_button = self.button(
                row, "Ouvrir Figma sans fichier précis",
                self.skip_figma_link, height=36)
            self.link_skip_button.pack(side="left", padx=ui.SPACE_2)
        self.button(row, "Annuler", self.cancel_figma_link, kind="ghost",
                    height=36).pack(side="left")
        self.show_banner(self.link_panel)
        self.link_entry.focus_set()

    def hide_figma_link_panel(self):
        self.hide_banner(self.link_panel)
        for child in self.link_panel.winfo_children():
            child.destroy()

    def submit_figma_link(self, value=None):
        """Valide et mémorise le lien ; retourne True si accepté."""
        text = self.link_var.get() if value is None else value
        try:
            url = remember_figma_url(self.run_dir, text)
        except ValueError:
            self.link_error.configure(text=FIGMA_URL_HELP)
            return False
        except (OSError, RuntimeError) as exc:
            self.link_error.configure(
                text="Lien non enregistré : "
                + ui.ellipsize(redact_text(str(exc)), 200))
            return False
        callback, self.figma_continuation = self.figma_continuation, None
        self.hide_figma_link_panel()
        self.refresh_figma_link_row()
        if callback:
            callback(url)
        return True

    def skip_figma_link(self):
        callback, self.figma_continuation = self.figma_continuation, None
        self.hide_figma_link_panel()
        if callback:
            callback(None)

    def cancel_figma_link(self):
        self.figma_continuation = None
        self.hide_figma_link_panel()

    # -- ouverture dans Figma + pont local ---------------------------------
    def open_project_figma(self):
        """Ouvre Figma ET prépare l'import automatique (décision utilisateur)."""
        if not self.project_ready():
            return
        url = self.figma_link()
        if url is None:
            self.show_figma_link_panel(self.begin_figma_import)
            return
        self.begin_figma_import(url)

    def begin_figma_import(self, url):
        self.prepare_figma(open_url=url, open_after=True)

    def prepare_figma(self, open_url=None, open_after=False):
        """Prépare bundle.json (thread) ; avec ``open_after`` démarre aussi le
        pont local puis ouvre Figma. Aucun travail lourd sur le thread Tk."""
        if self.busy or not self.run_dir or self.closing:
            return
        run_dir = self.run_dir
        with_details = bool(self.figma_details.get())
        self.stop_bridge()
        self.operation = "figma"
        self.set_busy(True)
        self.set_step(6)
        self.status.set("Création de bundle.json…")

        def export():
            try:
                data = read_manifest(run_dir, read_only=True)
                records = [PageRecord(**entry) for entry in data["pages"]]
                path = create_figma_bundle(
                    run_dir, records, include_details=with_details)
                compat = getattr(path, "compatibility", None) or {}
                event = {
                    "kind": "figma", "path": str(path),
                    "ok": bool(compat.get("ok")),
                    "problems": [
                        redact_text(str(item))
                        for item in (list(compat.get("errors", []))
                                     + list(compat.get("warnings", [])))[:5]
                    ],
                    "lots": len(getattr(path, "lots", ()) or ()),
                }
                if open_after:
                    event.update(self.start_bridge_and_open(
                        path, open_url))
                    event["kind"] = "figma_import"
                self.events.put(event)
            except Exception as exc:
                LOGGER.exception("Export Figma impossible")
                self.events.put({
                    "kind": "fatal", "message": redact_text(str(exc)),
                })

        self.worker = threading.Thread(target=export, daemon=False)
        self.worker.start()

    @staticmethod
    def start_bridge_and_open(path, url):
        """Thread de travail : pont local (import paresseux) puis Figma."""
        result = {"bridge": None, "bridge_error": "", "open_error": ""}
        try:
            from figma_bridge import BridgeUnavailable, FigmaBridge
        except ImportError:
            result["bridge_error"] = (
                "Le module du pont local (figma_bridge) est absent : "
                "l’import automatique est indisponible.")
        else:
            try:
                result["bridge"] = FigmaBridge(
                    path, lot_paths=getattr(path, "lots", ()),
                    timeout=300).start()
            except BridgeUnavailable as exc:
                result["bridge_error"] = redact_text(str(exc)) or (
                    "Le pont local n’a pas pu démarrer.")
        try:
            open_figma(url)
        except (OSError, subprocess.SubprocessError) as exc:
            result["open_error"] = redact_text(str(exc))
        return result

    def show_figma_result(self, event):
        self.figma_result = event
        ok = event.get("ok", False)
        bridge = event.get("bridge")
        lines = [
            f"Paquet prêt : {event['path']}",
            "Compatibilité : " + (
                "OK, compatible avec le plugin." if ok
                else "PROBLÈMES détectés, import déconseillé."),
            f"Lots de planches détaillées : {event.get('lots', 0)}"
            + (" (à importer un par un)" if event.get("lots") else ""),
        ]
        if event.get("problems"):
            lines.append("Détails : " + " ; ".join(event["problems"]))
        lines.append(
            "L’import démarre quand vous lancez le plugin dans Figma."
            if bridge else
            "Import manuel : étapes 2 à 4 du guide (rien n’est importé "
            "automatiquement).")
        self.figma_info.configure(text=ui.ellipsize("\n".join(lines), 1500))
        for button in (self.figma_reveal_button, self.figma_copy_button):
            button.configure(state="normal")

    # -- panneau du pont (compte à rebours, état, arrêt) -------------------
    def start_bridge_panel(self, bridge, opened_error=""):
        self.stop_bridge()
        self.bridge = bridge
        self.hide_notice()
        theme = self.theme
        panel = self.bridge_panel
        for child in panel.winfo_children():
            child.destroy()
        inner = tk.Frame(panel, bg=ui.SURFACE)
        inner.pack(fill="x", padx=ui.SPACE_4, pady=ui.SPACE_3)
        head = tk.Frame(inner, bg=ui.SURFACE)
        head.pack(fill="x")
        self.bridge_stop_button = self.button(
            head, "Arrêter le pont", self.stop_bridge_by_user, height=32,
            icon="stop")
        self.bridge_stop_button.pack(side="right", anchor="n")
        self.label(head, "Figma s’ouvre.", theme.title).pack(fill="x")
        self.label(
            head, "Lancez le plugin Web Capture (⌘⌥P ou Plugins › "
            "Development › Web Capture) : il importera automatiquement la "
            "cartographie. L’import ne démarre que lorsque vous lancez le "
            "plugin : rien n’est envoyé à Figma avant.", theme.body, ui.INK,
            wraplength=720).pack(fill="x", pady=(2, 0))
        status_row = tk.Frame(inner, bg=ui.SURFACE)
        status_row.pack(fill="x", pady=(ui.SPACE_2, 0))
        self.bridge_state = self.label(status_row, "", theme.bold, ui.ACCENT)
        self.bridge_state.pack(side="left")
        self.bridge_help_link = tk.Label(
            status_row, text="Le plugin n’est pas installé ?", bg=ui.SURFACE,
            fg=ui.ACCENT, font=theme.link, cursor="pointinghand",
            anchor="e")
        self.bridge_help_link.pack(side="right")
        self.bridge_help_link.bind("<Button-1>", self.toggle_bridge_help)
        if opened_error:
            self.label(inner, "Ouverture de Figma impossible : "
                       + ui.ellipsize(opened_error, 200), theme.small,
                       ui.WARNING, wraplength=760).pack(fill="x")
        self.bridge_help = tk.Frame(inner, bg=ui.SURFACE_MUTED)
        help_inner = tk.Frame(self.bridge_help, bg=ui.SURFACE_MUTED)
        help_inner.pack(fill="x", padx=ui.SPACE_3, pady=ui.SPACE_2)
        self.label(
            help_inner, "Importez le plugin une seule fois : dans Figma "
            "Desktop, menu Plugins › Development › Import plugin from "
            f"manifest… puis choisissez\n{FIGMA_PLUGIN_MANIFEST}",
            theme.small, ui.INK, bg=ui.SURFACE_MUTED, wraplength=720
        ).pack(fill="x")
        row = tk.Frame(help_inner, bg=ui.SURFACE_MUTED)
        row.pack(fill="x", pady=(ui.SPACE_1, 0))
        self.button(row, "Afficher dans le Finder",
                    lambda: self.reveal(FIGMA_PLUGIN_MANIFEST), kind="muted",
                    icon="folder", height=32, padx=10,
                    font=theme.small_bold, bg=ui.SURFACE_MUTED
                    ).pack(side="left")
        self.button(row, "Copier le chemin",
                    lambda: self.copy_path(FIGMA_PLUGIN_MANIFEST),
                    kind="muted", icon="copy", height=32, padx=10,
                    font=theme.small_bold, bg=ui.SURFACE_MUTED
                    ).pack(side="left", padx=ui.SPACE_1)
        self.bridge_help_open = False
        self.show_banner(panel)
        self.status.set("Figma s’ouvre — lancez le plugin Web Capture.")
        self.refresh_bridge()

    def toggle_bridge_help(self, _event=None):
        self.bridge_help_open = not self.bridge_help_open
        if self.bridge_help_open:
            self.bridge_help.pack(fill="x", pady=(ui.SPACE_1, 0))
        else:
            self.bridge_help.pack_forget()

    def refresh_bridge(self):
        """Lit ``bridge.status()`` ; compte à rebours rafraîchi par after()."""
        self.bridge_job = None
        bridge = self.bridge
        if bridge is None or self.closing:
            return
        try:
            status = dict(bridge.status())
        except Exception:
            LOGGER.exception("État du pont illisible")
            status = {"active": False, "error": "état du pont illisible"}
        total = int(status.get("total") or 0)
        served = int(status.get("served") or 0)
        error = redact_text(str(status.get("error") or ""))
        recovered = total > 0 and served >= total
        active = bool(status.get("active")) and not status.get("finished")
        if recovered:
            text, color, keep = "✓ Import récupéré par le plugin", ui.SUCCESS, False
        elif error:
            text = "Pont en erreur : " + ui.ellipsize(error, 200)
            color, keep = ui.DANGER, active
        elif active:
            remaining = max(0, int(float(status.get("remaining_s") or 0)))
            wait = ("en attente du plugin" if not served else
                    f"{served}/{total} fichier(s) transmis")
            text = (f"Pont local actif · expire dans {remaining // 60}:"
                    f"{remaining % 60:02d} · {wait}")
            color, keep = ui.ACCENT, True
        else:
            text = ("Pont fermé (délai écoulé ou arrêt) : le plugin n’a pas "
                    "récupéré l’import.")
            color, keep = ui.TEXT_SECONDARY, False
        self.bridge_state.configure(text=text, fg=color)
        if keep:
            self.bridge_job = self.root.after(
                BRIDGE_REFRESH_MS, self.refresh_bridge)
        else:
            self.bridge_stop_button.configure(text="Fermer")

    def stop_bridge_by_user(self):
        had = self.bridge is not None
        self.stop_bridge()
        if had:
            self.status.set("Pont Figma arrêté.")

    def stop_bridge(self):
        """Arrête le pont (idempotent) et retire le panneau."""
        if self.bridge_job is not None:
            try:
                self.root.after_cancel(self.bridge_job)
            except tk.TclError:
                pass
            self.bridge_job = None
        bridge, self.bridge = self.bridge, None
        if bridge is not None:
            try:
                bridge.stop()
            except Exception:
                LOGGER.exception("Arrêt du pont")
        if self.bridge_panel in self.banner_visible:
            self.hide_banner(self.bridge_panel)

    def note_run(self):
        """Mémorise l'exploration courante dans les projets récents."""
        if not self.run_dir:
            return
        try:
            runs = remember_run(self.run_dir)
            self.preferences["recent_runs"] = runs
        except (OSError, ValueError, RuntimeError) as exc:
            LOGGER.warning("Projets récents non enregistrés : %s", exc)
        self.refresh_recent()

    def finish_operation(self):
        self.operation = None
        self.set_busy(False)

    # ------------------------------------------------------------------
    # Validation intégrée avant captures
    # ------------------------------------------------------------------
    def release_decision(self, approved=False):
        """Libère TOUJOURS l'événement d'approbation en attente."""
        decision, self.pending_decision = self.pending_decision, None
        if decision is not None:
            try:
                decision["approved"] = bool(approved)
            finally:
                decision["event"].set()
        self.close_approval_panel()

    def close_approval_panel(self):
        self.hide_banner(self.approval_frame)
        for child in self.approval_frame.winfo_children():
            child.destroy()

    def show_approval(self, summary, decision):
        self.release_decision(False)  # une décision précédente est refusée
        self.pending_decision = decision
        self.set_step(3)
        records = self.records
        html = len({r["url"] for r in records
                    if r["status"] in {"success", "capture_error"}})
        limit = bool(self.maximum_seen) and (
            self.attempted >= self.maximum_seen)
        outcome = analysis_outcome(
            summary, self.stop.is_set(), limit, html if records else None)
        raw_summary = summary
        summary = {"relations": 0, "pages": 0, "captures": 0, "errors": 0,
                   "blocked": 0, "not_analyzed": 0, **summary}
        stats = (
            ("Découvertes", summary["pages"]),
            ("HTML accessibles", html),
            ("Captures proposées", summary["captures"]),
            ("Déjà présentes", sum(bool(r.get("screenshot"))
                                   for r in records)),
            ("Erreurs", summary["errors"]),
            ("Bloquées robots", summary["blocked"]),
            ("Ressources", sum(r["status"] == "resource" for r in records)),
            ("Externes", sum(r["status"] == "external" for r in records)),
            ("Non analysées", summary["not_analyzed"]),
            ("Limite atteinte", "Oui" if limit else "Non"),
        )
        self.close_approval_panel()
        frame = self.approval_frame
        self.show_banner(frame)
        inner = tk.Frame(frame, bg=ui.SURFACE)
        inner.pack(fill="x", padx=ui.SPACE_4, pady=ui.SPACE_3)
        header = tk.Frame(inner, bg=ui.SURFACE)
        header.pack(fill="x")
        buttons = tk.Frame(header, bg=ui.SURFACE)
        buttons.pack(side="right")
        go = self.button(
            buttons, "Lancer les captures",
            lambda: self.resolve_approval(True), kind="primary", icon="play")
        go.pack(side="left")
        self.button(
            buttons, "Refuser et sauvegarder",
            lambda: self.resolve_approval(False),
        ).pack(side="left", padx=(ui.SPACE_2, 0))
        go.bind("<Return>", lambda _e: self.resolve_approval(True))
        tk.Label(header, text=f"{outcome} — valider les captures ?",
                 bg=ui.SURFACE, fg=ui.INK, font=self.theme.title
                 ).pack(side="left")
        grid = tk.Frame(inner, bg=ui.SURFACE)
        grid.pack(fill="x", pady=ui.SPACE_2)
        for position, (title, value) in enumerate(stats):
            cell = tk.Frame(grid, bg=ui.SURFACE)
            cell.grid(row=position // 5, column=position % 5, sticky="w",
                      padx=(0, ui.SPACE_4), pady=ui.SPACE_1)
            tk.Label(cell, text=str(value), bg=ui.SURFACE, fg=ui.TEXT,
                     font=self.theme.bold).pack(side="left")
            tk.Label(cell, text=f" {title}", bg=ui.SURFACE, fg=ui.MUTED,
                     font=self.theme.small).pack(side="left")
        tk.Label(
            inner, bg=ui.SURFACE, fg=ui.TEXT_SECONDARY, font=self.theme.small,
            wraplength=700, justify="left",
            text="Toutes les captures proposées seront lancées ; refuser "
                 "conserve l’analyse pour une reprise.",
        ).pack(anchor="w")
        self.build_sitemap_section(inner, raw_summary)
        self.approval_go = go
        go.focus_set()
        self.status.set("En attente de votre validation avant les captures.")

    def build_sitemap_section(self, parent, summary):
        """Comparaison sitemap / liens et suggestion de limite (sans effet
        automatique : la limite ne change que sur clic explicite)."""
        self.suggested_limit = None
        if "sitemap_urls_in_scope" not in summary:
            return
        box = tk.Frame(parent, bg=ui.SURFACE_MUTED)
        box.pack(fill="x", pady=(ui.SPACE_2, 0))
        self.sitemap_box = box
        inner = tk.Frame(box, bg=ui.SURFACE_MUTED)
        inner.pack(fill="x", padx=ui.SPACE_3, pady=ui.SPACE_2)
        total = int(summary.get("sitemap_urls_in_scope") or 0)

        def line(value):
            tk.Label(inner, text=value, bg=ui.SURFACE_MUTED, fg=ui.TEXT,
                     font=self.theme.small, anchor="w", justify="left",
                     wraplength=700).pack(fill="x")

        tk.Label(inner, text="Sitemap du site", bg=ui.SURFACE_MUTED, fg=ui.TEXT,
                 font=self.theme.bold, anchor="w").pack(fill="x")
        if not total:
            line("Aucun sitemap exploitable dans le périmètre (absent, "
                 "désactivé ou vide).")
        else:
            line(f"{total} URL du sitemap dans le périmètre.")
            line(f"{summary.get('sitemap_only', 0)} dans le sitemap mais pas "
                 "trouvées par les liens.")
            line(f"{summary.get('links_only', 0)} trouvées par les liens "
                 "mais absentes du sitemap.")
            line(f"{summary.get('sitemap_not_analyzed', 0)} non analysées "
                 "(au-delà de la limite).")
        line("Le sitemap n’est pas une garantie d’exhaustivité : il "
             "complète les liens, il ne les remplace pas.")
        suggested = int(summary.get("suggested_max_pages") or 0)
        if suggested > self.max_pages:
            self.suggested_limit = suggested
            line(f"Limite actuelle : {self.max_pages} pages. Pour tout "
                 f"analyser, {suggested} pages seraient nécessaires. La "
                 "limite n’est jamais modifiée automatiquement.")
            row = tk.Frame(inner, bg=ui.SURFACE_MUTED)
            row.pack(fill="x", pady=(ui.SPACE_1, 0))
            self.use_limit_button = self.button(
                row, f"Utiliser {suggested} comme limite",
                lambda: self.use_suggested_limit(suggested), height=32,
                bg=ui.SURFACE_MUTED)
            self.use_limit_button.pack(side="left")
            self.continue_limit_button = self.button(
                row, f"Poursuivre l’analyse avec {suggested} pages",
                lambda: self.continue_with_limit(suggested), height=32,
                bg=ui.SURFACE_MUTED)
            self.continue_limit_button.pack(side="left", padx=ui.SPACE_2)
            line("« Utiliser » ne fait que remplir le champ « Limite de "
                 "pages » (Réglages avancés) : il faudra ensuite « Refuser "
                 "et sauvegarder » puis « Reprendre ». « Poursuivre » "
                 "enchaîne ces deux étapes pour vous.")

    def use_suggested_limit(self, limit):
        """Remplit seulement le champ limite ; ne lance rien."""
        self.maximum.set(str(int(limit)))
        self.status.set(
            f"Limite de pages réglée sur {limit} (Configurer). "
            "Refusez et sauvegardez, puis reprenez pour l’appliquer.")

    def continue_with_limit(self, limit):
        """Refus (sauvegarde) puis reprise avec la nouvelle limite."""
        if self.pending_decision is None or self.closing:
            return
        self.maximum.set(str(int(limit)))
        self.continue_limit = int(limit)
        self.resolve_approval(False)

    def resolve_approval(self, approved):
        self.release_decision(approved)
        if approved:
            self.apply_phase("captures")
        else:
            self.status.set("Captures refusées — analyse sauvegardée.")

    # ------------------------------------------------------------------
    # Événements du moteur
    # ------------------------------------------------------------------
    def poll(self):
        for _ in range(100):
            try:
                event = self.events.get_nowait()
            except queue.Empty:
                break
            try:
                self.handle(event)
            except Exception:
                LOGGER.exception("Erreur d'interface")
                self.append_log("Erreur d'interface : consulter le terminal.")
        if self.closing:
            self.release_decision(False)
        if self.closing and (
            self.worker is None or not self.worker.is_alive()
        ):
            self.destroy_window()
            return
        self.poll_job = self.root.after(100, self.poll)

    def shutdown_pools(self):
        self.preview_pool.shutdown(wait=False, cancel_futures=True)
        self.thumb_pool.shutdown(wait=False, cancel_futures=True)

    def set_step(self, step):
        self.step = step

    def apply_phase(self, phase):
        step, name, unit = PHASES.get(phase, (self.step, phase, "pages"))
        self.phase_name, self.phase_unit = name, unit
        self.set_step(step)
        self.refresh_phase()

    def refresh_phase(self):
        text = self.phase_name or "Étape 1 · Configurer"
        if self.maximum_seen:
            text += (f" · {min(self.attempted, self.maximum_seen)} / "
                     f"{self.maximum_seen} {self.phase_unit}")
        self.phase.set(text)

    def handle(self, event):
        kind = event["kind"]
        if kind == "record":
            self.upsert(event["record"])
        elif kind == "graph":
            self.graph = event["graph"]
            self.map.set_graph(self.graph)
            self.schedule_refresh()
        elif kind == "phase":
            self.apply_phase(event["phase"])
        elif kind == "analysis_ready":
            decision = event["decision"]
            shown = False
            try:
                if not self.closing:
                    self.show_approval(event["summary"], decision)
                    shown = True
            finally:
                if not shown:
                    self.release_decision(False)
                    decision["approved"] = False
                    decision["event"].set()
        elif kind == "page":
            maximum = max(1, event["maximum"])
            self.attempted, self.maximum_seen = event["attempted"], maximum
            self.progress.configure(
                maximum=maximum, value=min(event["attempted"], maximum),
            )
            self.refresh_phase()
            if self.follow:
                self.current.set(event["url"])
        elif kind == "stage":
            self.status.set(f"{event['name']} : {event['state']}")
        elif kind == "title":
            if self.follow:
                self.current.set(f"{event['title']} — {event['url']}")
                self.inspector.show(
                    {"title": event["title"], "url": event["url"]}, live=True)
        elif kind == "log":
            self.append_log(
                redact_text(f"{event['level']} · {event['message']}"))
        elif kind == "screenshot":
            if self.follow:
                self.current_image = Path(event["path"])
                self.request_preview(event["acknowledged"])
            else:
                event["acknowledged"].set()
        elif kind == "thumb":
            self.map.add_thumb(event["key"], event["image"])
        elif kind in {"preview", "preview_error"}:
            acknowledged = event.get("acknowledged")
            try:
                if event["token"] == self.preview_token:
                    if kind == "preview":
                        self.photo = ImageTk.PhotoImage(
                            event["image"], master=self.root)
                        self.preview.configure(image=self.photo, text="")
                    else:
                        self.append_log(redact_text(event["message"]))
            finally:
                if acknowledged:
                    self.root.after(1000, acknowledged.set)
        elif kind == "finished" and self.operation == "capture":
            self.finish_capture(event)
        elif kind == "finished":
            self.release_decision(False)
            self.finish_operation()
            if self.continue_limit is not None:
                limit, self.continue_limit = self.continue_limit, None
                if not self.closing:
                    self.status.set(
                        f"Reprise avec une limite de {limit} pages…")
                    self.resume_directory(self.run_dir, max_pages=limit)
                    return
            stats = event["stats"]
            stopped = event["stopped"]
            title = "Exploration en pause" if stopped else "Traitement terminé"
            self.status.set(title)
            self.set_step(5)
            self.phase_name = "Étape 5 · Examiner"
            self.refresh_phase()
            self.flush_ui()
            if not self.closing:
                self.show_notice(
                    "warning" if stopped else "success",
                    f"{title} : {stats['screenshots']} captures · "
                    f"{stats['errors']} erreurs · {stats['blocked']} blocages."
                    " Consultez la galerie, retentez les problèmes ou "
                    "préparez le paquet Figma. Le périmètre exploré ne "
                    "garantit pas l’exhaustivité du site.",
                )
        elif kind == "figma":
            self.finish_operation()
            self.append_log(f"Paquet Figma : {event['path']}")
            self.show_figma_result(event)
            if not self.closing:
                self.status.set("Paquet Figma prêt — suivez le guide.")
                self.navigate("export")
        elif kind == "figma_import":
            self.finish_operation()
            self.append_log(f"Paquet Figma : {event['path']}")
            self.show_figma_result(event)
            bridge = event.get("bridge")
            if self.closing:
                if bridge is not None:
                    self.bridge = bridge
                    self.stop_bridge()
                return
            if bridge is not None:
                self.start_bridge_panel(bridge, event.get("open_error", ""))
            else:
                self.copy_path(event["path"])
                reason = event.get("bridge_error") or "Pont local indisponible."
                self.show_notice(
                    "warning",
                    f"{reason} Paquet préparé : {event['path']} (chemin "
                    "copié). Figma est ouvert : importez bundle.json depuis "
                    "le plugin (guide dans Exporter)."
                    + (" Ouverture de Figma impossible : "
                       + ui.ellipsize(event["open_error"], 200)
                       if event.get("open_error") else ""))
        elif kind == "webmap_progress":
            total = max(1, int(event["total"]))
            done = min(int(event["done"]), total)
            self.web_progress.configure(maximum=total, value=done)
            self.progress.configure(maximum=total, value=done)
        elif kind == "webmap":
            self.finish_operation()
            self.show_web_result(event["result"])
            self.append_log(f"Pack Web_Map : {event['result'].path}")
            if not self.closing:
                self.status.set("Pack Web_Map créé.")
                if event.get("open"):
                    webbrowser.open(event["result"].index_html.as_uri())
                else:
                    self.navigate("export")
        elif kind == "webmap_error":
            self.finish_operation()
            message = redact_text(str(event["message"]))
            self.append_log(message)
            self.web_report.configure(
                text="Échec de la création du pack : "
                     + ui.ellipsize(message, 400))
            self.status.set("Échec de l’export Web_Map.")
        elif kind == "consult":
            if self.closing:
                self.finish_operation()
            else:
                self.apply_consultation(event)
        elif kind == "consult_error":
            self.finish_operation()
            message = redact_text(str(event["message"]))
            self.append_log(message)
            self.status.set("Ouverture impossible.")
            if not self.closing:
                self.show_notice("danger", message)
        elif kind == "fatal":
            if self.operation == "capture":
                self.fail_capture(redact_text(str(event["message"])))
            self.continue_limit = None
            self.release_decision(False)
            self.finish_operation()
            message = redact_text(str(event["message"]))
            self.append_log(message)
            self.status.set("Erreur — voir le message ci-dessus.")
            if not self.closing:
                self.show_notice(
                    "danger",
                    f"L’opération a échoué : {ui.ellipsize(message, 400)}")

    def request_stop(self):
        if self.operation in {"crawl", "capture"}:
            self.capture_queue.clear()
            self.stop.set()
            self.release_decision(False)
            self.status.set("Arrêt demandé — sauvegarde des résultats…")

    def close(self):
        if self.busy:
            if not messagebox.askyesno(
                "Fermer", "Attendre l'arrêt du traitement puis fermer ?",
                parent=self.root,
            ):
                return
            self.closing = True
            self.stop_bridge()
            self.request_stop()
            self.release_decision(False)
            self.set_busy(True)
        else:
            self.closing = True
            self.release_decision(False)
            self.destroy_window()

    def destroy_window(self):
        """Annule les minuteries en attente puis ferme la fenêtre."""
        self.closing = True
        self.release_decision(False)
        self.stop_bridge()
        self.map.cancel_layout()
        self.map.hide_tip()
        for owner, name in ((self, "poll_job"), (self, "refresh_job"),
                            (self, "filter_job"), (self, "details_job"),
                            (self, "resize_job"), (self.map, "job")):
            job = getattr(owner, name, None)
            if job is not None:
                try:
                    self.root.after_cancel(job)
                except tk.TclError:
                    pass
                setattr(owner, name, None)
        self.shutdown_pools()
        self.root.destroy()


def launch_gui(parse_config, runner):
    """Contrat historique conservé ; interface branchée sur run_workflow."""
    try:
        root = tk.Tk()
    except tk.TclError as exc:
        raise RuntimeError("Session graphique indisponible.") from exc
    CrawlerApp(root, parse_config, runner)
    root.mainloop()
