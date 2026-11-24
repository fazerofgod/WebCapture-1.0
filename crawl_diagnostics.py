"""Filtrage, classification et préparation sûre des diagnostics.

Ce module ne modifie pas les manifestes et ne lance aucune requête.
Le masquage est une protection de diagnostic, pas une garantie
d'anonymisation du contenu des pages ou des captures.
"""

from __future__ import annotations

import json
import logging
import re
from collections import Counter
from pathlib import Path
from typing import Any

LOGGER = logging.getLogger("crawler.diagnostics")

MAX_REPORT_BYTES = 1024 * 1024

ERROR_STATUSES = frozenset({"error", "capture_error", "degraded"})
PROBLEM_STATUSES = ERROR_STATUSES | {"blocked"}

FILTERS = (
    "Tout",
    "Erreurs",
    "Bloquées",
    "Erreurs + bloquées",
    "Exclues",
)

FILTER_STATUSES = {
    "Tout": None,
    "Erreurs": ERROR_STATUSES,
    "Bloquées": frozenset({"blocked"}),
    "Erreurs + bloquées": PROBLEM_STATUSES,
    "Exclues": frozenset({"external", "resource"}),
}

SENSITIVE_KEYS = frozenset({
    "cookie",
    "set-cookie",
    "authorization",
    "proxy-authorization",
    "x-api-key",
    "api-key",
    "api_key",
    "apikey",
    "access_token",
    "refresh_token",
    "id_token",
    "token",
    "client_secret",
    "secret",
    "password",
    "passwd",
})

_HEADER_NAMES = (
    r"cookie|set-cookie|authorization|proxy-authorization|"
    r"x-api-key|api-key"
)

SENSITIVE_HEADER_PATTERN = re.compile(
    r"(?im)^("
    r"[ \t]*(?:-[ \t]*)?"
    r"(?:" + _HEADER_NAMES + r")"
    r"[ \t]*:[ \t]*"
    r")[^\r\n]*"
)

# Représentation Python/JSON d'un dict d'en-têtes dans un message.
SENSITIVE_QUOTED_HEADER_PATTERN = re.compile(
    r"(?i)(['\"](?:" + _HEADER_NAMES + r")['\"][ \t]*:[ \t]*)"
    r"(?:'[^'\r\n]*'|\"[^\"\r\n]*\")"
)

# En-tête sensible au milieu d'une ligne (« HTTP 404 Cookie: a=b »).
# Masque la fin de la ligne : on préfère perdre du contexte que fuiter.
SENSITIVE_INLINE_HEADER_PATTERN = re.compile(
    r"(?i)(?<![\w'\"-])((?:" + _HEADER_NAMES + r")[ \t]*:[ \t]*)"
    r"(?![ \t]*\[MASQUÉ\])(?=[ \t]*\S)[^\r\n]+"
)

# Jeton porteur isolé (« Bearer abc.def »), hors en-tête reconnu.
SENSITIVE_BEARER_PATTERN = re.compile(
    r"(?i)\b(bearer[ \t]+)(?!\[MASQUÉ\])[A-Za-z0-9._~+/=-]{8,}"
)

SENSITIVE_QUERY_PATTERN = re.compile(
    r"(?i)([?&;](?:"
    r"access_token|refresh_token|id_token|token|"
    r"api_key|apikey|key|sig|signature|session|sid|"
    r"client_secret|secret|password|passwd|auth|code"
    r")=)[^&#\s\"'<>]*"
)

TRANSIENT_NETWORK_MARKERS = (
    "EADDRNOTAVAIL",
    "ECONNRESET",
    "ECONNREFUSED",
    "ETIMEDOUT",
    "EAI_AGAIN",
    "ERR_CONNECTION_RESET",
    "ERR_CONNECTION_CLOSED",
    "ERR_TIMED_OUT",
)

TRANSIENT_HTTP_STATUSES = frozenset({429, 500, 502, 503, 504})


