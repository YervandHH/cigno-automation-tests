"""The panel's HTTP routes: the page, its read-only JSON endpoints and the few POSTs that queue or control jobs.

It starts processes on this machine and has no login, so it only listens on 127.0.0.1 and rejects requests whose
Host isn't localhost (DNS rebinding) or POSTs that lack the panel's own header (cross-site posts).
"""

import json
import os
import re
import threading
import time
from datetime import UTC, datetime
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from utils.control_panel.job_builders import build_job, parse_account
from utils.control_panel.jobs import JobRunner, OptionError
from utils.control_panel.manifests import check_manifest_status, list_manifests, read_manifest
from utils.control_panel.settings import (
    ALLURE_INDEX,
    CLEANUP_SCRIPTS,
    COLLECTOR_CHECKS,
    CUSTOM_WORKFLOW_CASES,
    ENVS,
    MAX_BODY_BYTES,
    MAX_LOG_CHUNK,
    OPT_IN_CHECKS,
    PAGE_PATH,
    REPORT_NAME,
    ROOT_DIR,
    chat_tests,
    env_available,
)
from utils.deliverable_types import DELIVERABLE_TYPES

HTML = "text/html; charset=utf-8"
RESTART_RESPONSE_DELAY_SECONDS = 0.3  # let the restart's response reach the browser before the server stops

# Python loads these once at startup, so editing them does nothing until the panel restarts (the page is re-read
# from disk on every load). The panel compares their mtimes against startup to offer a restart.
SERVER_CODE = [
    ROOT_DIR / "scripts" / "control_panel.py",
    *sorted((ROOT_DIR / "utils" / "control_panel").glob("*.py")),
    ROOT_DIR / "utils" / "deliverable_types.py",
    ROOT_DIR / "utils" / "config.py",
    ROOT_DIR / "utils" / "deliverable_qa" / "common.py",
]


def _mtimes(paths: list[Path]) -> dict[Path, float]:
    return {p: p.stat().st_mtime for p in paths if p.is_file()}


STARTUP_MTIMES = _mtimes(SERVER_CODE)


def changed_server_code() -> list[str]:
    return [p.relative_to(ROOT_DIR).as_posix() for p, m in _mtimes(SERVER_CODE).items() if m != STARTUP_MTIMES.get(p)]


def panel_config() -> dict:
    """What the page builds its forms from."""
    return {
        "envs": [{"name": e, "available": env_available(e)} for e in ENVS],
        "deliverable_types": [
            {"slug": t.slug, "label": t.label, "requires_document": t.requires_document}
            for t in DELIVERABLE_TYPES.values()
        ],
        "custom_workflow_cases": [{"key": k, "label": label} for k, label in CUSTOM_WORKFLOW_CASES],
        "chat_tests": [{"name": t, "label": t.removeprefix("test_").replace("_", " ")} for t in chat_tests()],
        "checks": [{"key": k, "label": label, "default": k not in OPT_IN_CHECKS} for k, label in COLLECTOR_CHECKS],
        "cleanup_targets": [{"key": k, "label": k.replace("_", " ")} for k in CLEANUP_SCRIPTS],
    }


def list_reports() -> list[dict]:
    """The collector's test-overview-*.html reports in the repo root, newest first."""
    reports = []
    for path in ROOT_DIR.glob("test-overview-*.html"):
        match = REPORT_NAME.match(path.name)
        if not match:
            continue
        stat = path.stat()
        reports.append(
            {
                "name": path.name,
                "date": match.group(1),
                "env": match.group(2),
                "modified_at": datetime.fromtimestamp(stat.st_mtime, UTC).isoformat(timespec="seconds"),
                "size": stat.st_size,
            }
        )
    return sorted(reports, key=lambda r: r["modified_at"], reverse=True)


def _whole_utf8(chunk: bytes) -> bytes:
    """Drop a trailing, incomplete multi-byte UTF-8 sequence — it's read again, whole, with the next chunk."""
    for back in range(1, min(4, len(chunk)) + 1):
        byte = chunk[-back]
        if byte & 0xC0 != 0x80:  # found the sequence's lead byte (or plain ASCII)
            length = 1 if byte < 0x80 else 2 if byte >> 5 == 0b110 else 3 if byte >> 4 == 0b1110 else 4
            return chunk if back >= length else chunk[:-back]
    return chunk


def _query_param(query: dict, key: str, default: str | None = None) -> str | None:
    return (query.get(key) or [default])[0]


