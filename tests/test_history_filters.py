"""Tests des filtres et de la préparation des diagnostics à copier."""

import json

import pytest

from crawler_gui import (
    diagnostic_path,
    format_error_record,
    matches_record,
)


def make_record(status="error", error="HTTP 404 Not Found"):
    return {
        "url": "https://example.com/missing",
        "requested_url": "https://example.com/missing",
        "title": "Page absente",
        "depth": 2,
        "parent": "https://example.com/products/",
        "status": status,
        "error": error,
        "screenshot": None,
    }


@pytest.mark.parametrize(
    ("status", "category", "expected"),
    [
        ("error", "Erreurs", True),
        ("capture_error", "Erreurs", True),
        ("blocked", "Erreurs", False),
        ("blocked", "Bloquées", True),
        ("error", "Bloquées", False),
        ("blocked", "Erreurs + bloquées", True),
        ("capture_error", "Erreurs + bloquées", True),
        ("success", "Erreurs + bloquées", False),
        ("success", "Tout", True),
    ],
)
def test_status_filter(status, category, expected):
    assert matches_record(make_record(status), "", category) is expected


def test_query_searches_error_and_parent():
    record = make_record()
    assert matches_record(record, "404", "Erreurs")
    assert matches_record(record, "/products/", "Erreurs")
    assert not matches_record(record, "timeout", "Erreurs")


def test_report_is_included_when_available(tmp_path):
    folder = tmp_path / "diagnostics" / "sample"
    folder.mkdir(parents=True)
    path = folder / "report.json"
    path.write_text(
        json.dumps({
            "stage": "Navigation",
            "exception_type": "HTTPResponseError",
            "http": {
                "status": 404,
                "status_text": "Not Found",
                "url": "https://example.com/missing",
                "headers": {"content-type": "text/html"},
            },
            "page": {"text_excerpt": "Page not found"},
            "traceback": "Example traceback",
        }),
        encoding="utf-8",
    )
    record = make_record(error=f"HTTP 404\nRapport : {path}")

    text = format_error_record(record, tmp_path)

    assert "HTTP : 404 Not Found" in text
    assert "Page not found" in text
    assert "Example traceback" in text
    assert "https://example.com/products/" in text


def test_report_outside_diagnostics_is_rejected(tmp_path):
    outside = tmp_path / "report.json"
    outside.write_text('{"private": true}', encoding="utf-8")
    record = make_record(error=f"Erreur\nRapport : {outside}")

    assert diagnostic_path(tmp_path, record) is None
    assert '"private": true' not in format_error_record(record, tmp_path)


def test_missing_report_does_not_hide_original_error(tmp_path):
    record = make_record(
        error=f"HTTP 404\nRapport : {tmp_path}/diagnostics/missing/report.json"
    )

    assert "HTTP 404" in format_error_record(record, tmp_path)


def test_blocked_record_explains_absence_of_http_report(tmp_path):
    record = make_record(
        status="blocked",
        error="robots.txt interdit cette URL",
    )

    text = format_error_record(record, tmp_path)
    assert "aucune navigation" in text
