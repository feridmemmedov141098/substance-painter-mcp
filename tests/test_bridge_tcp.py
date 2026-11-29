"""End-to-end tests of the TCP transport used on Windows.

These run the real painter_plugin/painter_bridge.py on a real Qt TCP server, with
substance_painter stubbed, and talk to it through the real client.
"""

import importlib.util
import json
import socket
import sys
import threading
import types
from pathlib import Path

import pytest

QtCore = pytest.importorskip("PySide6.QtCore")
pytest.importorskip("PySide6.QtNetwork")

from substance_painter_mcp.client import (  # noqa: E402
    PainterConnectionError,
    PainterRemote,
    PainterRemoteConfig,
    PainterScriptError,
)

BRIDGE_SOURCE = Path(__file__).resolve().parents[1] / "painter_plugin" / "painter_bridge.py"


@pytest.fixture(scope="module")
def app():
    return QtCore.QCoreApplication.instance() or QtCore.QCoreApplication([])


@pytest.fixture
def painter_stubs(monkeypatch):
    package = types.ModuleType("substance_painter")
    js = types.ModuleType("substance_painter.js")
    js.evaluate = lambda code: json.dumps({"js": code})
    logging = types.ModuleType("substance_painter.logging")
    logging.messages = []
    logging.info = lambda message: logging.messages.append(("info", message))
    logging.error = lambda message: logging.messages.append(("error", message))
    package.js, package.logging = js, logging
    for name, module in {
        "substance_painter": package,
        "substance_painter.js": js,
        "substance_painter.logging": logging,
    }.items():
        monkeypatch.setitem(sys.modules, name, module)
    return logging


