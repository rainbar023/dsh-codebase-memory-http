"""Keep one Codebase Memory MCP stdio session alive per project root.

The upstream server only registers a file watcher for projects that are the
working directory of an active MCP session.  Codebase Memory's HTTP bridge can
only own a single working directory, so this helper keeps one long-lived
session per project instead: it starts the upstream with the project root as
its working directory, calls ``index_repository`` once to register the
watcher, and stays connected until the session ends.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import queue
import re
import signal
import sys
import threading
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any, Iterable, Sequence

# Import the stdio client from the bridge next to this file.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from cbm_http_bridge import McpProcess, resolve_executable  # noqa: E402

LOGGER = logging.getLogger("cbm_watch_holder")
UPSTREAM_LOGGER = logging.getLogger("cbm_http_bridge")

INITIALIZE_TIMEOUT_SECONDS = 120
INDEX_TIMEOUT_SECONDS = 1800
RETRY_DELAY_SECONDS = 5.0
MAX_RETRY_DELAY_SECONDS = 60.0
POLL_INTERVAL_SECONDS = 1.0
WATCHED_PATTERN = re.compile(r"(?m)^\s*watched:\s*(true|false)\s*$")

# Windows job object keeps the child processes bound to this process lifetime.
_JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000
_JobObjectExtendedLimitInformation = 9
_JOB_HANDLE: int | None = None


def default_log_file() -> Path:
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / ".local" / "state")
    return Path(base) / "codebase-memory-mcp" / "watch-holder.log"


def configure_logging(log_file: Path) -> None:
    log_file.parent.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(log_file, maxBytes=2 * 1024 * 1024, backupCount=3, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    for logger in (LOGGER, UPSTREAM_LOGGER):
        logger.setLevel(logging.INFO)
        logger.addHandler(handler)
        logger.propagate = False


def normalize_projects(values: Iterable[str]) -> list[str]:
    """Resolve project roots, reject missing directories and drop duplicates."""
    projects: list[str] = []
    seen: set[str] = set()
    for value in values:
        raw = (value or "").strip().strip('"')
        if not raw:
            continue
        try:
            resolved = Path(raw).expanduser().resolve(strict=True)
        except FileNotFoundError as exc:
            raise ValueError(f"project directory does not exist: {value}") from exc
        if not resolved.is_dir():
            raise ValueError(f"project path is not a directory: {value}")
        text = str(resolved)
        key = os.path.normcase(text)
        if key in seen:
            continue
        seen.add(key)
        projects.append(text)
    return projects


def read_projects_file(path: Path) -> list[str]:
    entries: list[str] = []
    for raw in path.read_text(encoding="utf-8-sig").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        entries.append(line)
    return entries


def env_projects() -> list[str]:
    return [part for part in os.environ.get("CBM_WATCH_PROJECTS", "").split(os.pathsep) if part.strip()]


def enable_kill_on_close_job() -> bool:
    """Windows: kill the upstream sessions when this process exits."""
    if os.name != "nt":
        return False
    try:
        import ctypes
        from ctypes import wintypes

        class IoCounters(ctypes.Structure):
            _fields_ = [
                ("ReadOperationCount", ctypes.c_uint64),
                ("WriteOperationCount", ctypes.c_uint64),
                ("OtherOperationCount", ctypes.c_uint64),
                ("ReadTransferCount", ctypes.c_uint64),
                ("WriteTransferCount", ctypes.c_uint64),
                ("OtherTransferCount", ctypes.c_uint64),
            ]

        class BasicLimits(ctypes.Structure):
            _fields_ = [
                ("PerProcessUserTimeLimit", ctypes.c_int64),
                ("PerJobUserTimeLimit", ctypes.c_int64),
                ("LimitFlags", wintypes.DWORD),
                ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t),
                ("ActiveProcessLimit", wintypes.DWORD),
                ("Affinity", ctypes.c_size_t),
                ("PriorityClass", wintypes.DWORD),
                ("SchedulingClass", wintypes.DWORD),
            ]

        class ExtendedLimits(ctypes.Structure):
            _fields_ = [
                ("BasicLimitInformation", BasicLimits),
                ("IoInfo", IoCounters),
                ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t),
            ]

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
        kernel32.CreateJobObjectW.restype = wintypes.HANDLE
        kernel32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        kernel32.SetInformationJobObject.restype = wintypes.BOOL
        kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL

        job = kernel32.CreateJobObjectW(None, None)
        if not job:
            return False
        limits = ExtendedLimits()
        limits.BasicLimitInformation.LimitFlags = _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        ok = kernel32.SetInformationJobObject(
            job, _JobObjectExtendedLimitInformation, ctypes.byref(limits), ctypes.sizeof(limits)
        )
        if ok:
            ok = kernel32.AssignProcessToJobObject(job, kernel32.GetCurrentProcess())
        if not ok:
            kernel32.CloseHandle(job)
            return False
        global _JOB_HANDLE
        _JOB_HANDLE = job
        return True
    except Exception:  # pragma: no cover - best effort only
        return False


def tool_value(result: Any, tool: str) -> Any:
    """Read structured tool data, falling back to JSON or text content."""
    if not isinstance(result, dict):
        return result

    content = result.get("content")
    text = "\n".join(
        str(item.get("text", ""))
        for item in content
        if isinstance(item, dict) and item.get("type") == "text"
    ) if isinstance(content, list) else ""
    if result.get("isError"):
        raise RuntimeError(f"{tool} failed: {text[:500] or 'upstream reported an error'}")

    structured = result.get("structuredContent")
    if structured is not None:
        return structured
    if text:
        try:
            return json.loads(text)
        except ValueError:
            return {"text": text}
    return {"content": content} if content else {}


class WatchSession:
    """One upstream MCP stdio session whose working directory is a project root."""

    def __init__(self, executable: str | Sequence[str], project: str, mode: str = "full",
                 index_timeout: float = INDEX_TIMEOUT_SECONDS) -> None:
        self.executable = executable
        self.project = project
        self.mode = mode
        self.index_timeout = index_timeout
        self.initialize_timeout = min(INITIALIZE_TIMEOUT_SECONDS, index_timeout)
        self.process: McpProcess | None = None
        self.request_id = 0

    def _request(self, method: str, params: dict[str, Any]) -> Any:
        if self.process is None:
            raise RuntimeError("session is not started")
        self.request_id += 1
        response = self.process.send({"jsonrpc": "2.0", "id": self.request_id, "method": method, "params": params})
        if not isinstance(response, dict):
            raise RuntimeError(f"{method} returned no response")
        if "error" in response:
            raise RuntimeError(f"{method} failed: {response['error']}")
        return response.get("result")

    def _notify(self, method: str) -> None:
        if self.process is None:
            raise RuntimeError("session is not started")
        self.process.send({"jsonrpc": "2.0", "method": method})

    def start(self) -> None:
        self.process = McpProcess(self.executable, self.project, request_timeout=self.initialize_timeout)
        self._request("initialize", {
            "protocolVersion": "2025-03-26",
            "capabilities": {},
            "clientInfo": {"name": "cbm-watch-holder", "version": "1.0"},
        })
        self.process.request_timeout = self.index_timeout
        self._notify("notifications/initialized")

    def index(self) -> str | None:
        """Index the project once so the upstream registers its file watcher."""
        result = self._request("tools/call", {
            "name": "index_repository",
            "arguments": {"repo_path": self.project, "mode": self.mode},
        })
        payload = tool_value(result, "index_repository")
        rendered = json.dumps(payload, ensure_ascii=False)
        LOGGER.info("index complete project=%s result=%s", self.project, rendered[:300].replace("\n", " "))
        if isinstance(payload, dict):
            name = payload.get("project")
            return str(name) if name else None
        return None

    def watch_state(self, project_name: str) -> str | None:
        """Return 'true'/'false' from index_status, or None when unknown."""
        try:
            result = self._request("tools/call", {
                "name": "index_status",
                "arguments": {"project": project_name, "format": "json"},
            })
            payload = tool_value(result, "index_status")
        except (OSError, RuntimeError, queue.Empty) as exc:
            LOGGER.warning("watch status probe failed project=%s error=%s", self.project, exc)
            return None
        if isinstance(payload, dict):
            watch = payload.get("watch")
            watched = watch.get("watched") if isinstance(watch, dict) else payload.get("watched")
            if isinstance(watched, bool):
                return "true" if watched else "false"
            if isinstance(watched, str) and watched.lower() in ("true", "false"):
                return watched.lower()
            text = payload.get("text", "")
        else:
            text = payload if isinstance(payload, str) else ""
        match = WATCHED_PATTERN.search(text)
        return match.group(1) if match else None

    def alive(self) -> bool:
        return self.process is not None and self.process.process.poll() is None

    def close(self) -> None:
        if self.process is not None:
            try:
                self.process.close()
            finally:
                self.process = None
                LOGGER.info("session closed project=%s", self.project)


class ProjectWatch(threading.Thread):
    """Keeps re-establishing one project's session whenever it drops."""

    def __init__(self, executable: str | Sequence[str], project: str, *, stop_event: threading.Event,
                 mode: str = "full", index_timeout: float = INDEX_TIMEOUT_SECONDS,
                 retry_delay: float = RETRY_DELAY_SECONDS, poll_interval: float = POLL_INTERVAL_SECONDS,
                 session_factory: Any = WatchSession) -> None:
        super().__init__(name=f"watch:{os.path.basename(project.rstrip(os.sep)) or project}", daemon=True)
        self.executable = executable
        self.project = project
        self.mode = mode
        self.index_timeout = index_timeout
        self.retry_delay = retry_delay
        self.poll_interval = poll_interval
        self.stop_event = stop_event
        self.session_factory = session_factory
        self.session: WatchSession | None = None

    def run(self) -> None:
        failures = 0
        while not self.stop_event.is_set():
            session = self.session_factory(self.executable, self.project, self.mode, self.index_timeout)
            self.session = session
            try:
                session.start()
                project_name = session.index()
                watch = session.watch_state(project_name) if project_name else None
                if watch == "true":
                    failures = 0
                    LOGGER.info("watch registered project=%s", self.project)
                elif watch == "false":
                    failures = 0
                    LOGGER.warning("watch inactive project=%s hint=auto_watch may be disabled upstream", self.project)
                else:
                    LOGGER.warning("watch state unknown project=%s", self.project)
                while not self.stop_event.wait(self.poll_interval):
                    if not session.alive():
                        LOGGER.warning("upstream session exited project=%s", self.project)
                        break
            except (OSError, RuntimeError, ValueError, queue.Empty) as exc:
                LOGGER.warning("watch session failed project=%s error=%s", self.project, exc)
            finally:
                self.session = None
                try:
                    session.close()
                except Exception as close_error:  # pragma: no cover - cleanup is best effort
                    LOGGER.warning("session close failed project=%s error=%s", self.project, close_error)
            if self.stop_event.is_set():
                break
            failures += 1
            delay = min(self.retry_delay * failures, MAX_RETRY_DELAY_SECONDS)
            LOGGER.info("retrying project=%s in %.1fs", self.project, delay)
            if self.stop_event.wait(delay):
                break


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="cbm_watch_holder",
        description="Keep codebase-memory auto-watch sessions alive, one per project root.",
    )
    parser.add_argument("--executable", default=resolve_executable(),
                        help="upstream codebase-memory-mcp executable (default: CBM_EXE or PATH)")
    parser.add_argument("--project", action="append", default=[], help="project root; repeatable")
    parser.add_argument("--projects-file", type=Path, help="file with one project root per line (# comments allowed)")
    parser.add_argument("--mode", choices=("full", "moderate", "fast"), default="full",
                        help="index mode used for the initial index_repository call")
    parser.add_argument("--log-file", type=Path, default=None,
                        help="log file (default: CBM_WATCH_LOG_FILE or %%LOCALAPPDATA%%/codebase-memory-mcp/watch-holder.log)")
    parser.add_argument("--index-timeout", type=float, default=INDEX_TIMEOUT_SECONDS,
                        help="seconds to wait for initialize / index_repository responses")
    parser.add_argument("--retry-delay", type=float, default=RETRY_DELAY_SECONDS,
                        help="base delay in seconds between retries after a session ends")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.log_file is None:
        args.log_file = Path(os.environ.get("CBM_WATCH_LOG_FILE") or default_log_file())
    configure_logging(args.log_file)

    raw: list[str] = list(args.project)
    try:
        if args.projects_file:
            raw += read_projects_file(args.projects_file)
        raw += env_projects()
        projects = normalize_projects(raw)
    except (OSError, ValueError) as exc:
        LOGGER.error("invalid watch projects: %s", exc)
        print(f"error: {exc}", file=sys.stderr)
        return 2
    if not projects:
        message = "no projects: pass --project, --projects-file or CBM_WATCH_PROJECTS"
        LOGGER.error(message)
        print(f"error: {message}", file=sys.stderr)
        return 2
    if isinstance(args.executable, str) and (os.sep in args.executable or "/" in args.executable):
        if not Path(args.executable).is_file():
            message = f"upstream executable not found: {args.executable}"
            LOGGER.error(message)
            print(f"error: {message}", file=sys.stderr)
            return 2

    job_bound = enable_kill_on_close_job()
    LOGGER.info("watch holder starting pid=%s job_bound=%s projects=%d: %s",
                os.getpid(), job_bound, len(projects), " | ".join(projects))

    stop_event = threading.Event()

    def _handle_stop(signum: int, _frame: Any) -> None:
        LOGGER.info("signal received signum=%s", signum)
        stop_event.set()

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(sig, _handle_stop)
        except (ValueError, OSError):  # pragma: no cover - not on the main thread
            pass

    threads = [
        ProjectWatch(args.executable, project, stop_event=stop_event, mode=args.mode,
                     index_timeout=args.index_timeout, retry_delay=args.retry_delay)
        for project in projects
    ]
    for thread in threads:
        thread.start()
    try:
        while not stop_event.wait(0.5):
            if not any(thread.is_alive() for thread in threads):
                LOGGER.error("all watch threads stopped unexpectedly")
                break
    except KeyboardInterrupt:  # pragma: no cover - SIGINT handler usually fires first
        stop_event.set()
    stop_event.set()
    for thread in threads:
        thread.join(timeout=10)
    LOGGER.info("watch holder stopped")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
