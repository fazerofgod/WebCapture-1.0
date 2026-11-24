"""Préférences utilisateur et historiques des URL/dossiers de Web Capture."""

from __future__ import annotations

import json
import logging
import os
import re
import sys
from pathlib import Path
from urllib.parse import urlsplit

from crawl_assets import atomic_write

LOGGER = logging.getLogger("crawler.preferences")

HISTORY_LIMIT = 30
RECENT_RUNS_LIMIT = 8
FIGMA_FILES_LIMIT = 100
MAX_PREFERENCES_BYTES = 256 * 1024
FIGMA_HOSTS = frozenset({"figma.com", "www.figma.com"})
FIGMA_PATH = re.compile(r"^/(?:design|file|board|proto)/[A-Za-z0-9]{6,}(?:/\S*)?$")
FIGMA_URL_HELP = (
    "Lien refusé : il doit commencer par https://www.figma.com/ (ou "
    "https://figma.com/) suivi de design/, file/, board/ ou proto/ puis de la "
    "clé du fichier."
)


def preferences_path() -> Path:
    """Retourne le fichier de préférences propre à l'utilisateur."""
    if sys.platform == "darwin":
        parent = Path.home() / "Library" / "Application Support"
    elif os.name == "nt":
        parent = Path(
            os.environ.get(
                "APPDATA",
                str(Path.home() / "AppData" / "Roaming"),
            )
        )
    else:
        parent = Path(
            os.environ.get(
                "XDG_CONFIG_HOME",
                str(Path.home() / ".config"),
            )
        )
    return parent / "Web Capture" / "preferences.json"


def default_preferences() -> dict:
    """Retourne de nouvelles préférences, sans objet mutable partagé."""
    return {
        "schema": 1,
        "output_directory": str(Path("./output").resolve()),
        "url_history": [],
        "output_history": [],
        "figma_files": {},
        "recent_runs": [],
        "sidebar_collapsed": False,
    }


def recent_values(values: list[str]) -> list[str]:
    """Déduplique une liste ordonnée et borne sa taille."""
    result = []
    seen = set()

    for value in values:
        value = value.strip()
        if value and value not in seen:
            result.append(value)
            seen.add(value)
        if len(result) >= HISTORY_LIMIT:
            break

    return result


def normalize_directory(value: str) -> str:
    """Normalise un dossier sans le créer."""
    if not value.strip():
        raise ValueError("Le dossier ne doit pas être vide.")
    return str(Path(value).expanduser().resolve())


def read_preferences(path: Path) -> dict:
    """Lit les préférences sans masquer une corruption à l'appelant."""
    if not path.exists():
        return default_preferences()

    if path.stat().st_size > MAX_PREFERENCES_BYTES:
        raise ValueError("Le fichier de préférences est trop volumineux.")

    data = json.loads(path.read_text(encoding="utf-8"))

    if not isinstance(data, dict) or data.get("schema") != 1:
        raise ValueError("Format de préférences non pris en charge.")

    output = data.get("output_directory")
    if output is not None and not isinstance(output, str):
        raise ValueError("Dernier dossier enregistré invalide.")

    for key in ("url_history", "output_history"):
        values = data.get(key, [])
        if not isinstance(values, list) or not all(
            isinstance(value, str) for value in values
        ):
            raise ValueError(f"Historique invalide : {key}.")
        data[key] = recent_values(values)

    runs = data.get("recent_runs", [])
    if not isinstance(runs, list) or not all(isinstance(v, str) for v in runs):
        raise ValueError("Explorations récentes invalides.")
    data["recent_runs"] = recent_values(runs)[:RECENT_RUNS_LIMIT]

    data["sidebar_collapsed"] = data.get("sidebar_collapsed") is True

    files = data.get("figma_files", {})
    if not isinstance(files, dict) or not all(
        isinstance(k, str) and isinstance(v, str) for k, v in files.items()
    ):
        raise ValueError("Liens Figma invalides.")
    data["figma_files"] = dict(list(files.items())[-FIGMA_FILES_LIMIT:])

    if not output or not output.strip():
        data["output_directory"] = str(Path("./output").resolve())
    else:
        data["output_directory"] = normalize_directory(output)
        data["output_history"] = recent_values([
            data["output_directory"],
            *data["output_history"],
        ])

    return data


def load_preferences(path: Path | None = None) -> dict:
    """Charge les préférences ou des valeurs par défaut, sans effacer le fichier."""
    source = path or preferences_path()

    try:
        return read_preferences(source)
    except (OSError, ValueError, TypeError, RuntimeError):
        LOGGER.exception(
            "Préférences illisibles ; fichier conservé : %s",
            source,
        )
        return default_preferences()


