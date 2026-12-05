"""Minimal Agent Client Protocol (ACP v1) client over stdio.

This is intentionally small: the EXE/orchestrator uses ACP only when it needs
to create, monitor, or continue a Devin session.  It is not a chat UI.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import json
import queue
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Callable

PermissionHandler = Callable[[dict[str, Any]], str | None]
EventHandler = Callable[[dict[str, Any]], None]


class AcpError(RuntimeError):
    pass


@dataclass
class AcpClient:
    devin_exe: str
    permission_handler: PermissionHandler | None = None
    event_handler: EventHandler | None = None
    process: subprocess.Popen[bytes] | None = field(default=None, init=False)
    protocol_version: int = field(default=1, init=False)
    agent_capabilities: dict[str, Any] = field(default_factory=dict, init=False)
    last_event_at: float = field(default_factory=time.time, init=False)
    events: list[dict[str, Any]] = field(default_factory=list, init=False)
    stderr_tail: bytearray = field(default_factory=bytearray, init=False)

    def __post_init__(self) -> None:
        self._id = 0
        self._pending: dict[int, queue.Queue[dict[str, Any]]] = {}
        self._stdout_thread: threading.Thread | None = None
        self._stderr_thread: threading.Thread | None = None
        self._closed = threading.Event()
        self._write_lock = threading.Lock()

    def start(self) -> None:
        if self.process:
            return
        self.process = subprocess.Popen(
            [self.devin_exe, "acp"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            bufsize=0,
        )
        self._stdout_thread = threading.Thread(target=self._read_loop, daemon=True)
        self._stdout_thread.start()
        self._stderr_thread = threading.Thread(target=self._drain_stderr, daemon=True)
        self._stderr_thread.start()

    def _drain_stderr(self) -> None:
        assert self.process and self.process.stderr
        while not self._closed.is_set():
            chunk = self.process.stderr.read(4096)
            if not chunk:
                break
            self.stderr_tail.extend(chunk)
            if len(self.stderr_tail) > 65536:
                del self.stderr_tail[:-65536]

    def _read_loop(self) -> None:
        assert self.process and self.process.stdout
        while not self._closed.is_set():
            raw = self.process.stdout.readline()
            if not raw:
                self._closed.set()
                break
            self.last_event_at = time.time()
            try:
                msg = json.loads(raw.decode("utf-8"))
            except Exception as exc:
                msg = {"method": "_client/parseError", "params": {"error": str(exc), "raw": raw[:200].hex()}}
            self.events.append(msg)
            if len(self.events) > 300:
                del self.events[:-300]
            if self.event_handler:
                try:
                    self.event_handler(msg)
                except Exception:
                    pass
            if "id" in msg and ("result" in msg or "error" in msg):
                waiter = self._pending.get(int(msg["id"]))
                if waiter:
                    waiter.put(msg)
                continue
            if "method" in msg and "id" in msg:
                self._handle_agent_request(msg)

    def _handle_agent_request(self, msg: dict[str, Any]) -> None:
        method = msg.get("method", "")
        req_id = msg.get("id")
        if method == "session/request_permission":
            option_id = None
            if self.permission_handler:
                option_id = self.permission_handler(msg.get("params") or {})
            if option_id:
                self._respond(req_id, {"outcome": {"outcome": "selected", "optionId": option_id}})
            else:
                self._respond(req_id, {"outcome": {"outcome": "cancelled"}})
            return
        self._respond_error(req_id, -32601, f"client method not implemented: {method}")

    def _send(self, payload: dict[str, Any]) -> None:
        if not self.process or not self.process.stdin:
            raise AcpError("ACP process is not running")
        data = (json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
        with self._write_lock:
            self.process.stdin.write(data)
            self.process.stdin.flush()

    def _respond(self, req_id: Any, result: dict[str, Any]) -> None:
        self._send({"jsonrpc": "2.0", "id": req_id, "result": result})

    def _respond_error(self, req_id: Any, code: int, message: str) -> None:
        self._send({"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}})

    def request(self, method: str, params: dict[str, Any], timeout: float = 60) -> dict[str, Any]:
        self.start()
        self._id += 1
        req_id = self._id
        waiter: queue.Queue[dict[str, Any]] = queue.Queue()
        self._pending[req_id] = waiter
        self._send({"jsonrpc": "2.0", "id": req_id, "method": method, "params": params})
        try:
            msg = waiter.get(timeout=timeout)
        except queue.Empty as exc:
            raise TimeoutError(f"ACP request timed out: {method}") from exc
        finally:
            self._pending.pop(req_id, None)
        if "error" in msg:
            err = msg["error"]
            raise AcpError(f"{method}: {err.get('code')} {err.get('message')}")
        return msg.get("result") or {}

    def initialize(self) -> dict[str, Any]:
        result = self.request("initialize", {
            "protocolVersion": 1,
            "clientCapabilities": {
                "auth": {"terminal": False},
                "fs": {"readTextFile": False, "writeTextFile": False},
                "terminal": False,
            },
            "clientInfo": {"name": "kasugai-devin", "title": "KASUGAI Devin Orchestrator", "version": "0.1.0"},
        }, timeout=90)
        self.protocol_version = int(result.get("protocolVersion", 1))
        self.agent_capabilities = result.get("agentCapabilities") or result.get("capabilities") or {}
        return result

    def new_session(self, cwd: str | Path, additional_dirs: list[str] | None = None) -> str:
        params: dict[str, Any] = {"cwd": str(Path(cwd).resolve()), "mcpServers": []}
        if additional_dirs:
            params["additionalDirectories"] = additional_dirs
        result = self.request("session/new", params, timeout=120)
        session_id = result.get("sessionId")
        if not session_id:
            raise AcpError(f"session/new did not return sessionId: {result}")
        return str(session_id)

    def prompt(self, session_id: str, text: str, timeout: float = 60 * 60 * 4) -> dict[str, Any]:
        # ACP v1 keeps session/prompt pending until the turn finishes.  Events
        # are still processed by the reader thread while this request waits.
        return self.request("session/prompt", {
            "sessionId": session_id,
            "prompt": [{"type": "text", "text": text}],
        }, timeout=timeout)

    def cancel(self, session_id: str) -> None:
        try:
            self.request("session/cancel", {"sessionId": session_id}, timeout=10)
        except Exception:
            pass

    def close(self, timeout: float = 5) -> None:
        self._closed.set()
        if not self.process:
            return
        try:
            if self.process.stdin:
                self.process.stdin.close()
        except Exception:
            pass
        try:
            self.process.wait(timeout=timeout)
        except Exception:
            try:
                self.process.kill()
            except Exception:
                pass
        self.process = None

    def heartbeat_age(self) -> float:
        return time.time() - self.last_event_at

    def transcript_tail(self, limit: int = 20) -> str:
        lines = []
        for event in self.events[-limit:]:
            lines.append(json.dumps(event, ensure_ascii=False)[:1000])
        return "\n".join(lines)
