"""Client for painter_plugin/painter_bridge.py.

macOS and Linux use a private Unix socket. Windows has no AF_UNIX in Python, so
there the bridge listens on 127.0.0.1 and publishes its port and a random token
in a file only this user can read.
"""

from __future__ import annotations

from dataclasses import dataclass
import json
import os
import socket
import sys
from typing import Any, Literal


Kind = Literal["python", "session", "eval", "js"]

CHUNK_BYTES = 1024 * 1024
DEFAULT_SOCKET = "~/.painter_bridge.sock"
DEFAULT_TRANSPORT = "tcp" if sys.platform == "win32" else "unix"


def default_bridge_file() -> str:
    """Where the TCP bridge publishes its port and token. Keep in step with painter_bridge.py."""
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or os.path.expanduser(r"~\AppData\Local")
        return os.path.join(base, "substance-painter-mcp", "bridge.json")
    return os.path.expanduser("~/.painter_bridge.json")


class PainterRemoteError(RuntimeError):
    """Base error raised by the Painter remote client."""


class PainterConnectionError(PainterRemoteError):
    """The bridge is not listening, so nothing ran."""


class PainterTimeoutError(PainterRemoteError):
    """Painter took too long to reply. The request may still finish there."""


class PainterScriptError(PainterRemoteError):
    """Painter rejected or failed to execute a script."""


@dataclass(frozen=True, slots=True)
class PainterRemoteConfig:
    socket_path: str = DEFAULT_SOCKET
    timeout_seconds: float = 30.0
    transport: Literal["unix", "tcp"] = DEFAULT_TRANSPORT
    bridge_file: str | None = None

    def __post_init__(self) -> None:
        if self.transport not in ("unix", "tcp"):
            raise ValueError("SP_MCP_TRANSPORT must be unix or tcp")

    @classmethod
    def from_env(cls) -> "PainterRemoteConfig":
        return cls(
            socket_path=os.getenv("SP_MCP_SOCKET", DEFAULT_SOCKET),
            timeout_seconds=float(os.getenv("SP_MCP_TIMEOUT", "30")),
            transport=os.getenv("SP_MCP_TRANSPORT") or DEFAULT_TRANSPORT,
            bridge_file=os.getenv("SP_MCP_BRIDGE_FILE") or None,
        )

    @property
    def endpoint(self) -> str:
        """Human-readable description of where the bridge is expected."""
        if self.transport == "tcp":
            return f"tcp via {self.bridge_file or default_bridge_file()}"
        return self.socket_path


class PainterRemote:
    """Small, typed client for the Painter bridge.

    Requests are never retried: a reply that didn't arrive doesn't mean the
    edit didn't happen, and repeating it could apply it twice.
    """

    def __init__(self, config: PainterRemoteConfig | None = None):
        self.config = config or PainterRemoteConfig.from_env()

    def check_connection(self) -> str:
        """Return the Painter application version or raise a useful error."""
        return str(self.execute_js("alg.version.painter"))

    def execute_python(self, code: str) -> Any:
        """Evaluate one Python expression in Painter and return its value."""
        return self._send({"kind": "eval", "code": code})["result"]

    def execute_js(self, code: str) -> Any:
        result = self._send({"kind": "js", "code": code})["result"]
        if isinstance(result, str):
            try:
                return json.loads(result)
            except json.JSONDecodeError:
                pass
        return result

    def execute_python_json(
        self,
        code: str,
        params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Run statements in an isolated namespace and return a JSON envelope.

        ``code`` may read the JSON-compatible ``params`` mapping and assign its
        return value to ``result``. Values travel as JSON instead of being
        interpolated into Python source, preventing quoting/code-injection bugs.
        """
        reply = self._send({"kind": "python", "code": code, "params": params or {}})
        return {"success": True, "data": reply["result"]}

    def execute_session(self, code: str) -> dict[str, Any]:
        """Run statements in the namespace kept between calls; capture prints too."""
        reply = self._send({"kind": "session", "code": code})
        return {"result": reply["result"], "output": reply["output"]}

    def _read_bridge_file(self) -> tuple[str, int, str]:
        path = os.path.expanduser(self.config.bridge_file or default_bridge_file())
        try:
            with open(path, encoding="utf-8") as handle:
                info = json.load(handle)
            return str(info.get("host", "127.0.0.1")), int(info["port"]), str(info["token"])
        except FileNotFoundError as exc:
            raise PainterConnectionError(
                f"Painter's bridge hasn't started: {path} doesn't exist. Open Substance "
                "Painter with painter_bridge.py installed in its python/startup folder."
            ) from exc
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise PainterConnectionError(f"Can't read Painter's bridge file {path} ({exc})") from exc

    def _connect(self) -> tuple[socket.socket, str, str | None]:
        """Open a connection to the bridge; return it, where it went, and the token."""
        if self.config.transport == "tcp":
            host, port, token = self._read_bridge_file()
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            target = f"{host}:{port}"
            address: Any = (host, port)
        else:
            sock = socket.socket(socket.AF_UNIX)
            target = os.path.expanduser(self.config.socket_path)
            token, address = None, target
        try:
            sock.settimeout(self.config.timeout_seconds)
            sock.connect(address)
        except BaseException:
            sock.close()
            raise
        return sock, target, token

    @staticmethod
    def _unreachable(path: str, exc: OSError) -> PainterConnectionError:
        return PainterConnectionError(
            f"Cannot reach Painter's bridge at {path} ({exc}). Open Substance Painter "
            "with painter_bridge.py linked into its python/startup folder."
        )

    def _send(self, request: dict[str, Any]) -> dict[str, Any]:
        path = self.config.endpoint
        chunks = []
        try:
            sock, path, token = self._connect()
        except OSError as exc:
            # Nothing was sent, so this is never "Painter may still finish". A
            # connect can time out rather than be refused: on Windows, a port
            # nobody listens on (a stale bridge file) is retried for ~2s first.
            raise self._unreachable(path, exc) from exc
        try:
            if token is not None:
                request = {**request, "token": token}
            payload = json.dumps(request, ensure_ascii=False).encode("utf-8") + b"\n"
            with sock:
                sock.sendall(payload)
                while not chunks or not chunks[-1].endswith(b"\n"):
                    chunk = sock.recv(CHUNK_BYTES)
                    if not chunk:
                        raise PainterConnectionError(
                            "Painter closed the bridge connection before replying. "
                            "Check whether it crashed or quit."
                        )
                    chunks.append(chunk)
        except TimeoutError as exc:
            raise PainterTimeoutError(
                f"Painter did not reply within {self.config.timeout_seconds:g}s. It may "
                "still finish this request; check its state before repeating anything."
            ) from exc
        except OSError as exc:
            raise self._unreachable(path, exc) from exc

        reply = json.loads(b"".join(chunks))
        if not reply["ok"]:
            message = f"{reply['error_type']}: {reply['error']}\n{reply['traceback']}"
            raise PainterScriptError(message.strip())
        return reply
