#!/bin/bash
# Lanceur macOS par double-clic.
# Toute la logique de préparation reste dans run.sh.

set -u

PROJECT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)" || exit 1

STATUS=0

if [[ ! -f "$PROJECT_DIR/run.sh" ]]; then
    printf '\n[ERREUR] run.sh est introuvable dans :\n%s\n' \
        "$PROJECT_DIR" >&2
    STATUS=1
else
    /bin/bash "$PROJECT_DIR/run.sh" "$@"
    STATUS=$?
fi

if [[ "$STATUS" -ne 0 ]]; then
    printf '\nLe lancement s’est terminé avec le code %s.\n' "$STATUS" >&2
    printf 'Consultez les messages ci-dessus.\n' >&2

    if [[ -t 0 ]]; then
        printf '\nAppuyez sur Entrée pour terminer…'
        IFS= read -r REPLY || true
    fi
fi

exit "$STATUS"
