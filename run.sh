#!/bin/bash
# Lanceur canonique du projet Web Capture.
# Compatible avec le Bash fourni par macOS.

set -Eeuo pipefail

PROJECT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
cd "$PROJECT_DIR"

# Le Finder peut fournir un PATH réduit.
export PATH="/opt/homebrew/bin:/usr/local/bin:${PATH:-/usr/bin:/bin}"

VENV_DIR="$PROJECT_DIR/.venv"
VENV_PYTHON="$VENV_DIR/bin/python"
REQUIREMENTS="$PROJECT_DIR/requirements.txt"
DEPENDENCY_STAMP="$VENV_DIR/.web_capture_dependencies"

info() {
    printf '\n[Web Capture] %s\n' "$*"
}

fail() {
    printf '\n[ERREUR] %s\n' "$*" >&2
    exit 1
}

on_error() {
    local status=$?
    printf '\n[ERREUR] Échec du lancement, ligne %s, code %s.\n' \
        "$1" "$status" >&2
    exit "$status"
}

trap 'on_error "$LINENO"' ERR

if [[ -t 1 && -n "${TERM:-}" && "${TERM:-}" != "dumb" ]]; then
    printf '\033[2J\033[H'
fi

printf '%s\n' "=========================================="
printf '%s\n' "             WEB CAPTURE"
printf '%s\n' "=========================================="
printf 'Projet : %s\n' "$PROJECT_DIR"

[[ -f "$PROJECT_DIR/crawler.py" ]] \
    || fail "crawler.py est introuvable dans $PROJECT_DIR."

[[ -f "$REQUIREMENTS" ]] \
    || fail "requirements.txt est introuvable."

# Ne jamais recréer ou remplacer automatiquement un environnement existant.
if [[ -e "$VENV_DIR" || -L "$VENV_DIR" ]]; then
    [[ -x "$VENV_PYTHON" ]] || fail \
        ".venv existe mais son Python est inutilisable. Aucun fichier supprimé."
else
    info "Recherche de Python pour créer l'environnement."

    if [[ -n "${WEB_CAPTURE_PYTHON:-}" ]]; then
        BASE_PYTHON="$WEB_CAPTURE_PYTHON"
    else
        BASE_PYTHON="$(command -v python3 || true)"
    fi

    [[ -n "$BASE_PYTHON" && -x "$BASE_PYTHON" ]] || fail \
        "Python introuvable. Installez Python 3.10+ ou définissez WEB_CAPTURE_PYTHON."

    "$BASE_PYTHON" -c '
import sys
if sys.version_info < (3, 10):
    raise SystemExit("Python 3.10 ou supérieur est requis.")
'

    # Avant de créer un environnement graphique, vérifier le Python source.
    if [[ "$#" -eq 0 ]]; then
        if ! "$BASE_PYTHON" -c 'import tkinter, _tkinter'; then
            VERSION="$("$BASE_PYTHON" -c \
                'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")')"
            printf '\nTkinter manque dans : %s\n' "$BASE_PYTHON" >&2
            printf 'Pour un Python Homebrew, installez le support correspondant :\n' >&2
            printf '  brew install python-tk@%s\n' "$VERSION" >&2
            fail "Corrigez Tkinter, puis relancez. Aucun environnement créé."
        fi
    fi

    info "Création de .venv."
    "$BASE_PYTHON" -m venv "$VENV_DIR"
fi

info "Vérification de Python."

"$VENV_PYTHON" -c '
import sys
print("Interpréteur :", sys.executable)
print("Version      :", sys.version.split()[0])
if sys.version_info < (3, 10):
    raise SystemExit("Python 3.10 ou supérieur est requis.")
'

# Sans argument, crawler.py lance l'interface graphique.
# En CLI, Tkinter n'est pas requis.
if [[ "$#" -eq 0 ]]; then
    info "Vérification de Tkinter."

    if ! "$VENV_PYTHON" -c 'import tkinter, _tkinter'; then
        VERSION="$("$VENV_PYTHON" -c \
            'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")')"

        printf '\nTkinter est indisponible dans cet environnement.\n' >&2
        printf 'Pour votre Python Homebrew, essayez :\n' >&2
        printf '  brew install python-tk@%s\n' "$VERSION" >&2
        printf '\nPuis vérifiez avec :\n' >&2
        printf '  "%s" -m tkinter\n' "$VENV_PYTHON" >&2
        fail "Interface graphique non lancée. .venv et les résultats sont conservés."
    fi
fi

info "Vérification de pip."

if ! "$VENV_PYTHON" -m pip --version; then
    info "Initialisation de pip dans .venv."
    "$VENV_PYTHON" -m ensurepip --upgrade
fi

# Signature des dépendances et de l'interpréteur.
CURRENT_SIGNATURE="$("$VENV_PYTHON" - "$REQUIREMENTS" <<'PY'
import hashlib
import platform
import sys
from pathlib import Path

requirements = Path(sys.argv[1]).read_bytes()
identity = (
    sys.version
    + sys.base_prefix
    + platform.machine()
).encode("utf-8")

print(hashlib.sha256(requirements + identity).hexdigest())
PY
)"

SAVED_SIGNATURE=""
if [[ -f "$DEPENDENCY_STAMP" ]]; then
    SAVED_SIGNATURE="$(cat "$DEPENDENCY_STAMP")"
fi

INSTALL_DEPENDENCIES=0

if [[ "$CURRENT_SIGNATURE" != "$SAVED_SIGNATURE" ]]; then
    INSTALL_DEPENDENCIES=1
elif ! "$VENV_PYTHON" -c \
    'import playwright.async_api, PIL.Image, protego' >/dev/null 2>&1; then
    INSTALL_DEPENDENCIES=1
elif ! "$VENV_PYTHON" -m pip check >/dev/null 2>&1; then
    INSTALL_DEPENDENCIES=1
fi

if [[ "$INSTALL_DEPENDENCIES" -eq 1 ]]; then
    info "Installation ou mise à jour des dépendances du projet."
    "$VENV_PYTHON" -m pip install -r "$REQUIREMENTS"
    "$VENV_PYTHON" -m pip check
    "$VENV_PYTHON" -c \
        'import playwright.async_api, PIL.Image, protego'
    printf '%s\n' "$CURRENT_SIGNATURE" > "$DEPENDENCY_STAMP"
else
    info "Dépendances déjà préparées : installation ignorée."
fi

info "Vérification des navigateurs Playwright."
"$VENV_PYTHON" -m playwright install chromium webkit

# Chemins relatifs au projet, jamais /data à la racine du système.
mkdir -p "$PROJECT_DIR/data/logs"

if [[ "$#" -eq 0 ]]; then
    info "Ouverture de l'interface graphique."
else
    info "Lancement du crawler en ligne de commande."
fi

# exec conserve le code de sortie et transmet les signaux à Python.
exec "$VENV_PYTHON" "$PROJECT_DIR/crawler.py" "$@"