@pytest.fixture
def bridge(app, painter_stubs, monkeypatch, tmp_path):
    bridge_file = tmp_path / "AppData" / "substance-painter-mcp" / "bridge.json"
    monkeypatch.setenv("SP_MCP_TRANSPORT", "tcp")
    monkeypatch.setenv("SP_MCP_BRIDGE_FILE", str(bridge_file))
    monkeypatch.delenv("SP_MCP_PORT", raising=False)
    spec = importlib.util.spec_from_file_location("painter_bridge_under_test", BRIDGE_SOURCE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.start_plugin()
    assert module.server is not None, painter_stubs.messages
    module.test_bridge_file = bridge_file
    yield module
    module.close_plugin()


def run_with_qt(app, work):
    """Run blocking client work in a thread while Qt's event loop serves the bridge."""
    outcome = {}

    def target():
        try:
            outcome["value"] = work()
        except BaseException as exc:  # re-raised on the test thread
            outcome["error"] = exc

    thread = threading.Thread(target=target, daemon=True)
    thread.start()
    while thread.is_alive():
        app.processEvents(QtCore.QEventLoop.ProcessEventsFlag.AllEvents, 20)
        thread.join(0.001)
    if "error" in outcome:
        raise outcome["error"]
    return outcome.get("value")


def remote_for(bridge_file, timeout=5.0):
    return PainterRemote(
        PainterRemoteConfig(timeout_seconds=timeout, transport="tcp", bridge_file=str(bridge_file))
    )


def test_bridge_publishes_loopback_port_and_token(bridge):
    info = json.loads(bridge.test_bridge_file.read_text())
    assert info["transport"] == "tcp"
    assert info["host"] == "127.0.0.1"
    assert info["port"] == bridge.server.serverPort() > 0
    assert len(info["token"]) == 64
    assert bridge.server.serverAddress().toString() == "127.0.0.1"


def test_round_trip_python_eval_session_and_js(app, bridge):
    remote = remote_for(bridge.test_bridge_file)
    assert run_with_qt(
        app, lambda: remote.execute_python_json("result = params['x'] * 2", {"x": 21})
    ) == {"success": True, "data": 42}
    assert run_with_qt(app, lambda: remote.execute_python("6 * 7")) == 42
    run_with_qt(app, lambda: remote.execute_session("counter = 5"))
    assert run_with_qt(app, lambda: remote.execute_session("print('hi'); result = counter + 1")) == {
        "result": 6,
        "output": "hi\n",
    }
    assert run_with_qt(app, lambda: remote.execute_js("alg.version.painter")) == {
        "js": "alg.version.painter"
    }


def test_large_reply_survives_chunking(app, bridge):
    remote = remote_for(bridge.test_bridge_file)
    data = run_with_qt(app, lambda: remote.execute_python_json("result = 'x' * 3_000_000"))
    assert len(data["data"]) == 3_000_000


def test_script_errors_come_back_as_script_errors(app, bridge):
    remote = remote_for(bridge.test_bridge_file)
    with pytest.raises(PainterScriptError, match="ZeroDivisionError"):
        run_with_qt(app, lambda: remote.execute_python("1 / 0"))


def test_wrong_token_is_refused_and_nothing_runs(app, bridge, tmp_path):
    forged = tmp_path / "forged.json"
    info = json.loads(bridge.test_bridge_file.read_text())
    forged.write_text(json.dumps({**info, "token": "0" * 64}))
    with pytest.raises(PainterScriptError, match="PermissionError"):
        run_with_qt(app, lambda: remote_for(forged).execute_session("ran = True"))
    assert "ran" not in bridge.session


def test_request_without_token_is_refused(app, bridge):
    port = json.loads(bridge.test_bridge_file.read_text())["port"]

    def send_raw():
        with socket.create_connection(("127.0.0.1", port), timeout=5) as sock:
            sock.sendall(json.dumps({"kind": "session", "code": "ran = True"}).encode() + b"\n")
            return json.loads(sock.makefile("rb").readline())

    reply = run_with_qt(app, send_raw)
    assert reply["ok"] is False and reply["error_type"] == "PermissionError"
    assert "ran" not in bridge.session


def test_http_request_from_a_browser_is_not_executed(app, bridge):
    port = json.loads(bridge.test_bridge_file.read_text())["port"]

    def send_http():
        with socket.create_connection(("127.0.0.1", port), timeout=5) as sock:
            sock.sendall(b"POST / HTTP/1.1\r\nHost: localhost\r\nContent-Length: 0\r\n\r\n")
            return sock.makefile("rb").readline()

    reply = json.loads(run_with_qt(app, send_http))
    assert reply["ok"] is False


def test_close_removes_only_its_own_bridge_file(app, bridge):
    bridge.close_plugin()
    assert not bridge.test_bridge_file.exists()


def test_close_keeps_a_newer_painters_bridge_file(app, bridge):
    newer = {"transport": "tcp", "host": "127.0.0.1", "port": 1, "token": "new"}
    bridge.test_bridge_file.write_text(json.dumps(newer))
    bridge.close_plugin()
    assert json.loads(bridge.test_bridge_file.read_text()) == newer


def test_missing_bridge_file_is_a_connection_error(tmp_path):
    with pytest.raises(PainterConnectionError, match="hasn't started"):
        remote_for(tmp_path / "nope.json", 0.2).check_connection()


def test_stale_bridge_file_is_a_connection_error(tmp_path):
    with socket.socket() as probe:  # find a port nothing listens on
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    stale = tmp_path / "bridge.json"
    stale.write_text(json.dumps({"host": "127.0.0.1", "port": port, "token": "t"}))
    with pytest.raises(PainterConnectionError, match="Open Substance Painter"):
        remote_for(stale, 0.5).check_connection()


def test_tcp_config_from_env(monkeypatch):
    monkeypatch.setenv("SP_MCP_TRANSPORT", "tcp")
    monkeypatch.setenv("SP_MCP_BRIDGE_FILE", "C:/x/bridge.json")
    config = PainterRemoteConfig.from_env()
    assert (config.transport, config.bridge_file) == ("tcp", "C:/x/bridge.json")
    assert config.endpoint == "tcp via C:/x/bridge.json"


def test_unknown_transport_is_rejected(monkeypatch):
    monkeypatch.setenv("SP_MCP_TRANSPORT", "pipe")
    with pytest.raises(ValueError, match="unix or tcp"):
        PainterRemoteConfig.from_env()
