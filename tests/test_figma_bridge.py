"""Pont local Figma : sécurité, ports, arrêt automatique, auto-import.

Limite honnête : l'auto-import est simulé (ui.html exécuté dans un vm Node
avec un faux DOM et le faux objet `figma`) ; rien n'est testé dans Figma réel.
"""

import http.client
import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

import figma_bridge  # noqa: E402
from figma_bridge import BRIDGE_PORTS, BridgeUnavailable, FigmaBridge  # noqa: E402
from figma_bundle import create_figma_bundle  # noqa: E402
from test_figma_chain import HARNESS, NODE, PLUGIN, Patch, make_run  # noqa: E402

UI = ROOT / "figma_plugin" / "ui.html"


def build(tmp_path, count=5, details=False):
    records = make_run(tmp_path, count, size=(400, 700), noise=details)
    if details:
        with Patch(MAX_LOT_BYTES=500 * 1024, TILE_SIZE=200):
            return create_figma_bundle(tmp_path, records, include_details=True)
    return create_figma_bundle(tmp_path, records)


def get(bridge, path, method="GET", host=None, origin=None):
    conn = http.client.HTTPConnection("127.0.0.1", bridge.port, timeout=10)
    headers = {"Host": host or f"localhost:{bridge.port}"}
    if origin is not None:
        headers["Origin"] = origin
    conn.request(method, path, headers=headers)
    response = conn.getresponse()
    body = response.read()
    result = (response.status, dict(response.getheaders()), body)
    conn.close()
    return result


def occupy(port):
    sock = socket.socket()
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("127.0.0.1", port))
    sock.listen(1)
    return sock


def wait_for(predicate, seconds=5.0):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if predicate():
            return True
        time.sleep(0.05)
    return predicate()


def test_start_stop_idempotent(tmp_path):
    bridge = FigmaBridge(build(tmp_path)).start()
    try:
        assert bridge.port in BRIDGE_PORTS
        assert bridge.url == f"http://localhost:{bridge.port}"
        assert bridge.status()["active"] is True
        assert get(bridge, "/session")[0] == 200
    finally:
        bridge.stop()
        bridge.stop()
    status = bridge.status()
    assert status["active"] is False and status["port"] is None
    assert status["url"] is None and status["remaining_s"] == 0


def test_busy_port_falls_back_to_next(tmp_path):
    held = occupy(BRIDGE_PORTS[0])
    try:
        bridge = FigmaBridge(build(tmp_path)).start()
        try:
            assert bridge.port == BRIDGE_PORTS[1]
        finally:
            bridge.stop()
    finally:
        held.close()


def test_all_ports_busy_raises(tmp_path):
    held = [occupy(port) for port in BRIDGE_PORTS]
    try:
        try:
            FigmaBridge(build(tmp_path)).start()
        except BridgeUnavailable:
            pass
        else:
            raise AssertionError("BridgeUnavailable attendu")
    finally:
        for sock in held:
            sock.close()
    assert issubclass(BridgeUnavailable, RuntimeError)


def test_session_and_files(tmp_path):
    path = build(tmp_path, details=True)
    assert path.lots
    bridge = FigmaBridge(path, path.lots).start()
    try:
        status, headers, body = get(bridge, "/session")
        session = json.loads(body)
        assert status == 200
        assert session["schema"] == 1
        assert session["pages"] == 5 and session["site"] == "example.com"
        names = [f["name"] for f in session["files"]]
        assert names[0] == "bundle.json" and len(names) == 1 + len(path.lots)
        assert all(f["bytes"] > 0 for f in session["files"])
        assert 0 < session["expires_in"] <= 300
        for entry in session["files"]:
            code, _, content = get(bridge, f"/files/{entry['name']}")
            assert code == 200 and len(content) == entry["bytes"]
            assert json.loads(content)["schema"] == 1
        st = bridge.status()
        assert st["served"] == st["total"] == len(names) and st["finished"]
    finally:
        bridge.stop()


def test_whitelist_and_traversal(tmp_path):
    path = build(tmp_path)
    (path.parent / "secret.json").write_text("{}", encoding="utf-8")
    bridge = FigmaBridge(path).start()
    try:
        for target in (
            "/files/secret.json",
            "/files/export_manifest.json",
            "/files/details_001.json",
            "/files/../manifest.json",
            "/files/%2e%2e/manifest.json",
            "/files/..%2fmanifest.json",
            "/files/%2e%2e%2f%2e%2e%2fmanifest.json",
            "/files/",
            "/files",
            "/",
            "/etc/passwd",
        ):
            assert get(bridge, target)[0] == 404, target
        assert get(bridge, "/files/bundle.json")[0] == 200
    finally:
        bridge.stop()


