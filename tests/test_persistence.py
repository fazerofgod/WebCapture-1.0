"""Persistance : migrations, verrou, réinjection, phase, checkpoints."""

import json
import os
import tempfile
from pathlib import Path

import crawl_state
from crawl_state import Config, RunStore, read_manifest, resume_phase

URL = "https://example.test/"


def _write(directory, data):
    (directory / "manifest.json").write_text(
        json.dumps(data), encoding="utf-8"
    )


def _v1(**extra):
    data = {
        "schema": 1,
        "config": {"url": URL, "max_pages": 2, "device": "desktop",
                   "viewport_width": None, "viewport_height": None},
        "scheduled": [URL], "pending": [], "pages": [], "active": None,
    }
    data.update(extra)
    return data


def test_v1_without_optional_fields_is_readable(tmp_path):
    _write(tmp_path, _v1())
    raw = (tmp_path / "manifest.json").read_bytes()
    data = read_manifest(tmp_path)
    assert data["edges"] == [] and data["attempts"] == []
    # SCHEMA_VERSION = 2 : un manifeste v1 est migré, donc sauvegardé.
    assert data["schema"] == 2
    assert [p.name for p in tmp_path.glob("*.bak")] == ["manifest.v1.bak"]
    assert (tmp_path / "manifest.v1.bak").read_bytes() == raw


def test_future_version_refused_without_write(tmp_path):
    _write(tmp_path, _v1(schema=99))
    before = (tmp_path / "manifest.json").read_bytes()
    try:
        read_manifest(tmp_path)
    except ValueError as exc:
        assert "plus récente" in str(exc)
    else:
        raise AssertionError("version future acceptée")
    assert read_manifest(tmp_path, read_only=True)["schema"] == 99
    assert (tmp_path / "manifest.json").read_bytes() == before
    assert not list(tmp_path.glob("*.bak"))


def test_migration_creates_backup_once(tmp_path):
    original = crawl_state.SCHEMA_VERSION, dict(crawl_state.MIGRATIONS)
    try:
        crawl_state.SCHEMA_VERSION = 2
        crawl_state.MIGRATIONS[1] = lambda d: {**d, "extra": 1}
        _write(tmp_path, _v1())
        raw = (tmp_path / "manifest.json").read_bytes()
        data = read_manifest(tmp_path)
        assert data["schema"] == 2 and data["extra"] == 1
        backup = tmp_path / "manifest.v1.bak"
        assert backup.read_bytes() == raw
        backup.write_text("sentinelle", encoding="utf-8")
        read_manifest(tmp_path)
        assert backup.read_text(encoding="utf-8") == "sentinelle"
    finally:
        crawl_state.SCHEMA_VERSION = original[0]
        crawl_state.MIGRATIONS.clear()
        crawl_state.MIGRATIONS.update(original[1])


def test_invalid_workflow_rejected(tmp_path):
    _write(tmp_path, _v1(workflow={"phase": 3}))
    try:
        read_manifest(tmp_path)
    except ValueError:
        return
    raise AssertionError("workflow invalide accepté")


def test_stale_lock_replaced_and_live_lock_refused(tmp_path):
    config = Config(URL, output_dir=tmp_path)
    (tmp_path / ".crawl.lock").write_text("2147483646", encoding="utf-8")
    with RunStore(config) as store:
        assert store.lock.read_text(encoding="utf-8") == str(os.getpid())
    assert not (tmp_path / ".crawl.lock").exists()

    (tmp_path / ".crawl.lock").write_text(str(os.getpid()), encoding="utf-8")
    try:
        RunStore(config).__enter__()
    except RuntimeError as exc:
        assert "verrouillée" in str(exc)
    else:
        raise AssertionError("verrou vivant remplacé")
    assert (tmp_path / ".crawl.lock").read_text() == str(os.getpid())

    (tmp_path / ".crawl.lock").write_text("abc", encoding="utf-8")
    try:
        RunStore(config).__enter__()
    except RuntimeError:
        pass
    else:
        raise AssertionError("verrou illisible remplacé")


def _resume_data(max_pages):
    edges = [{"source": URL, "target": f"{URL}p{i}"} for i in range(1, 6)]
    edges.append({"source": URL, "target": f"{URL}p1"})  # doublon
    edges.append({"source": URL, "target": "https://other.test/x"})
    edges.append({"source": URL, "target": f"{URL}file.pdf"})
    return _v1(
        config={"url": URL, "max_pages": max_pages, "device": "desktop",
                "viewport_width": None, "viewport_height": None},
        scheduled=[URL, f"{URL}p1"],
        pending=[{"url": f"{URL}p1", "depth": 1, "parent": URL}],
        pages=[{"url": URL, "title": "Accueil", "depth": 0,
                "status": "success"}],
        edges=edges,
    )


def test_max_pages_extension_requeues_without_duplicates(tmp_path):
    _write(tmp_path, _resume_data(2))
    config = Config(URL, max_pages=4, output_dir=tmp_path, resume=True)
    with RunStore(config) as store:
        urls = [node["url"] for node in store.data["pending"]]
        assert urls == [f"{URL}p1", f"{URL}p2", f"{URL}p3"]
        assert len(store.data["scheduled"]) == 4
        assert store.data["pending"][1]["depth"] == 1
        assert store.data["pending"][1]["parent"] == URL
    saved = json.loads((tmp_path / "manifest.json").read_text())
    assert len(saved["scheduled"]) == len(set(saved["scheduled"]))


def test_resume_phase_guard():
    assert resume_phase({"phase": "capture"}) == "captures"
    assert resume_phase({"phase": "captures"}) == "captures"
    assert resume_phase({"phase": "n'importe quoi"}) == "analysis"
    assert resume_phase({}) == "analysis"


def test_resume_with_capture_phase_keeps_pending_empty(tmp_path):
    data = _resume_data(2)
    data["pending"] = []
    data["edges"] = [{"source": URL, "target": f"{URL}p1"}]
    data["workflow"] = {"schema": 1, "phase": "capture", "approved": True,
                        "active_capture": None, "capture_done": 0,
                        "capture_total": 1}
    _write(tmp_path, data)
    config = Config(URL, max_pages=2, output_dir=tmp_path, resume=True)
    with RunStore(config) as store:
        assert store.data["pending"] == []
        assert resume_phase(store.data["workflow"]) == "captures"


def test_checkpoint_not_duplicated_when_manifest_unchanged(tmp_path):
    _write(tmp_path, _resume_data(2))
    config = Config(URL, max_pages=2, output_dir=tmp_path, resume=True)
    saves = tmp_path / "data" / "saves"
    store = RunStore(config)
    store.checkpoint_manifest()
    store.checkpoint_manifest()
    assert len(list(saves.glob("SAUVEGARDE_*"))) == 1
    _write(tmp_path, _v1())
    store.checkpoint_manifest()
    assert len(list(saves.glob("SAUVEGARDE_*"))) == 2


if __name__ == "__main__":
    import inspect
    for name, function in list(globals().items()):
        if name.startswith("test_") and callable(function):
            if inspect.signature(function).parameters:
                with tempfile.TemporaryDirectory() as folder:
                    function(Path(folder))
            else:
                function()
            print("ok", name)
