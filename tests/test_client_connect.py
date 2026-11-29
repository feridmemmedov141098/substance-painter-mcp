"""Connect failures, on every platform: nothing was sent, so they are never timeouts."""

import json
import socket

import pytest

from substance_painter_mcp.client import (
    PainterConnectionError,
    PainterRemote,
    PainterRemoteConfig,
)


def connect_times_out(self, address):
    raise TimeoutError("timed out")


@pytest.fixture
def no_connect(monkeypatch):
    monkeypatch.setattr(socket.socket, "connect", connect_times_out)


def test_tcp_connect_timeout_is_a_connection_error(tmp_path, no_connect):
    # Windows retries a port nobody listens on for ~2s, so a short timeout runs out
    # while connecting to a stale bridge file's port instead of being refused.
    bridge_file = tmp_path / "bridge.json"
    bridge_file.write_text(json.dumps({"host": "127.0.0.1", "port": 9, "token": "t"}))
    remote = PainterRemote(PainterRemoteConfig(timeout_seconds=0.5, transport="tcp", bridge_file=str(bridge_file)))
    with pytest.raises(PainterConnectionError, match="Open Substance Painter"):
        remote.check_connection()


@pytest.mark.skipif(not hasattr(socket, "AF_UNIX"), reason="needs AF_UNIX")
def test_unix_connect_timeout_is_a_connection_error(tmp_path, no_connect):
    remote = PainterRemote(PainterRemoteConfig(str(tmp_path / "bridge.sock"), 0.5, transport="unix"))
    with pytest.raises(PainterConnectionError, match="Open Substance Painter"):
        remote.check_connection()