def remember_choices(
    *,
    url: str | None = None,
    directory: str | None = None,
    path: Path | None = None,
) -> dict:
    """Mémorise les choix récents par écriture atomique.

    Un fichier existant invalide n'est pas remplacé silencieusement.
    Les clés supplémentaires connues d'autres versions sont conservées.
    """
    destination = path or preferences_path()
    data = read_preferences(destination)

    if url is not None:
        value = url.strip()
        if value:
            data["url_history"] = recent_values([
                value,
                *data["url_history"],
            ])

    if directory is not None:
        value = normalize_directory(directory)
        data["output_directory"] = value
        data["output_history"] = recent_values([
            value,
            *data["output_history"],
        ])

    _write(destination, data)
    return data


def _write(destination: Path, data: dict) -> None:
    atomic_write(
        destination,
        json.dumps(
            data,
            ensure_ascii=False,
            indent=2,
            allow_nan=False,
        ).encode("utf-8"),
    )


def load_output_directory(path: Path | None = None) -> str:
    """Conserve l'API précédemment proposée pour le dernier dossier."""
    return load_preferences(path)["output_directory"]


def save_output_directory(
    directory: str,
    path: Path | None = None,
) -> None:
    """Conserve l'API précédemment proposée de sauvegarde du dossier."""
    remember_choices(directory=directory, path=path)


# --- Liens Figma (par exploration) et explorations récentes -----------------
# Stockés uniquement dans le fichier de préférences de l'utilisateur, jamais
# dans le dossier d'une exploration.
def run_key(run_dir) -> str:
    return str(Path(run_dir).expanduser().resolve())


def validate_figma_url(value: str) -> str:
    """Retourne l'URL de fichier Figma nettoyée ou lève ``ValueError``."""
    text = (value or "").strip()
    if (not text or len(text) > 2048
            or any(ch.isspace() or ord(ch) < 32 for ch in text)):
        raise ValueError(FIGMA_URL_HELP)
    try:
        parts = urlsplit(text)
        port = parts.port
    except ValueError:
        raise ValueError(FIGMA_URL_HELP) from None
    if (parts.scheme != "https" or parts.hostname not in FIGMA_HOSTS
            or parts.username or parts.password or port is not None
            or not FIGMA_PATH.match(parts.path)):
        raise ValueError(FIGMA_URL_HELP)
    return text


def figma_url_for(run_dir, path: Path | None = None) -> str | None:
    """Lien Figma mémorisé pour cette exploration (ou ``None``)."""
    url = load_preferences(path).get("figma_files", {}).get(run_key(run_dir))
    if not url:
        return None
    try:
        return validate_figma_url(url)
    except ValueError:
        return None


def remember_figma_url(run_dir, url: str, path: Path | None = None) -> str:
    """Valide puis mémorise le lien ; ``ValueError`` si le lien est refusé."""
    clean = validate_figma_url(url)
    destination = path or preferences_path()
    data = read_preferences(destination)
    files = data["figma_files"]
    key = run_key(run_dir)
    files.pop(key, None)
    files[key] = clean
    data["figma_files"] = dict(list(files.items())[-FIGMA_FILES_LIMIT:])
    _write(destination, data)
    return clean


def forget_figma_url(run_dir, path: Path | None = None) -> bool:
    """Oublie le lien mémorisé ; retourne ``True`` s'il existait."""
    destination = path or preferences_path()
    data = read_preferences(destination)
    if data["figma_files"].pop(run_key(run_dir), None) is None:
        return False
    _write(destination, data)
    return True


def recent_runs(path: Path | None = None) -> list[str]:
    return list(load_preferences(path).get("recent_runs", []))


def remember_run(run_dir, path: Path | None = None) -> list[str]:
    """Place l'exploration en tête des projets récents."""
    destination = path or preferences_path()
    data = read_preferences(destination)
    data["recent_runs"] = recent_values(
        [run_key(run_dir), *data["recent_runs"]])[:RECENT_RUNS_LIMIT]
    _write(destination, data)
    return data["recent_runs"]


def sidebar_collapsed(path: Path | None = None) -> bool:
    """Barre latérale repliée en rail d'icônes (faux par défaut)."""
    return bool(load_preferences(path).get("sidebar_collapsed"))


def remember_sidebar_collapsed(value: bool,
                               path: Path | None = None) -> bool:
    """Mémorise l'état replié/déplié de la barre latérale."""
    destination = path or preferences_path()
    data = read_preferences(destination)
    data["sidebar_collapsed"] = bool(value)
    _write(destination, data)
    return data["sidebar_collapsed"]
