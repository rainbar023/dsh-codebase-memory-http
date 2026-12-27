from __future__ import annotations

import argparse
import json
import logging
import os
import queue
import re
import subprocess
import sys
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any, Sequence
from urllib.parse import urlsplit


DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8765
MAX_REQUEST_BYTES = 16 * 1024 * 1024
REQUEST_TIMEOUT_SECONDS = 300
LOGGER = logging.getLogger("cbm_http_bridge")


def resolve_executable() -> str:
    configured = os.environ.get("CBM_EXE")
    if configured:
        return configured
    name = "codebase-memory-mcp.exe" if os.name == "nt" else "codebase-memory-mcp"
    sibling = Path(__file__).resolve().with_name(name)
    return str(sibling) if sibling.is_file() else name


class McpProcess:
    def __init__(self, executable: str | Sequence[str], working_directory: str | None = None,
                 request_timeout: float = REQUEST_TIMEOUT_SECONDS) -> None:
        command = [executable] if isinstance(executable, str) else [str(part) for part in executable]
        self.request_timeout = request_timeout
        self.process = subprocess.Popen(
            command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            bufsize=0,
            cwd=working_directory,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
        self.responses: queue.Queue[dict[str, Any]] = queue.Queue()
        self.lock = threading.Lock()
        self.reader = threading.Thread(target=self._read_stdout, daemon=True)
        self.reader.start()
        self.stderr_reader = threading.Thread(target=self._read_stderr, daemon=True)
        self.stderr_reader.start()

    def _read_stderr(self) -> None:
        assert self.process.stderr is not None
        for line in self.process.stderr:
            LOGGER.warning("MCP stderr: %s", line.decode("utf-8", errors="replace").rstrip())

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
                response = self.responses.get(timeout=self.request_timeout)
                if response.get("id") == message["id"]:
                    return response

    def close(self) -> None:
        if self.process.poll() is None:
            self.process.terminate()
        try:
            self.process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait(timeout=5)
        self.reader.join(timeout=1)
        self.stderr_reader.join(timeout=1)
        for stream in (self.process.stdin, self.process.stdout, self.process.stderr):
            if stream is not None:
                stream.close()


class BridgeServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address: tuple[str, int], executable: str,
                 working_directory: str | None = None) -> None:
        super().__init__(address, Handler)
        self.executable = executable
        self.working_directory = working_directory
        self.sessions: dict[str, McpProcess] = {}
        self.sessions_lock = threading.Lock()

    def handle_error(self, request: Any, client_address: Any) -> None:
        LOGGER.error("HTTP request failed from %s", client_address, exc_info=sys.exc_info())

    def server_close(self) -> None:
        super().server_close()
        with self.sessions_lock:
            sessions = list(self.sessions.values())
            self.sessions.clear()
        for session in sessions:
            session.close()


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def handle(self) -> None:
        try:
            super().handle()
        except (ConnectionResetError, ConnectionAbortedError, BrokenPipeError):
            # A cancelled request or a discarded keep-alive socket ends this connection.
            self.close_connection = True
            LOGGER.info("Client disconnected: %s", self.client_address)

    @property
    def bridge(self) -> BridgeServer:
        return self.server  # type: ignore[return-value]

    def log_message(self, _format: str, *_args: Any) -> None:
        return

    def log_request(self, code: int | str = "-", size: int | str = "-") -> None:
        if not str(code).isdigit() or int(code) < 400:
            return
        method = getattr(self, "command", "") or ""
        method = method if re.fullmatch(r"[A-Z]{1,16}", method) else "invalid"
        # Query strings, bodies and headers may contain credentials or source code.
        path = urlsplit(getattr(self, "path", "")).path[:160]
        LOGGER.warning(
            "HTTP response method=%s path=%r status=%s content_length=%r transfer_encoding=%r client=%s",
            method, path, code, self.headers.get("Content-Length", "")[:20],
            self.headers.get("Transfer-Encoding", "")[:40], self.client_address,
        )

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
        if urlsplit(self.path).path == "/mcp":
            self.send_response(405)
            self.send_header("Allow", "POST, DELETE")
            self.send_header("Content-Length", "0")
            self.end_headers()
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
                bridge = McpProcess(self.bridge.executable, self.bridge.working_directory)
            except OSError:
                LOGGER.exception("Failed to start MCP process")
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
            LOGGER.exception("MCP request failed: %s", method)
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


def default_log_file() -> Path:
    base = Path(os.environ.get("LOCALAPPDATA", str(Path.home() / ".local" / "state")))
    return base / "codebase-memory-mcp" / "http-bridge.log"


def configure_logging(log_file: Path) -> None:
    log_file.parent.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(log_file, maxBytes=2 * 1024 * 1024, backupCount=3, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    LOGGER.setLevel(logging.INFO)
    LOGGER.addHandler(handler)
    LOGGER.propagate = False


def main() -> None:
    parser = argparse.ArgumentParser(description="Codebase Memory MCP HTTP bridge")
    parser.add_argument("--executable", default=resolve_executable())
    parser.add_argument("--working-directory", type=Path, default=os.environ.get("CBM_WORKING_DIRECTORY"))
    parser.add_argument("--host", default=os.environ.get("CBM_HOST", DEFAULT_HOST))
    parser.add_argument("--port", type=int, default=os.environ.get("CBM_PORT", str(DEFAULT_PORT)))
    parser.add_argument("--log-file", type=Path, default=os.environ.get("CBM_LOG_FILE", str(default_log_file())))
    args = parser.parse_args()
    configure_logging(args.log_file)
    try:
        if ("/" in args.executable or "\\" in args.executable) and not Path(args.executable).is_file():
            raise FileNotFoundError(args.executable)
        working_directory = str(args.working_directory.resolve(strict=True)) if args.working_directory else None
        if working_directory and not Path(working_directory).is_dir():
            raise NotADirectoryError(working_directory)
        with BridgeServer((args.host, args.port), args.executable, working_directory) as server:
            LOGGER.info("Listening on http://%s:%s/mcp (PID %s)", args.host, args.port, os.getpid())
            server.serve_forever()
    except KeyboardInterrupt:
        LOGGER.info("HTTP bridge stopped")
    except Exception:
        LOGGER.exception("HTTP bridge stopped unexpectedly")
        raise


if __name__ == "__main__":
    main()