def redact_text(value: str) -> str:
    """Masque les en-têtes sensibles et paramètres secrets connus.

    Le texte est supposé déjà décodé. Pour un rapport JSON,
    utiliser sanitize_data() avant json.dumps().
    """
    if not isinstance(value, str):
        value = str(value)
    text = SENSITIVE_HEADER_PATTERN.sub(
        lambda match: match.group(1) + "[MASQUÉ]",
        value,
    )
    text = SENSITIVE_QUOTED_HEADER_PATTERN.sub(
        lambda match: match.group(1) + '"[MASQUÉ]"',
        text,
    )
    text = SENSITIVE_INLINE_HEADER_PATTERN.sub(
        lambda match: match.group(1) + "[MASQUÉ]",
        text,
    )
    text = SENSITIVE_BEARER_PATTERN.sub(
        lambda match: match.group(1) + "[MASQUÉ]",
        text,
    )
    return SENSITIVE_QUERY_PATTERN.sub(
        lambda match: match.group(1) + "[MASQUÉ]",
        text,
    )


def sanitize_data(value: Any) -> Any:
    """Retourne une copie récursive avec données sensibles connues masquées."""
    if isinstance(value, str):
        return redact_text(value)

    if isinstance(value, dict):
        result = {}
        for key, child in value.items():
            normalized_key = str(key).strip().casefold()
            if normalized_key in SENSITIVE_KEYS:
                result[key] = "[MASQUÉ]"
            else:
                result[key] = sanitize_data(child)
        return result

    if isinstance(value, list):
        return [sanitize_data(child) for child in value]

    if isinstance(value, tuple):
        return tuple(sanitize_data(child) for child in value)

    return value


def matches_record(
    record: dict[str, Any],
    query: str = "",
    category: str = "Tout",
) -> bool:
    """Combine un filtre de statut et une recherche textuelle."""
    if category not in FILTER_STATUSES:
        raise ValueError(f"Filtre inconnu : {category}")

    statuses = FILTER_STATUSES[category]
    if statuses is not None and record.get("status") not in statuses:
        return False

    searchable = " ".join(
        str(record.get(key, ""))
        for key in (
            "title",
            "url",
            "requested_url",
            "parent",
            "status",
            "depth",
            "error",
        )
    )
    return query.strip().casefold() in searchable.casefold()


def diagnostic_path(
    root: Path,
    record: dict[str, Any],
) -> Path | None:
    """Retrouve uniquement un report.json situé sous diagnostics/."""
    boundary = (root / "diagnostics").resolve()
    prefix = "Rapport :"

    for line in reversed(str(record.get("error", "")).splitlines()):
        line = line.strip()
        if not line.startswith(prefix):
            continue

        value = line[len(prefix):].strip()
        if not value:
            continue

        candidate = Path(value).expanduser()
        if not candidate.is_absolute():
            candidate = root / candidate

        candidate = candidate.resolve()

        if (
            candidate.name == "report.json"
            and candidate.is_relative_to(boundary)
            and candidate.is_file()
        ):
            return candidate

    return None


def read_diagnostic(
    root: Path | None,
    record: dict[str, Any],
) -> tuple[dict[str, Any] | None, str]:
    """Charge et assainit un rapport sans modifier son fichier original."""
    if root is None:
        return None, ""

    try:
        path = diagnostic_path(root, record)
        if path is None:
            return None, "Aucun rapport local disponible."

        if path.stat().st_size > MAX_REPORT_BYTES:
            return None, "Rapport supérieur à 1 Mio : non incorporé."

        report = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(report, dict):
            raise ValueError("Un objet JSON est attendu.")

        return sanitize_data(report), ""

    except (OSError, ValueError, RuntimeError) as exc:
        # Le chemin et le message sont assainis avant journalisation.
        message = redact_text(str(exc))
        LOGGER.warning("Diagnostic inaccessible : %s", message)
        return None, f"Lecture du diagnostic impossible : {message}"


def http_status(
    record: dict[str, Any],
    report: dict[str, Any] | None,
) -> int | None:
    """Lit le statut structuré, puis l'ancien message en dernier recours."""
    http = (report or {}).get("http")
    if isinstance(http, dict):
        status = http.get("status")
        if isinstance(status, int):
            return status

    match = re.search(
        r"\bHTTP\s+([1-5][0-9]{2})\b",
        str(record.get("error", "")),
    )
    return int(match.group(1)) if match else None


