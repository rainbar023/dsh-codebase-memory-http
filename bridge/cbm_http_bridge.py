from __future__ import annotations

import json
import os
import queue
import subprocess
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import urlsplit


DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8765
MAX_REQUEST_BYTES = 16 * 1024 * 1024
REQUEST_TIMEOUT_SECONDS = 300


def resolve_executable() -> str:
    configured = os.environ.get("CBM_EXE")
    if configured:
        return configured
    return "codebase-memory-mcp.exe" if os.name == "nt" else "codebase-memory-mcp"


class McpProcess:
    def __init__(self, executable: str) -> None:
        self.process = subprocess.Popen(
            [executable],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            bufsize=0,
        )
        self.responses: queue.Queue[dict[str, Any]] = queue.Queue()
        self.lock = threading.Lock()
        self.reader = threading.Thread(target=self._read_stdout, daemon=True)
        self.reader.start()

    def _read_stdout(self) -> None:
        assert self.process.stdout is not None
        while line := self.process.stdout.readline():
            try:
                message = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(message, dict) and "id" in message:
                self.responses.put(message)

    def send(self, message: dict[str, Any]) -> dict[str, Any] | None:
        with self.lock:
            if self.process.poll() is not None:
                raise RuntimeError("codebase-memory-mcp process has exited")
            assert self.process.stdin is not None
            self.process.stdin.write(
                (json.dumps(message, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
            )
            self.process.stdin.flush()
            if "id" not in message:
                return None
            while True:
                response = self.responses.get(timeout=REQUEST_TIMEOUT_SECONDS)
                if response.get("id") == message["id"]:
                    return response

    def close(self) -> None:
        if self.process.poll() is None:
            self.process.terminate()


class BridgeServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address: tuple[str, int], executable: str) -> None:
        super().__init__(address, Handler)
        self.executable = executable
        self.sessions: dict[str, McpProcess] = {}
        self.sessions_lock = threading.Lock()


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    @property
    def bridge(self) -> BridgeServer:
        return self.server  # type: ignore[return-value]

    def log_message(self, _format: str, *_args: Any) -> None:
        return

    def _reply(self, status: int, body: bytes = b"", content_type: str = "application/json") -> None:
        self.send_response(status)
        self.send_header("Content-Length", str(len(body)))
        if body:
            self.send_header("Content-Type", content_type)
        self.end_headers()
        if body:
            self.wfile.write(body)

    def do_GET(self) -> None:
        if urlsplit(self.path).path == "/health":
            self._reply(200, b'{"status":"ok"}')
            return
        self._reply(404)

    def do_POST(self) -> None:
        if urlsplit(self.path).path != "/mcp":
            self._reply(404)
            return

        try:
            length = int(self.headers.get("Content-Length", "0"))
            if length < 1 or length > MAX_REQUEST_BYTES:
                self._reply(400)
                return
            payload = json.loads(self.rfile.read(length))
            if not isinstance(payload, dict):
                self._reply(400)
                return
        except (ValueError, json.JSONDecodeError):
            self._reply(400)
            return

        method = payload.get("method")
        session_id = self.headers.get("Mcp-Session-Id")
        if method == "initialize":
            try:
                bridge = McpProcess(self.bridge.executable)
            except OSError:
                self._reply(502)
                return
            session_id = str(uuid.uuid4())
            with self.bridge.sessions_lock:
                self.bridge.sessions[session_id] = bridge
        else:
            with self.bridge.sessions_lock:
                bridge = self.bridge.sessions.get(session_id or "")
            if bridge is None:
                self._reply(404)
                return

        try:
            response = bridge.send(payload)
        except (OSError, RuntimeError, queue.Empty):
            if session_id:
                with self.bridge.sessions_lock:
                    self.bridge.sessions.pop(session_id, None)
            bridge.close()
            self._reply(502)
            return

        if method == "notifications/initialized" or response is None:
            self.send_response(202)
            self.send_header("Content-Length", "0")
            if session_id:
                self.send_header("Mcp-Session-Id", session_id)
            self.end_headers()
            return

        body = json.dumps(response, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        if session_id:
            self.send_header("Mcp-Session-Id", session_id)
        self.end_headers()
        self.wfile.write(body)

    def do_DELETE(self) -> None:
        if urlsplit(self.path).path != "/mcp":
            self._reply(404)
            return
        session_id = self.headers.get("Mcp-Session-Id")
        with self.bridge.sessions_lock:
            bridge = self.bridge.sessions.pop(session_id or "", None)
        if bridge is None:
            self._reply(404)
            return
        bridge.close()
        self._reply(204)


def main() -> None:
    executable = resolve_executable()
    if os.path.sep in executable and not os.path.isfile(executable):
        raise FileNotFoundError(executable)

    host = os.environ.get("CBM_HOST", DEFAULT_HOST)
    port = int(os.environ.get("CBM_PORT", str(DEFAULT_PORT)))
    server = BridgeServer((host, port), executable)
    print(f"Codebase Memory MCP HTTP bridge listening on http://{host}:{port}/mcp")
    server.serve_forever()


if __name__ == "__main__":
    main()
