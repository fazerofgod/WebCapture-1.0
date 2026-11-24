"""Tests du masquage et de la classification des diagnostics."""

import json

from crawl_diagnostics import (
    classify_record,
    format_cumulative,
    format_error_record,
    redact_text,
    sanitize_data,
)


def test_cookie_header_is_redacted():
    text = (
        "Route.fetch: read EADDRNOTAVAIL\n"
        "  - cookie: session=FAKE_SESSION; language=en\n"
        "  - accept: text/html\n"
    )

    result = redact_text(text)

    assert "FAKE_SESSION" not in result
    assert "cookie: [MASQUÉ]" in result
    assert "accept: text/html" in result


def test_authorization_header_is_redacted():
    result = redact_text(
        "Authorization: Bearer FAKE_TOKEN\nContent-Type: text/html"
    )

    assert "FAKE_TOKEN" not in result
    assert "Content-Type: text/html" in result


def test_sensitive_query_parameter_is_redacted():
    result = redact_text(
        "https://example.com/page?access_token=FAKE_TOKEN&version=2"
    )

    assert "FAKE_TOKEN" not in result
    assert "version=2" in result


def test_nested_report_is_sanitized():
    report = {
        "headers": {"Cookie": "session=FAKE_SESSION"},
        "traceback": "Failure\n  - authorization: Bearer FAKE_TOKEN\n",
    }

    result = sanitize_data(report)
    serialized = json.dumps(result)

    assert "FAKE_SESSION" not in serialized
    assert "FAKE_TOKEN" not in serialized

    # La fonction ne modifie pas l'objet original.
    assert report["headers"]["Cookie"] == "session=FAKE_SESSION"


def test_old_report_is_redacted_when_copied(tmp_path):
    folder = tmp_path / "diagnostics" / "sample"
    folder.mkdir(parents=True)
    path = folder / "report.json"
    path.write_text(
        json.dumps({
            "message": "Failure\n  - cookie: session=FAKE_SESSION\n",
            "traceback": "Failure\n  - cookie: session=FAKE_SESSION\n",
        }),
        encoding="utf-8",
    )
    record = {
        "url": "https://example.com/",
        "status": "error",
        "error": f"Network error\nRapport : {path}",
    }

    result = format_error_record(record, tmp_path)

    assert "FAKE_SESSION" not in result
    assert "MASQUÉ" in result

    # L'ancien fichier reste inchangé.
    assert "FAKE_SESSION" in path.read_text(encoding="utf-8")


def test_410_is_not_recommended_for_automatic_retry():
    category, recommendation = classify_record({
        "status": "error",
        "error": "HTTP 410 Gone pour https://example.com/removed",
    })

    assert "410" in category
    assert "Ne pas relancer en boucle" in recommendation


def test_network_error_is_identified_as_retry_candidate():
    category, _ = classify_record({
        "status": "error",
        "error": "Route.fetch: read EADDRNOTAVAIL",
    })

    assert "Erreur réseau" in category


def test_cumulative_classifies_all_selected_entries():
    text = format_cumulative([
        {
            "url": "https://example.com/missing",
            "status": "error",
            "error": "HTTP 404 Not Found",
        },
        {
            "url": "https://example.com/signin",
            "status": "blocked",
            "error": "robots.txt interdit",
        },
    ])

    assert "2 entrée(s)" in text
    assert "HTTP 404 — introuvable" in text
    assert "Exclusion robots.txt" in text


def test_inline_headers_and_bearer_are_masked():
    """En-têtes au milieu d'une ligne (texte d'exception sur une ligne)."""
    from crawl_diagnostics import redact_text
    samples = {
        "HTTP 404 Not Found Cookie: sessionid=FAKE_INLINE_1; a=b": "FAKE_INLINE_1",
        "err authorization: Bearer FAKE_INLINE_TOKEN_2": "FAKE_INLINE_TOKEN_2",
        "resp Set-Cookie: sid=FAKE_INLINE_3": "FAKE_INLINE_3",
        "token Bearer FAKEINLINEBEARER4": "FAKEINLINEBEARER4",
    }
    for text, secret in samples.items():
        assert secret not in redact_text(text), text
    # Pas de double masquage ni de perte d'espace.
    assert redact_text("Cookie: s=2") == "Cookie: [MASQUÉ]"
    assert redact_text("No cookie here: ok?") == "No cookie here: ok?"