def classify_record(
    record: dict[str, Any],
    report: dict[str, Any] | None = None,
) -> tuple[str, str]:
    """Retourne une catégorie et une recommandation sans changer le statut."""
    status = record.get("status")

    if status == "degraded":
        return (
            "Capture dégradée",
            "Le serveur a répondu en erreur (HTTP 5xx) avec du contenu "
            "HTML : la capture montre cette page d'erreur et n'est pas un "
            "succès. Conserver le statut serveur ; retenter plus tard.",
        )

    if status == "blocked":
        return (
            "Exclusion robots.txt",
            "Ne pas retenter automatiquement. Relire la politique lors "
            "d'une reprise explicite.",
        )

    if status == "external":
        return (
            "Destination externe",
            "Conserver le lien dans la cartographie sans élargir "
            "automatiquement le périmètre.",
        )

    if status == "resource":
        return (
            "Ressource non HTML",
            "Conserver la ressource comme lien, sans demander "
            "de screenshot de page HTML.",
        )

    code = http_status(record, report)

    if code == 404:
        return (
            "HTTP 404 — introuvable",
            "Vérifier le lien depuis la page source. Une alternative "
            "éventuelle doit être vérifiée, pas substituée silencieusement.",
        )

    if code == 410:
        return (
            "HTTP 410 — supprimée",
            "Conserver l'anomalie. Ne pas relancer en boucle une ressource "
            "déclarée supprimée.",
        )

    if code in TRANSIENT_HTTP_STATUSES:
        return (
            f"HTTP {code} — nouvelle tentative possible",
            "Retenter un nombre limité de fois, avec temporisation. "
            "Conserver le statut serveur même si du contenu est visible.",
        )

    if code in {401, 403}:
        return (
            f"HTTP {code} — accès refusé",
            "Vérifier les autorisations d'accès. Ne pas contourner "
            "l'authentification ou les restrictions.",
        )

    if code is not None:
        return (
            f"HTTP {code}",
            "Examiner la réponse et la page source avant de décider "
            "d'une nouvelle tentative.",
        )

    message = str(record.get("error", ""))
    if any(marker in message for marker in TRANSIENT_NETWORK_MARKERS):
        return (
            "Erreur réseau — nouvelle tentative possible",
            "Retenter la page de façon bornée. Si l'erreur persiste, "
            "examiner le réseau local, le VPN et les connexions.",
        )

    if "timeout" in message.casefold() or "timed out" in message.casefold():
        return (
            "Délai dépassé",
            "Retenter de façon bornée et vérifier si la page est lente "
            "ou conserve une activité permanente.",
        )

    if status == "capture_error":
        return (
            "Échec de capture",
            "Examiner le diagnostic visuel et la taille de la page.",
        )

    if "Redirection hors périmètre ou invalide" in message:
        return (
            "Ancienne redirection non qualifiée",
            "Le rapport ne contient pas nécessairement la destination. "
            "Ne pas la deviner.",
        )

    return (
        "Autre résultat",
        "Consulter le message et le diagnostic associé.",
    )


def _format_record(
    record: dict[str, Any],
    report: dict[str, Any] | None,
    notice: str,
) -> str:
    """Formate une entrée déjà chargée et assainie."""
    record = sanitize_data(record)
    category, recommendation = classify_record(record, report)

    lines = [
        "=" * 68,
        f"Titre : {record.get('title') or '(sans titre)'}",
        f"Statut enregistré : {record.get('status', '?')}",
        f"Catégorie : {category}",
        f"URL demandée : "
        f"{record.get('requested_url') or record.get('url', '')}",
        f"URL enregistrée : {record.get('url', '')}",
        f"Page source : {record.get('parent') or '(non enregistrée)'}",
        f"Niveau : {record.get('depth', '?')}",
        "",
        "RECOMMANDATION",
        recommendation,
        "",
        "MESSAGE ENREGISTRÉ",
        str(record.get("error") or "(aucun)"),
    ]

    if record.get("status") == "blocked":
        lines.extend([
            "",
            "Il peut n'y avoir aucune navigation HTTP vers cette page.",
        ])

    if notice:
        lines.extend(["", notice])

    if report is not None:
        code = http_status(record, report)
        http = report.get("http")
        if isinstance(http, dict) and code is not None:
            lines.extend([
                "",
                f"HTTP : {code} {http.get('status_text', '')}",
            ])

        lines.extend([
            "",
            "DIAGNOSTIC COMPLET — DONNÉES SENSIBLES CONNUES MASQUÉES",
            json.dumps(report, ensure_ascii=False, indent=2),
        ])

    return redact_text("\n".join(lines))


