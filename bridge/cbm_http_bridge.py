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


def schema_accepts_json(schema: Any) -> bool:
    if not isinstance(schema, dict):
        return False
    if isinstance(schema.get("enum"), list) and "json" not in schema["enum"]:
        return False
    if "const" in schema and schema["const"] != "json":
        return False

    schema_type = schema.get("type")
    if schema_type is not None:
        allowed_types = schema_type if isinstance(schema_type, list) else [schema_type]
        if "string" not in allowed_types:
            return False

    for key in ("anyOf", "oneOf"):
        branches = schema.get(key)
        if isinstance(branches, list):
            matches = sum(schema_accepts_json(branch) for branch in branches)
            if (key == "anyOf" and matches == 0) or (key == "oneOf" and matches != 1):
                return False
    branches = schema.get("allOf")
    if isinstance(branches, list) and not all(schema_accepts_json(branch) for branch in branches):
        return False

    not_schema = schema.get("not")
    if isinstance(not_schema, dict) and schema_accepts_json(not_schema):
        return False
    return True


def tool_result_text(response: Any) -> str:
    if not isinstance(response, dict) or not isinstance(response.get("result"), dict):
        return ""
    result = response["result"]
    content = result.get("content")
    if isinstance(content, list):
        return "\n".join(
            str(block.get("text", ""))
            for block in content
            if isinstance(block, dict) and block.get("type") == "text"
        )
    return ""


def search_qualified_names(value: Any) -> set[str]:
    names: set[str] = set()
    if not isinstance(value, dict):
        return names

    for key in ("qualified_name", "qn"):
        direct_name = value.get(key)
        if isinstance(direct_name, str) and direct_name:
            names.add(direct_name)

    def add_rows(rows: Any, qn_prefix: Any = "") -> None:
        if not isinstance(rows, list):
            return
        prefix = qn_prefix if isinstance(qn_prefix, str) else ""
        for row in rows:
            if isinstance(row, dict):
                has_qualified_name = False
                for key in ("qualified_name", "qn"):
                    qualified_name = row.get(key)
                    if isinstance(qualified_name, str) and qualified_name:
                        names.add(qualified_name)
                        has_qualified_name = True
                if has_qualified_name:
                    continue
                symbol_name = row.get("name")
            elif isinstance(row, list) and row:
                symbol_name = row[0]
            elif isinstance(row, str):
                symbol_name = row
            else:
                continue
            if isinstance(symbol_name, str) and symbol_name:
                names.add(f"{prefix}.{symbol_name}" if prefix else symbol_name)

    groups = value.get("groups")
    if isinstance(groups, list):
        for group in groups:
            if isinstance(group, dict):
                add_rows(group.get("rows"), group.get("qn_prefix", ""))
    add_rows(value.get("rows"), value.get("qn_prefix", ""))
    for key in ("results", "matches"):
        add_rows(value.get(key))
    return names


def structured_tool_result(response: Any) -> Any:
    if not isinstance(response, dict) or not isinstance(response.get("result"), dict):
        return response

    result = response["result"]
    structured_content = result.get("structuredContent")
    if structured_content is None:
        content = result.get("content")
        if not isinstance(content, list) or not content:
            structured_content = {}
        elif all(isinstance(block, dict) and block.get("type") == "text" for block in content):
            text = "\n".join(str(block.get("text", "")) for block in content)
            try:
                structured_content = json.loads(text)
            except (TypeError, ValueError):
                structured_content = {"text": text}
        else:
            structured_content = {"content": content}

    normalized_result = dict(result)
    normalized_result["structuredContent"] = structured_content
    normalized_result["content"] = [{
        "type": "text",
        "text": json.dumps(structured_content, ensure_ascii=False, separators=(",", ":")),
    }]
    normalized_response = dict(response)
    normalized_response["result"] = normalized_result
    return normalized_response


