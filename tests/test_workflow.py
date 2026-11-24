"""Tests des préférences et de la séparation analyse/capture."""

import asyncio
import threading

from crawl_assets import PageRecord
from crawl_state import Config, RunStore
from crawl_workflow import (
    AnalysisCrawler,
    capture_candidates,
    request_capture_approval,
)
from ui_preferences import (
    load_output_directory,
    save_output_directory,
)


def test_output_preference_roundtrip(tmp_path):
    preference = tmp_path / "preferences.json"
    output = tmp_path / "my_results"

    save_output_directory(str(output), preference)

    assert load_output_directory(preference) == str(output.resolve())


def test_invalid_preference_is_not_deleted(tmp_path):
    preference = tmp_path / "preferences.json"
    preference.write_text("{invalid", encoding="utf-8")

    result = load_output_directory(preference)

    assert result
    assert preference.read_text(encoding="utf-8") == "{invalid"


def test_analysis_does_not_call_page_screenshot():
    analyzer = object.__new__(AnalysisCrawler)

    class ForbiddenPage:
        async def screenshot(self, **kwargs):
            raise AssertionError("Aucune capture finale pendant l'analyse")

    result = asyncio.run(analyzer.capture(
        ForbiddenPage(),
        "https://example.com/",
        "Accueil",
        0,
    ))

    assert result == (None, None, 0, 0)


def test_capture_candidates_only_select_accessible_missing_images(tmp_path):
    url = "https://example.com/"
    config = Config(url, output_dir=tmp_path)

    with RunStore(config) as store:
        store.data["pages"] = [
            {
                **PageRecord(
                    url, "Accueil", 0
                ).__dict__,
            },
            {
                **PageRecord(
                    url + "done", "Capturée", 1,
                    screenshot="screenshots/done.png",
                ).__dict__,
            },
            {
                **PageRecord(
                    url + "error", "Erreur", 1, status="error"
                ).__dict__,
            },
            {
                **PageRecord(
                    url + "blocked", "Interdite", 1, status="blocked"
                ).__dict__,
            },
        ]

        assert capture_candidates(store) == [0]


def test_approval_can_be_granted_from_ui_event():
    stop = threading.Event()

    def emit(event):
        assert event["kind"] == "analysis_ready"
        event["decision"]["approved"] = True
        event["decision"]["event"].set()

    approved = asyncio.run(request_capture_approval(
        {"captures": 2}, emit, stop
    ))

    assert approved


def test_stop_during_approval_does_not_start_captures():
    stop = threading.Event()
    stop.set()

    approved = asyncio.run(request_capture_approval(
        {"captures": 2},
        lambda event: None,
        stop,
    ))

    assert not approved