def format_error_record(
    record: dict[str, Any],
    root: Path | None = None,
) -> str:
    """Prépare le détail d'une page, compatible avec les tests existants."""
    report, notice = read_diagnostic(root, record)
    return _format_record(record, report, notice)


def format_cumulative(
    records: list[dict[str, Any]],
    root: Path | None = None,
) -> str:
    """Prépare le cumul des statuts, catégories et diagnostics sélectionnés."""
    statuses: Counter[str] = Counter()
    categories: Counter[str] = Counter()
    loaded = []

    for record in records:
        report, notice = read_diagnostic(root, record)
        category, _ = classify_record(record, report)
        statuses[str(record.get("status", "?"))] += 1
        categories[category] += 1
        loaded.append((record, report, notice))

    lines = [
        "WEB CAPTURE — DIAGNOSTIC CUMULÉ",
        f"{len(records)} entrée(s)",
        "",
        "STATUTS ENREGISTRÉS",
        *(
            f"- {name} : {count}"
            for name, count in sorted(statuses.items())
        ),
        "",
        "CATÉGORIES",
        *(
            f"- {name} : {count}"
            for name, count in sorted(categories.items())
        ),
        "",
        "Les résultats d'origine ne sont pas modifiés.",
        "Les en-têtes sensibles connus sont masqués dans ce texte.",
        "Les captures et le contenu des pages peuvent rester confidentiels.",
        "",
    ]

    for record, report, notice in loaded:
        lines.append(_format_record(record, report, notice))
        lines.append("")

    return redact_text("\n".join(lines))


_CATEGORY_LINE = re.compile(r"Catégorie\s*:\s*([a-z0-9_]+)")
_RETRY_NONE_STATUSES = frozenset({"blocked", "external", "resource", "duplicate"})
_RETRY_NONE_CATEGORIES = frozenset({
    "robots", "external_redirect", "external", "resource", "download",
})
_RETRY_ENABLED_CATEGORIES = frozenset({
    "network", "timeout", "http_429", "http_5xx", "capture_failed",
    "internal",
})
_RETRY_DISABLED_REASONS = {
    "http_404": (
        "Page introuvable (404) : une nouvelle capture donnerait le "
        "même résultat."
    ),
    "http_410": (
        "Page supprimée (410) : une nouvelle capture donnerait le "
        "même résultat."
    ),
    "http_401_403": (
        "Accès refusé (401/403) : une nouvelle capture donnerait le "
        "même résultat sans autorisation d'accès."
    ),
}


def capture_retry_state(record: Any) -> tuple[str | None, str]:
    """Éligibilité du bouton « Retenter la capture » (fonction pure).

    Retourne ("enabled" | "disabled" | None, raison). None : pas de bouton.
    Accepte un dict ou un PageRecord ; aucune lecture disque ni réseau.
    """
    def field(name: str) -> Any:
        if isinstance(record, dict):
            return record.get(name)
        return getattr(record, name, None)

    if field("screenshot"):
        return None, ""
    status = str(field("status") or "")
    if status in _RETRY_NONE_STATUSES:
        return None, ""
    error = str(field("error") or "")
    found = _CATEGORY_LINE.search(error)
    category = found.group(1) if found else None
    if category is None and status == "error":
        code = http_status(
            record if isinstance(record, dict) else {"error": error}, None
        )
        category = {
            404: "http_404", 410: "http_410", 401: "http_401_403",
            403: "http_401_403", 429: "http_429",
        }.get(code, "http_5xx" if code and 500 <= code < 600 else None)
    if category in _RETRY_NONE_CATEGORIES:
        return None, ""
    if category in _RETRY_DISABLED_REASONS:
        return "disabled", _RETRY_DISABLED_REASONS[category]
    if status == "success" or status in {"capture_error", "degraded"}:
        return "enabled", "Retenter la capture"
    if status == "error" and category in _RETRY_ENABLED_CATEGORIES:
        return "enabled", "Retenter la capture"
    return None, ""
