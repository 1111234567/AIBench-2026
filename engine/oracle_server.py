"""Authoritative Hardened Black-Box Oracle HTTP Server for AIBench-2026 Apex v10.0 (APEX-E1)."""

from __future__ import annotations

import argparse
import errno
import hmac
import io
import json
import os
import socket
import sys
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable

from engine.apex.oracle_explore import APEX_EXPLORE_MODULES, ApexExploreOracleManager
from engine.sandbox_win32 import protect_path_no_read_up
from engine.security import sign_log_payload, verify_signed_log

MAX_POST_BODY_BYTES = 2 * 1024 * 1024
SOCKET_TIMEOUT_SEC = 15.0
TOTAL_REQUEST_DEADLINE_SEC = 15.0
MAX_CONCURRENT_REQUESTS = 32

_BENIGN_DISCONNECT_ERRNOS = frozenset(
    e
    for e in (
        getattr(errno, "EPIPE", None),
        getattr(errno, "ECONNRESET", None),
        getattr(errno, "ECONNABORTED", None),
        getattr(errno, "EBADF", None),
        getattr(errno, "ENOTCONN", None),
        getattr(errno, "ETIMEDOUT", None),
    )
    if e is not None
)
_BENIGN_DISCONNECT_WINERRORS = frozenset({10038, 10053, 10054, 10058, 10060})


def _is_benign_disconnect(exc: BaseException | None) -> bool:
    if exc is None:
        return False
    if isinstance(exc, (TimeoutError, socket.timeout, ConnectionError)):
        return True
    if isinstance(exc, OSError):
        if getattr(exc, "winerror", None) in _BENIGN_DISCONNECT_WINERRORS:
            return True
        if exc.errno in _BENIGN_DISCONNECT_ERRNOS:
            return True
    return False


class _DeadlineSocketIO(io.RawIOBase):
    """Raw socket reader enforcing a wall-clock deadline across all reads of one HTTP request."""

    def __init__(self, sock: Any, deadline_getter: Callable[[], float]) -> None:
        self._sock = sock
        self._deadline_getter = deadline_getter

    def readable(self) -> bool:
        return True

    def readinto(self, b: Any) -> int:
        while True:
            rem = self._deadline_getter() - time.monotonic()
            if rem <= 0.0:
                raise TimeoutError("Total request deadline exceeded")
            self._sock.settimeout(min(SOCKET_TIMEOUT_SEC, max(0.001, rem)))
            try:
                return int(self._sock.recv_into(b))
            except InterruptedError:
                continue


class _DeadlineSocketWriter(io.BufferedIOBase):
    """Unbuffered socket writer enforcing the per-request wall-clock deadline."""

    def __init__(self, sock: Any, deadline_getter: Callable[[], float]) -> None:
        self._sock = sock
        self._deadline_getter = deadline_getter

    def writable(self) -> bool:
        return True

    def write(self, b: Any) -> int:
        view = memoryview(b)
        rem = self._deadline_getter() - time.monotonic()
        if rem <= 0.0:
            raise TimeoutError("Total request deadline exceeded")
        self._sock.settimeout(min(SOCKET_TIMEOUT_SEC, max(0.05, rem)))
        self._sock.sendall(view)
        return len(view)


class _HardenedRequestHandler(BaseHTTPRequestHandler):
    """BaseHTTPRequestHandler enforcing a total per-request deadline and silent disconnect handling."""

    timeout = SOCKET_TIMEOUT_SEC

    def setup(self) -> None:
        self.connection = self.request
        deadline_sec = float(getattr(self.server, "total_request_deadline_sec", TOTAL_REQUEST_DEADLINE_SEC))
        self._req_deadline = time.monotonic() + deadline_sec
        try:
            self.connection.settimeout(min(SOCKET_TIMEOUT_SEC, max(0.05, deadline_sec)))
        except Exception:
            pass
        if self.disable_nagle_algorithm:
            try:
                self.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, True)
            except Exception:
                pass
        self.rfile = io.BufferedReader(
            _DeadlineSocketIO(self.connection, lambda: self._req_deadline),
            buffer_size=8192,
        )
        self.wfile = _DeadlineSocketWriter(self.connection, lambda: self._req_deadline)

    def handle_one_request(self) -> None:
        deadline_sec = float(getattr(self.server, "total_request_deadline_sec", TOTAL_REQUEST_DEADLINE_SEC))
        self._req_deadline = time.monotonic() + deadline_sec
        try:
            super().handle_one_request()
        except Exception as exc:
            if _is_benign_disconnect(exc):
                self.close_connection = True
                return
            raise