def tool_structured_content(response: Any) -> Any:
    normalized = structured_tool_result(response)
    if not isinstance(normalized, dict) or not isinstance(normalized.get("result"), dict):
        return None
    return normalized["result"].get("structuredContent")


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
        self.tool_schema_lock = threading.Lock()
        self.json_format_tools: frozenset[str] | None = None
        self.reader = threading.Thread(target=self._read_stdout, daemon=True)
        self.reader.start()
        self.stderr_reader = threading.Thread(target=self._read_stderr, daemon=True)
        self.stderr_reader.start()

    def tools_with_json_format(self) -> frozenset[str]:
        with self.tool_schema_lock:
            if self.json_format_tools is not None:
                return self.json_format_tools

            tool_names: set[str] = set()
            cursor: str | None = None
            seen_cursors: set[str] = set()
            while True:
                params = {"cursor": cursor} if cursor else {}
                response = self.send({
                    "jsonrpc": "2.0",
                    "id": f"cbm-tools-list-{uuid.uuid4()}",
                    "method": "tools/list",
                    "params": params,
                })
                if not isinstance(response, dict) or "error" in response:
                    break
                result = response.get("result")
                if not isinstance(result, dict):
                    break
                tools = result.get("tools", [])
                if not isinstance(tools, list):
                    break
                for tool in tools:
                    if not isinstance(tool, dict) or not isinstance(tool.get("name"), str):
                        continue
                    input_schema = tool.get("inputSchema")
                    properties = input_schema.get("properties") if isinstance(input_schema, dict) else None
                    format_schema = properties.get("format") if isinstance(properties, dict) else None
                    if schema_accepts_json(format_schema):
                        tool_names.add(tool["name"])
                next_cursor = result.get("nextCursor")
                if not isinstance(next_cursor, str) or not next_cursor or next_cursor in seen_cursors:
                    break
                seen_cursors.add(next_cursor)
                cursor = next_cursor

            self.json_format_tools = frozenset(tool_names)
            return self.json_format_tools

    def request_with_json_format(self, payload: dict[str, Any]) -> dict[str, Any]:
        if payload.get("method") != "tools/call":
            return payload
        params = payload.get("params")
        if not isinstance(params, dict) or params.get("name") not in self.tools_with_json_format():
            return payload
        arguments = params.get("arguments")
        if arguments is not None and not isinstance(arguments, dict):
            return payload

        normalized_payload = dict(payload)
        normalized_params = dict(params)
        normalized_arguments = dict(arguments or {})
        normalized_arguments["format"] = "json"
        normalized_params["arguments"] = normalized_arguments
        normalized_payload["params"] = normalized_params
        return normalized_payload

    def retry_missing_snippet_symbol(self, payload: dict[str, Any], response: Any) -> Any:
        if payload.get("method") != "tools/call":
            return response
        params = payload.get("params")
        if not isinstance(params, dict) or params.get("name") != "get_code_snippet":
            return response
        if not isinstance(response, dict) or not isinstance(response.get("result"), dict):
            return response
        if not response["result"].get("isError"):
            return response

        error_text = tool_result_text(response)
        if not re.search(r"\bsymbol not found\b", error_text, re.IGNORECASE):
            return response

        arguments = params.get("arguments")
        if not isinstance(arguments, dict):
            return response
        qualified_name = arguments.get("qualified_name")
        project = arguments.get("project")
        if not isinstance(qualified_name, str) or not qualified_name or not isinstance(project, str) or not project:
            return response
        symbol_name = qualified_name.rsplit(".", 1)[-1]
        search_request = {
            "jsonrpc": "2.0",
            "id": f"cbm-symbol-search-{uuid.uuid4()}",
            "method": "tools/call",
            "params": {
                "name": "search_graph",
                "arguments": {
                    "project": project,
                    "name_pattern": f"^{re.escape(symbol_name)}$",
                    "limit": 20,
                    "format": "json",
                },
            },
        }
        try:
            search_request = self.request_with_json_format(search_request)
            search_response = self.send(search_request)
        except (OSError, RuntimeError, queue.Empty):
            return response
        if not isinstance(search_response, dict):
            return response
        search_result = search_response.get("result")
        if not isinstance(search_result, dict) or search_result.get("isError"):
            return response

        candidates = search_qualified_names(tool_structured_content(search_response))
        if len(candidates) != 1:
            return response

        retry_params = dict(params)
        retry_arguments = dict(arguments)
        retry_arguments["qualified_name"] = next(iter(candidates))
        retry_params["arguments"] = retry_arguments
        retry_request = dict(payload)
        retry_request["id"] = f"cbm-snippet-retry-{uuid.uuid4()}"
        retry_request["params"] = retry_params
        try:
            retry_response = self.send(self.request_with_json_format(retry_request))
        except (OSError, RuntimeError, queue.Empty):
            return response
        if isinstance(retry_response, dict):
            retry_response = dict(retry_response)
            retry_response["id"] = payload.get("id")
            return retry_response
        return response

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
            request = bridge.request_with_json_format(payload) if method == "tools/call" else payload
            response = bridge.send(request)
            if method == "tools/call":
                response = bridge.retry_missing_snippet_symbol(request, response)
                response = structured_tool_result(response)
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