def test_methods(tmp_path):
    bridge = FigmaBridge(build(tmp_path)).start()
    try:
        for method in ("POST", "PUT", "DELETE", "PATCH"):
            assert get(bridge, "/session", method=method)[0] == 405, method
        status, headers, _ = get(bridge, "/session", method="OPTIONS")
        assert status == 204 and "GET" in headers["Access-Control-Allow-Methods"]
    finally:
        bridge.stop()


def test_host_check_blocks_rebinding(tmp_path):
    bridge = FigmaBridge(build(tmp_path)).start()
    try:
        assert get(bridge, "/session", host="evil.example")[0] == 403
        assert get(bridge, "/session", host=f"evil.example:{bridge.port}")[0] == 403
        assert get(bridge, "/session", host="localhost:1")[0] == 403
        assert get(bridge, "/session", host=f"127.0.0.1:{bridge.port}")[0] == 200
        assert get(bridge, "/session", host=f"[::1]:{bridge.port}")[0] == 200
    finally:
        bridge.stop()


def test_origin_rules_and_cors(tmp_path):
    bridge = FigmaBridge(build(tmp_path)).start()
    try:
        assert get(bridge, "/session", origin="https://evil.example")[0] == 403
        assert get(bridge, "/session", origin="http://localhost:3000")[0] == 403
        status, headers, _ = get(bridge, "/session", origin="null")
        assert status == 200 and headers["Access-Control-Allow-Origin"] == "null"
        assert "Access-Control-Allow-Credentials" not in headers
        for origin in ("https://www.figma.com", "https://figma.com"):
            status, headers, _ = get(bridge, "/session", origin=origin)
            assert status == 200
            assert headers["Access-Control-Allow-Origin"] == origin
        status, headers, _ = get(bridge, "/session")  # Origin absent
        assert status == 200
        assert get(bridge, "/session", method="OPTIONS",
                   origin="https://evil.example")[0] == 403
    finally:
        bridge.stop()


def test_auto_stop_after_all_served(tmp_path):
    old = figma_bridge.GRACE_AFTER_SERVED_S
    figma_bridge.GRACE_AFTER_SERVED_S = 0.3
    bridge = FigmaBridge(build(tmp_path), timeout=60).start()
    try:
        st = bridge.status()
        assert st["total"] == 1 and st["served"] == 0 and not st["finished"]
        assert get(bridge, "/files/bundle.json")[0] == 200
        # Le serveur comptabilise le fichier juste après l'envoi du dernier
        # octet : le client peut avoir fini de lire avant. On attend l'état.
        assert wait_for(lambda: bridge.status()["finished"], 2)
        assert wait_for(lambda: not bridge.status()["active"], 5)
        assert bridge.status()["error"] is None
    finally:
        figma_bridge.GRACE_AFTER_SERVED_S = old
        bridge.stop()


def test_stops_at_timeout(tmp_path):
    bridge = FigmaBridge(build(tmp_path), timeout=0.4).start()
    try:
        assert bridge.status()["active"] is True
        assert wait_for(lambda: not bridge.status()["active"], 5)
        st = bridge.status()
        assert st["error"] and st["finished"] is False and st["served"] == 0
        # Port libéré : un nouveau pont peut le reprendre.
        again = FigmaBridge(build(tmp_path)).start()
        again.stop()
    finally:
        bridge.stop()


def test_status_consistency(tmp_path):
    bridge = FigmaBridge(build(tmp_path), timeout=120).start()
    try:
        st = bridge.status()
        assert set(st) == {
            "active", "port", "url", "remaining_s", "served", "total",
            "finished", "error",
        }
        assert st["port"] == bridge.port and st["url"] == bridge.url
        assert 118 <= st["remaining_s"] <= 120
        assert st["total"] == 1 and st["error"] is None
    finally:
        bridge.stop()


def test_manifest_dev_domains():
    manifest = json.loads(
        (ROOT / "figma_plugin" / "manifest.json").read_text(encoding="utf-8"))
    net = manifest["networkAccess"]
    assert net["allowedDomains"] == ["none"]
    assert net["devAllowedDomains"] == [
        f"http://localhost:{port}" for port in BRIDGE_PORTS]
    assert len(net["reasoning"]) > 20


def test_ui_auto_import_through_real_bridge(tmp_path):
    path = build(tmp_path, details=True)
    bridge = FigmaBridge(path, path.lots, timeout=120).start()
    try:
        env = dict(os.environ, WC_UI_PATH=str(UI))
        completed = subprocess.run(
            [NODE, str(HARNESS), str(PLUGIN), str(path.export_dir), "bridge"],
            capture_output=True, text=True, timeout=300, env=env,
        )
    finally:
        bridge.stop()
    report = json.loads(completed.stdout)
    failures = [r for r in report["results"] if not r["ok"]]
    assert not failures, failures
    assert completed.returncode == 0, completed.stderr
    assert len(report["results"]) >= 15