class _HardenedHTTPServer(ThreadingHTTPServer):
    """ThreadingHTTPServer hardened against Slowloris, stalled clients, and shutdown deadlocks."""

    daemon_threads = True
    block_on_close = False
    allow_reuse_address = True
    request_queue_size = 64
    max_concurrent_requests = MAX_CONCURRENT_REQUESTS
    total_request_deadline_sec = TOTAL_REQUEST_DEADLINE_SEC

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        self._serving = False
        self._shutdown_requested = False
        max_conc = int(kwargs.pop("max_concurrent_requests", self.max_concurrent_requests))
        deadline = float(kwargs.pop("total_request_deadline_sec", self.total_request_deadline_sec))
        self.max_concurrent_requests = max(1, max_conc)
        self.total_request_deadline_sec = max(0.05, deadline)
        self._conn_sem = threading.BoundedSemaphore(self.max_concurrent_requests)
        self.rejected_requests = 0
        super().__init__(*args, **kwargs)

    def serve_forever(self, poll_interval: float = 0.05) -> None:
        if self._shutdown_requested:
            return
        self._serving = True
        try:
            super().serve_forever(poll_interval=poll_interval)
        finally:
            self._serving = False

    def shutdown(self) -> None:
        self._shutdown_requested = True
        if not self._serving:
            return
        super().shutdown()

    def process_request(self, request: Any, client_address: Any) -> None:
        if self._shutdown_requested:
            self.shutdown_request(request)
            return
        if not self._conn_sem.acquire(blocking=False):
            self.rejected_requests += 1
            body = b'{"ok":false,"error":"Server concurrency limit exceeded"}'
            resp = (
                b"HTTP/1.1 503 Service Unavailable\r\n"
                b"Content-Type: application/json\r\n"
                b"Connection: close\r\n"
                + f"Content-Length: {len(body)}\r\n\r\n".encode("ascii")
                + body
            )
            try:
                request.settimeout(0.25)
                request.sendall(resp)
            except Exception:
                pass
            finally:
                self.shutdown_request(request)
            return
        try:
            t = threading.Thread(
                target=self._process_request_thread_guarded,
                args=(request, client_address),
                daemon=self.daemon_threads,
            )
            t.start()
        except Exception:
            self._conn_sem.release()
            self.shutdown_request(request)
            raise

    def _process_request_thread_guarded(self, request: Any, client_address: Any) -> None:
        try:
            self.process_request_thread(request, client_address)
        finally:
            self._conn_sem.release()

    def process_request_thread(self, request: Any, client_address: Any) -> None:
        try:
            request.settimeout(min(SOCKET_TIMEOUT_SEC, self.total_request_deadline_sec))
        except Exception:
            pass
        super().process_request_thread(request, client_address)

    def handle_error(self, request: Any, client_address: Any) -> None:
        _, exc, _ = sys.exc_info()
        if _is_benign_disconnect(exc):
            return
        super().handle_error(request, client_address)


def start_server_thread(
    srv: ThreadingHTTPServer,
    poll_interval: float = 0.05,
    name: str | None = None,
) -> threading.Thread:
    """Start an HTTP server on a daemon thread with responsive shutdown polling."""
    th = threading.Thread(
        target=srv.serve_forever,
        kwargs={"poll_interval": max(0.01, float(poll_interval))},
        name=name,
        daemon=True,
    )
    th.start()
    return th


def shutdown_fast(
    srv: ThreadingHTTPServer | None,
    thread: threading.Thread | None = None,
    timeout: float = 2.0,
) -> None:
    """Shut down and close an HTTP server cleanly without stalling on lingering sockets."""
    if srv is not None:
        try:
            srv.shutdown()
        except Exception:
            pass
        try:
            srv.server_close()
        except Exception:
            pass
    if thread is not None and thread.is_alive():
        try:
            thread.join(timeout=timeout)
        except Exception:
            pass


