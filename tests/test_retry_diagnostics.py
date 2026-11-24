"""Tests des diagnostics cumulés et des nouvelles tentatives."""

import json

from crawl_assets import PageRecord
from crawl_diagnostics import (
    diagnostic_path, format_cumulative, matches_record,
)
from crawl_state import Config, RunStore


def test_filter_combines_errors_and_blocked():
    assert matches_record(
        {"status": "error", "error": "404"},
        "404", "Erreurs + bloquées",
    )
    assert matches_record(
        {"status": "blocked"}, "", "Erreurs + bloquées"
    )
    assert not matches_record(
        {"status": "success"}, "", "Erreurs + bloquées"
    )


def test_cumulative_contains_all_selected_records():
    records = [
        {"url": "https://example.com/a", "status": "error", "error": "404"},
        {
            "url": "https://example.com/b",
            "status": "blocked",
            "error": "robots.txt interdit",
        },
    ]
    text = format_cumulative(records)
    assert "2 entrée(s)" in text
    assert "https://example.com/a" in text
    assert "https://example.com/b" in text


def test_diagnostic_cannot_escape_directory(tmp_path):
    outside = tmp_path / "report.json"
    outside.write_text("{}", encoding="utf-8")
    record = {"error": f"Rapport : {outside}"}
    assert diagnostic_path(tmp_path, record) is None


def test_retry_replaces_result_and_preserves_previous_attempt(tmp_path):
    url = "https://example.com/"
    with RunStore(Config(url, output_dir=tmp_path)) as store:
        store.begin()
        old = PageRecord(
            url, "Erreur", 0, requested_url=url,
            status="error", error="HTTP 503",
        )
        store.complete(old, [])
        selected = store.queue_retry([url])
        assert selected == {url}
        assert len(store.records) == 1

        store.begin()
        new = PageRecord(url, "Accueil", 0, requested_url=url)
        store.complete(new, [])

        assert len(store.records) == 1
        assert store.records[0].status == "success"
        assert len(store.data["attempts"]) == 1
        assert store.data["attempts"][0]["record"]["error"] == "HTTP 503"


def test_retry_does_not_queue_successful_page(tmp_path):
    url = "https://example.com/"
    with RunStore(Config(url, output_dir=tmp_path)) as store:
        store.begin()
        store.complete(
            PageRecord(url, "Accueil", 0, requested_url=url), []
        )
        assert store.queue_retry([url]) == set()
        assert store.data["pending"] == []
