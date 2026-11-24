"""Aucune valeur sensible (fictive ici) ne doit atteindre une sortie."""

import json
from dataclasses import replace
from pathlib import Path

from crawl_assets import PageRecord, write_gallery
from crawl_diagnostics import format_error_record, redact_text, sanitize_data
from crawl_state import Config, RunStore
from figma_bundle import create_figma_bundle

FAKE = "sessionid=FAKE_VALUE_123"
FAKE_VALUE = "FAKE_VALUE_123"
ERROR = (
    "Route.fetch failed\n"
    f"  - cookie: {FAKE}\n"
    "  - authorization: Bearer FAKE_VALUE_123\n"
    "URL https://example.com/a?token=FAKE_VALUE_123&x=1\n"
    f"{{'Set-Cookie': '{FAKE}'}}"
)


def test_query_and_quoted_header_patterns():
    for name in ("sig", "signature", "session", "sid", "key", "auth", "code",
                 "passwd", "secret", "apikey", "refresh_token"):
        result = redact_text(f"https://e.com/p?a=1&{name}={FAKE_VALUE}&b=2")
        assert FAKE_VALUE not in result, name
        assert "a=1" in result and "b=2" in result
    assert FAKE_VALUE not in redact_text(f"{{'Cookie': '{FAKE}'}}")
    assert FAKE_VALUE not in redact_text(f'{{"cookie": "{FAKE}"}}')
    assert FAKE_VALUE not in json.dumps(
        sanitize_data({"Proxy-Authorization": FAKE_VALUE})
    )


def test_crawl_data_urls_untouched_by_store(tmp_path):
    url = "https://example.com/a?token=FAKE_VALUE_123"
    with RunStore(Config("https://example.com/", output_dir=tmp_path)) as s:
        s.put_record(PageRecord(url, "T", 0, error=ERROR, status="error"))
        s.save()
        assert s.data["pages"][0]["url"] == url
    text = (tmp_path / "manifest.json").read_text(encoding="utf-8")
    assert FAKE_VALUE in text  # l'URL de crawl reste intacte
    assert json.loads(text)["pages"][0]["error"].count(FAKE_VALUE) == 0


def test_manifest_attempts_gallery_figma(tmp_path):
    base = "https://example.com/"
    with RunStore(Config(base, output_dir=tmp_path)) as store:
        store.data["pages"].append(
            PageRecord(base, "Home", 0, error=ERROR, status="error").__dict__
        )
        store.data["attempts"].append({
            "archived_at": "x",
            "record": PageRecord(base, "Old", 0, error=ERROR).__dict__,
        })
        store.save()
        store.put_record(PageRecord(base, "Home", 0, error=ERROR + "!",
                                    status="error"))
        store.save()
        records = store.records

    manifest = (tmp_path / "manifest.json").read_text(encoding="utf-8")
    assert FAKE_VALUE not in manifest

    write_gallery(tmp_path, records)
    for name in ("architecture.json", "gallery.html", "architecture.svg"):
        assert FAKE_VALUE not in (tmp_path / name).read_text(encoding="utf-8")

    records[0] = replace(
        records[0], title=f"Titre https://example.com/?api_key={FAKE_VALUE}"
    )
    bundle = create_figma_bundle(tmp_path, records)
    assert FAKE_VALUE not in bundle.read_text(encoding="utf-8")


def test_old_report_displayed_masked_but_not_rewritten(tmp_path):
    folder = tmp_path / "diagnostics" / "run1"
    folder.mkdir(parents=True)
    report = folder / "report.json"
    original = json.dumps({
        "message": f"cookie: {FAKE}",
        "traceback": f"  - authorization: Bearer {FAKE_VALUE}\n",
        "headers": {"Cookie": FAKE},
    })
    report.write_text(original, encoding="utf-8")
    record = {"url": "https://example.com/", "status": "error",
              "error": f"Rapport : {report}", "title": "t", "depth": 0}

    shown = format_error_record(record, tmp_path)

    assert FAKE_VALUE not in shown
    assert report.read_text(encoding="utf-8") == original