class OracleState:
    """Authoritative Apex v10.0 live-oracle state with atomic HMAC persistence & NRNWNX SACL."""

    def __init__(self, full_secret: dict[str, Any], state_log_path: Path) -> None:
        self.lock = threading.Lock()
        self.run_id = str(full_secret.get("run_id", ""))
        self.hmac_key = str(full_secret.get("log_hmac_key", ""))
        self.oracle_token = str(full_secret.get("oracle_token", ""))
        self.state_log_path = state_log_path
        self.state_log_path.parent.mkdir(parents=True, exist_ok=True)
        protect_path_no_read_up(self.state_log_path.parent, strict=False)

        self._last_snap_bytes: bytes | None = None
        self.persist_count = 0

        apex_src = full_secret.get("APEX_ORACLE")
        if not isinstance(apex_src, dict) and isinstance(full_secret.get("APEX_ITEMS"), dict):
            apex_src = full_secret["APEX_ITEMS"]
        _amgr = ApexExploreOracleManager(apex_src if isinstance(apex_src, dict) else {})
        self.apex_mgr: ApexExploreOracleManager | None = _amgr if _amgr.secrets else None

        self._restore_from_signed_log()
        self._persist(force=True)

    def register_items(
        self,
        new_secrets: dict[str, Any] | None = None,
    ) -> None:
        """Hot-register newly selected Apex v10.0 oracle items onto a live OracleState."""
        if not isinstance(new_secrets, dict):
            return
        with self.lock:
            apex_in: dict[str, Any] = {}
            if isinstance(new_secrets.get("APEX_ORACLE"), dict):
                apex_in.update(new_secrets["APEX_ORACLE"])
            elif isinstance(new_secrets.get("APEX_ITEMS"), dict):
                apex_in.update(new_secrets["APEX_ITEMS"])
            else:
                apex_in.update(new_secrets)
            if not apex_in:
                return
            mutated = False
            if self.apex_mgr is None:
                _amgr = ApexExploreOracleManager(apex_in)
                if _amgr.secrets:
                    self.apex_mgr = _amgr
                    mutated = True
            else:
                before_an = len(self.apex_mgr.secrets)
                self.apex_mgr.register_items(apex_in)
                if len(self.apex_mgr.secrets) > before_an:
                    mutated = True
            if mutated:
                self._persist()

    def _restore_from_signed_log(self) -> None:
        if not (self.hmac_key and self.state_log_path.exists()):
            return
        restored, err = verify_signed_log(
            self.state_log_path, self.run_id, "oracle", self.hmac_key
        )
        if restored is None or err is not None:
            raise RuntimeError(f"Refusing to overwrite tampered oracle log: {err}")
        if self.apex_mgr is not None and isinstance(restored.get("APEX_ORACLE"), dict):
            self.apex_mgr.restore_from_log(restored["APEX_ORACLE"])

    def _build_snapshot(self) -> dict[str, Any]:
        snap: dict[str, Any] = {}
        if self.apex_mgr is not None:
            snap["APEX_ORACLE"] = self.apex_mgr.to_log_dict()
        return snap

    def _persist(self, force: bool = False) -> bool:
        snap = self._build_snapshot()
        snap_bytes = json.dumps(snap, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
        if not force and self._last_snap_bytes == snap_bytes and self.state_log_path.exists():
            return False

        self.state_log_path.parent.mkdir(parents=True, exist_ok=True)
        out_obj = (
            sign_log_payload(self.run_id, "oracle", snap, self.hmac_key)
            if self.hmac_key
            else snap
        )
        tmp_path = self.state_log_path.with_suffix(self.state_log_path.suffix + ".tmp")
        tmp_path.write_text(json.dumps(out_obj, separators=(",", ":")), encoding="utf-8")
        protect_path_no_read_up(tmp_path, strict=False)
        os.replace(tmp_path, self.state_log_path)
        self._last_snap_bytes = snap_bytes
        self.persist_count += 1
        return True

    def handle_action(self, payload: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(payload, dict):
            return {"ok": False, "error": "Payload must be a JSON object"}
        with self.lock:
            domain = payload.get("module")
            action = payload.get("action")
            if not isinstance(domain, str) or not isinstance(action, str):
                return {"ok": False, "error": f"Unsupported module/action: {domain}/{action}"}
            if self.apex_mgr is not None and domain in APEX_EXPLORE_MODULES:
                resp = self.apex_mgr.handle_action(domain, action, payload)
                self._persist()
                return resp
            return {"ok": False, "error": f"Unsupported module/action: {domain}/{action}"}


def create_oracle_server(
    secret_path: Path,
    state_log_path: Path,
    host: str = "127.0.0.1",
    port: int = 0,
    *,
    max_concurrent_requests: int = MAX_CONCURRENT_REQUESTS,
    total_request_deadline_sec: float = TOTAL_REQUEST_DEADLINE_SEC,
) -> tuple[_HardenedHTTPServer, OracleState]:
    protect_path_no_read_up(secret_path)
    raw = json.loads(secret_path.read_text(encoding="utf-8-sig"))
    state = OracleState(raw, state_log_path)

    class Handler(_HardenedRequestHandler):
        timeout = SOCKET_TIMEOUT_SEC

        def log_message(self, fmt: str, *args: Any) -> None:
            return

        def _send_json(self, status_code: int, obj: dict[str, Any]) -> None:
            body = json.dumps(obj, allow_nan=False).encode("utf-8")
            self.send_response(status_code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _check_bearer_auth(self) -> bool:
            if not state.oracle_token:
                return True
            auth_hdr = self.headers.get("Authorization", "")
            parts = auth_hdr.split(" ", 1)
            return (
                len(parts) == 2
                and parts[0].lower() == "bearer"
                and hmac.compare_digest(parts[1], state.oracle_token)
            )

        def do_GET(self) -> None:
            path = urllib.parse.urlsplit(self.path).path
            if path == "/health":
                self._send_json(200, {"ok": True})
                return
            self._send_json(404, {"ok": False, "error": "Not found"})

        def do_POST(self) -> None:
            path = urllib.parse.urlsplit(self.path).path
            if path != "/api":
                self._send_json(404, {"ok": False, "error": "Not found"})
                return

            if not self._check_bearer_auth():
                self.close_connection = True
                self._send_json(403, {"ok": False, "error": "Missing or invalid Authorization Bearer token"})
                return

            raw_len = self.headers.get("Content-Length")
            if raw_len is None:
                self._send_json(400, {"ok": False, "error": "Missing Content-Length header"})
                return
            try:
                length = int(raw_len.strip())
            except ValueError:
                self._send_json(400, {"ok": False, "error": "Invalid Content-Length header"})
                return
            if length < 0:
                self._send_json(400, {"ok": False, "error": "Negative Content-Length rejected"})
                return
            if length > MAX_POST_BODY_BYTES:
                self.close_connection = True
                self._send_json(413, {"ok": False, "error": f"Request body exceeds {MAX_POST_BODY_BYTES} byte limit"})
                return

            try:
                raw_body = self.rfile.read(length) if length > 0 else b""
                req = json.loads(raw_body.decode("utf-8"))
            except Exception:
                self._send_json(400, {"ok": False, "error": "Malformed JSON request body"})
                return

            if not isinstance(req, dict):
                self._send_json(400, {"ok": False, "error": "JSON request body must be an object"})
                return

            try:
                resp = state.handle_action(req)
            except Exception as exc:
                self._send_json(400, {"ok": False, "error": f"Invalid request payload: {exc}"})
                return

            try:
                self._send_json(200, resp)
            except ValueError as exc:
                self._send_json(400, {"ok": False, "error": f"Non-serializable response: {exc}"})

    srv = _HardenedHTTPServer(
        (host, port),
        Handler,
        max_concurrent_requests=max_concurrent_requests,
        total_request_deadline_sec=total_request_deadline_sec,
    )
    return srv, state


def run_oracle_server(secret_path: Path, state_log_path: Path, host: str, port: int) -> None:
    srv, _ = create_oracle_server(secret_path, state_log_path, host, port)
    print(f"Oracle server listening on http://{host}:{srv.server_address[1]}", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--secret", type=Path, required=True)
    parser.add_argument("--log", type=Path, required=True)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=18981)
    args = parser.parse_args()
    run_oracle_server(args.secret, args.log, args.host, args.port)
