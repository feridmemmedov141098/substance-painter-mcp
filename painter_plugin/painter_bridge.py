"""Substance Painter startup module: runs requests from the MCP server.

Replaces Painter's --enable-remote-scripting HTTP endpoint. That endpoint runs
code for anything that reaches its loopback port; this bridge only accepts
requests that only this user can make:

- macOS and Linux: a Unix socket only this user can open.
- Windows: a TCP port on 127.0.0.1 that needs a random token. The port and
  token are written to a file in %LOCALAPPDATA%, which only this user can read,
  so a web page or another account can't send code.

Requests are handled in Qt slots, so code runs on Painter's main thread, the
only one where the API is safe.

    request   {"kind": "python" | "session" | "eval" | "js", "code": "...", "params": {},
               "token": "..." (TCP only)}
    response  {"ok": true, "result": ..., "output": "..."}
    failure   {"ok": false, "error": "...", "error_type": "...", "traceback": "...", "output": "..."}
"""

import contextlib
import hmac
import io
import json
import os
import secrets
import sys
import traceback

from PySide6 import QtNetwork
import substance_painter.js
import substance_painter.logging

TRANSPORT = os.environ.get("SP_MCP_TRANSPORT") or ("tcp" if sys.platform == "win32" else "unix")
SOCKET_PATH = os.environ.get("SP_MCP_SOCKET", os.path.expanduser("~/.painter_bridge.sock"))
MAX_REQUEST_BYTES = 32 * 1024 * 1024


def default_bridge_file():
    """Where the TCP bridge publishes its port and token. Keep in step with client.py."""
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or os.path.expanduser(r"~\AppData\Local")
        return os.path.join(base, "substance-painter-mcp", "bridge.json")
    return os.path.expanduser("~/.painter_bridge.json")


BRIDGE_FILE = os.environ.get("SP_MCP_BRIDGE_FILE") or default_bridge_file()
TOKEN = secrets.token_hex(32)

server = None
pending = {}
session = {}  # survives between "session" requests, for execute_python


def evaluate(request):
    kind, code = request["kind"], request["code"]
    if kind == "js":
        return substance_painter.js.evaluate(code)
    if kind == "eval":
        return eval(compile(code, "<painter-bridge>", "eval"), {})
    if kind == "session":
        scope = session
        scope.pop("result", None)
    elif kind == "python":
        scope = {}
    else:
        raise ValueError("Unknown request kind: %s" % kind)
    scope["params"] = request.get("params") or {}
    exec(compile(code, "<painter-bridge>", "exec"), scope)
    return scope.get("result")


def authorized(request):
    if TRANSPORT != "tcp":
        return True  # the Unix socket's file permissions already did this
    token = request.get("token") if isinstance(request, dict) else None
    return isinstance(token, str) and hmac.compare_digest(token, TOKEN)


def handle(line):
    output = io.StringIO()
    try:
        request = json.loads(line)
        if not authorized(request):
            raise PermissionError("Bad or missing bridge token")
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
            reply = {"ok": True, "result": evaluate(request)}
    except BaseException as exc:
        reply = {
            "ok": False,
            "error": str(exc),
            "error_type": type(exc).__name__,
            "traceback": traceback.format_exc(),
        }
    reply["output"] = output.getvalue()
    return json.dumps(reply, default=str, ensure_ascii=False).encode("utf-8")


def hang_up(socket):
    # QLocalSocket and QTcpSocket name this differently.
    if hasattr(socket, "disconnectFromServer"):
        socket.disconnectFromServer()
    else:
        socket.disconnectFromHost()


def on_ready(socket):
    buffered = pending.get(socket)
    if buffered is None:
        return
    buffered += bytes(socket.readAll())
    if len(buffered) > MAX_REQUEST_BYTES:
        socket.abort()
    elif buffered.endswith(b"\n"):
        pending[socket] = bytearray()
        socket.write(handle(bytes(buffered)) + b"\n")
        socket.flush()
        hang_up(socket)


def on_gone(socket):
    pending.pop(socket, None)
    socket.deleteLater()


def on_connection():
    while server.hasPendingConnections():
        socket = server.nextPendingConnection()
        pending[socket] = bytearray()
        socket.readyRead.connect(lambda s=socket: on_ready(s))
        socket.disconnected.connect(lambda s=socket: on_gone(s))


def write_bridge_file(port):
    """Publish port and token atomically, readable only by this user."""
    directory = os.path.dirname(BRIDGE_FILE)
    if directory:
        os.makedirs(directory, exist_ok=True)
    temporary = BRIDGE_FILE + ".%d.tmp" % os.getpid()
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle_:
        json.dump(
            {"transport": "tcp", "host": "127.0.0.1", "port": port, "token": TOKEN,
             "pid": os.getpid()},
            handle_,
        )
    os.replace(temporary, BRIDGE_FILE)


def remove_bridge_file():
    """Delete the file only if it is still ours; a newer Painter may have replaced it."""
    try:
        with open(BRIDGE_FILE, encoding="utf-8") as handle_:
            if json.load(handle_).get("token") != TOKEN:
                return
        os.remove(BRIDGE_FILE)
    except (OSError, ValueError):
        pass


def start_local_server():
    global server
    QtNetwork.QLocalServer.removeServer(SOCKET_PATH)
    server = QtNetwork.QLocalServer()
    server.setSocketOptions(QtNetwork.QLocalServer.SocketOption.UserAccessOption)
    server.newConnection.connect(on_connection)
    if not server.listen(SOCKET_PATH):
        substance_painter.logging.error("Bridge failed: " + server.errorString())
        server = None
        return
    substance_painter.logging.info("Bridge listening on " + SOCKET_PATH)


def start_tcp_server():
    global server
    port = int(os.environ.get("SP_MCP_PORT", "0"))  # 0: let the OS pick a free port
    server = QtNetwork.QTcpServer()
    server.newConnection.connect(on_connection)
    if not server.listen(QtNetwork.QHostAddress(QtNetwork.QHostAddress.SpecialAddress.LocalHost), port):
        substance_painter.logging.error("Bridge failed: " + server.errorString())
        server = None
        return
    try:
        write_bridge_file(server.serverPort())
    except OSError as exc:
        substance_painter.logging.error("Bridge failed to write %s: %s" % (BRIDGE_FILE, exc))
        server.close()
        server = None
        return
    substance_painter.logging.info(
        "Bridge listening on 127.0.0.1:%d (details in %s)" % (server.serverPort(), BRIDGE_FILE)
    )


def start_plugin():
    if TRANSPORT == "tcp":
        start_tcp_server()
    else:
        start_local_server()


def close_plugin():
    global server
    if server:
        server.close()
        server = None
        if TRANSPORT == "tcp":
            remove_bridge_file()
