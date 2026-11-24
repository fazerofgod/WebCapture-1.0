"""Règle « lien de menu » partagée (carte web, paquet Figma).

Un lien transversal est « de menu » :
- si le manifeste fournit des zones pour la paire : toutes ses zones sont
  dans nav/header/footer ;
- sinon (repli) : sa cible est liée depuis au moins
  max(MENU_MIN_SOURCES, MENU_RATIO x nombre de pages) sources transversales.
"""

from __future__ import annotations

import json
from pathlib import Path

MENU_MIN_SOURCES = 5
MENU_RATIO = 0.3
MENU_ZONES = {"nav", "header", "footer"}


def read_manifest_edges(run_dir) -> list:
    """Arêtes brutes du manifeste (lecture seule, tolérante)."""
    try:
        manifest = json.loads(
            (Path(run_dir) / "manifest.json").read_text(encoding="utf-8"))
        edges = manifest.get("edges", [])
        return [e for e in edges if isinstance(e, dict)]
    except (OSError, ValueError, AttributeError):
        return []


def edge_context(raw_edges, resolve) -> dict:
    """{(s, t): {zones:set|None, visible:bool|None, new_window:bool}}.

    ``zones`` / ``visible`` ne sont présents que si le manifeste les fournit
    (champs optionnels) ; plusieurs occurrences d'une même paire sont fusionnées
    (zones réunies ; visible = au moins une occurrence visible).
    """
    info = {}
    for edge in raw_edges:
        s, t = resolve(edge.get("source", "")), resolve(edge.get("target", ""))
        if s is None or t is None or s == t:
            continue
        entry = info.setdefault(
            (s, t), {"zones": None, "visible": None, "new_window": False})
        zones = edge.get("zones")
        if isinstance(zones, (list, tuple)):
            entry["zones"] = (entry["zones"] or set()) | {
                str(z) for z in zones}
        visible = edge.get("visible")
        if isinstance(visible, bool):
            entry["visible"] = visible if entry["visible"] is None \
                else (entry["visible"] or visible)
        entry["new_window"] = entry["new_window"] or bool(edge.get("new_window"))
    return info


class MenuRule:
    """Classe les liens transversaux (s, t) en menu / hors menu."""

    def __init__(self, pairs, count):
        """``pairs`` : itérable de (s, t, is_tree, ...) ; ``count`` : pages."""
        self.sources_by_target = {}
        for pair in pairs:
            s, t, is_tree = pair[0], pair[1], pair[2]
            if not is_tree:
                self.sources_by_target.setdefault(t, set()).add(s)
        self.threshold = max(MENU_MIN_SOURCES, MENU_RATIO * count)

    def classify(self, s, t, info) -> tuple:
        """Retourne (menu, hidden) ; ``info`` = entrée d'edge_context."""
        info = info or {}
        zones = info.get("zones")
        if zones:
            menu = zones <= MENU_ZONES
            return menu, bool(menu and info.get("visible") is False)
        return len(self.sources_by_target.get(t, ())) >= self.threshold, False