class Handler(BaseHTTPRequestHandler):
    runner: JobRunner
    port: int
    server_version = "CignoQAControlPanel/1"

    def log_message(self, fmt, *args):  # keep the terminal quiet — the panel polls every couple of seconds
        pass

    def _host_ok(self) -> bool:
        host = (self.headers.get("Host") or "").lower()
        return host in {f"127.0.0.1:{self.port}", f"localhost:{self.port}"}

    def _send(self, body: bytes, content_type: str, status: HTTPStatus = HTTPStatus.OK) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _send_json(self, payload, status: HTTPStatus = HTTPStatus.OK) -> None:
        self._send(json.dumps(payload).encode(), "application/json", status)

    def _send_html(self, path: Path) -> None:
        self._send(path.read_bytes(), HTML)

    def _error(self, status: HTTPStatus, message: str) -> None:
        self._send_json({"error": message}, status)

    # ------------------------------------------------------------------------------ GET
    def do_GET(self):
        if not self._host_ok():
            return self._error(HTTPStatus.FORBIDDEN, "bad host")
        url = urlparse(self.path)
        query = parse_qs(url.query)
        path = url.path

        if path == "/":
            return self._send_html(PAGE_PATH)
        if path == "/api/config":
            return self._send_json(panel_config())
        if path == "/api/jobs":
            return self._send_json(
                {
                    "jobs": self.runner.snapshot(),
                    "panel": {
                        "changed": changed_server_code(),
                        "page_version": PAGE_PATH.stat().st_mtime,
                        "busy": self.runner.busy(),
                    },
                }
            )
        if match := re.fullmatch(r"/api/jobs/([\w-]+)/log", path):
            return self._send_log(match.group(1), _query_param(query, "offset", "0"))
        if path == "/api/reports":
            return self._send_json({"reports": list_reports(), "allure": ALLURE_INDEX.is_file()})
        if path in ("/api/manifest", "/api/manifest/status", "/api/manifests"):
            env = _query_param(query, "env", "dev")
            if env not in ENVS:
                return self._error(HTTPStatus.BAD_REQUEST, "bad env")
            if path == "/api/manifests":
                return self._send_json({"manifests": list_manifests(env)})
            read = read_manifest if path == "/api/manifest" else check_manifest_status
            return self._send_json(read(env, _query_param(query, "name")))
        if match := re.fullmatch(r"/reports/([\w.-]+)", path):
            name = match.group(1)
            report = ROOT_DIR / name
            if not REPORT_NAME.match(name) or not report.is_file():
                return self._error(HTTPStatus.NOT_FOUND, "no such report")
            return self._send_html(report)
        if path == "/allure":
            if not ALLURE_INDEX.is_file():
                return self._error(HTTPStatus.NOT_FOUND, "no allure report yet")
            return self._send_html(ALLURE_INDEX)
        return self._error(HTTPStatus.NOT_FOUND, "not found")

    def _send_log(self, job_id: str, raw_offset: str) -> None:
        """The job's log from byte `raw_offset` on, at most MAX_LOG_CHUNK at a time — the page polls for the rest."""
        job = self.runner.get(job_id)
        if not job:
            return self._error(HTTPStatus.NOT_FOUND, "no such job")
        if not raw_offset.isdigit():
            return self._error(HTTPStatus.BAD_REQUEST, "bad offset")
        offset, chunk, size = int(raw_offset), b"", 0
        if job.log_path.is_file():
            with job.log_path.open("rb") as f:
                size = f.seek(0, os.SEEK_END)
                offset = min(offset, size)
                f.seek(offset)
                chunk = _whole_utf8(f.read(MAX_LOG_CHUNK))
        # advance by the bytes actually consumed — not by the re-encoded text, which drifts on any replacement character
        text = chunk.decode("utf-8", errors="replace")
        return self._send_json({"text": text, "offset": offset + len(chunk), "size": size, "status": job.status})

    # ------------------------------------------------------------------------------ POST
    def do_POST(self):
        if not self._host_ok():
            return self._error(HTTPStatus.FORBIDDEN, "bad host")
        if self.headers.get("X-Control-Panel") != "1":
            return self._error(HTTPStatus.FORBIDDEN, "missing panel header")
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return self._error(HTTPStatus.BAD_REQUEST, "bad Content-Length")
        if not 0 <= length <= MAX_BODY_BYTES:
            return self._error(HTTPStatus.BAD_REQUEST, "body too large")
        try:
            body = json.loads(self.rfile.read(length) or b"{}") if length else {}
        except (json.JSONDecodeError, UnicodeDecodeError):
            return self._error(HTTPStatus.BAD_REQUEST, "invalid JSON")
        if not isinstance(body, dict):
            return self._error(HTTPStatus.BAD_REQUEST, "expected a JSON object")

        path = urlparse(self.path).path
        if path == "/api/jobs":
            return self._submit_job(body)
        if path == "/api/restart":
            if not self.runner.begin_restart():
                return self._error(HTTPStatus.CONFLICT, "a job is running or queued — restart once it finishes")
            self._send_json({"ok": True})
            threading.Thread(target=_restart, args=(self.server,), daemon=True).start()
            return None
        if match := re.fullmatch(r"/api/jobs/([\w-]+)/(cancel|skip-wait)", path):
            job_id, action = match.groups()
            ok = self.runner.cancel(job_id) if action == "cancel" else self.runner.skip_wait(job_id)
            return self._send_json({"ok": ok}, HTTPStatus.OK if ok else HTTPStatus.CONFLICT)
        return self._error(HTTPStatus.NOT_FOUND, "not found")

    def _submit_job(self, body: dict) -> None:
        try:
            email, password = parse_account(body.get("account")) or (None, None)
            job = build_job(body.get("kind"), body.get("env"), body.get("options") or {}, email)
        except (OptionError, ValueError, TypeError) as e:  # ValueError/TypeError: e.g. int() of a bad number
            return self._error(HTTPStatus.BAD_REQUEST, str(e))
        try:
            return self._send_json(self.runner.submit(job, password).to_dict(), HTTPStatus.CREATED)
        except OptionError as e:  # the panel is restarting
            return self._error(HTTPStatus.CONFLICT, str(e))


_restart_requested = threading.Event()


def _restart(server: ThreadingHTTPServer) -> None:
    """Stop serving so serve() returns and the entry point can re-exec the panel."""
    time.sleep(RESTART_RESPONSE_DELAY_SECONDS)
    _restart_requested.set()
    server.shutdown()


def serve(port: int) -> bool:
    """Serve until Ctrl+C or a restart from the page; True if the page asked for a restart."""
    Handler.runner = JobRunner()
    Handler.port = port
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    print(
        f"Cigno QA control panel on http://127.0.0.1:{port} — Ctrl+C to stop (a running job is stopped too)", flush=True
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        Handler.runner.stop_running_process()
        server.server_close()
    return _restart_requested.is_set()
