"""The deliverable manifests: the pending one the generation runs write and the collector's archived input copies."""

import json
import os
import subprocess
from pathlib import Path

from utils.control_panel.settings import (
    ARCHIVED_MANIFEST_NAME,
    PENDING_MANIFEST,
    PYTHON,
    ROOT_DIR,
    STATUS_CHECK_TIMEOUT_SECONDS,
    STATUS_CHECKER,
    now,
)


def pending_manifest_path(env: str) -> Path:
    return ROOT_DIR / f"deliverable-manifest-{env}.json"


def _archive_dir(env: str) -> Path:
    return ROOT_DIR / f".deliverable-manifest-archive-{env}"


def _archived_names(env: str) -> list[str]:
    """Oldest first — the names are timestamps."""
    return sorted(p.name for p in _archive_dir(env).glob("*.json") if ARCHIVED_MANIFEST_NAME.match(p.name))


def archived_manifest_path(env: str, name: str) -> Path | None:
    if not isinstance(name, str) or not ARCHIVED_MANIFEST_NAME.match(name):
        return None
    path = _archive_dir(env) / name
    return path if path.is_file() else None


def _manifest_path(env: str, name: str) -> Path | None:
    return pending_manifest_path(env) if name == PENDING_MANIFEST else archived_manifest_path(env, name)


def _read_manifest_file(path: Path) -> dict | None:
    """None if the file is gone (the collector moves the pending manifest as it reads it) or isn't a manifest."""
    try:
        data = json.loads(path.read_text())
    except (json.JSONDecodeError, OSError):
        return None
    return data if isinstance(data, dict) and isinstance(data.get("cases", []), list) else None


# the page lists the manifests every 15s; archived ones never change, so they're parsed once per mtime
_summary_cache: dict[tuple[Path, float], dict] = {}


def _manifest_summary(name: str, source: str, path: Path) -> dict:
    try:
        key = (path, path.stat().st_mtime)
    except OSError:
        key = None
    if key in _summary_cache:
        return _summary_cache[key]
    data = _read_manifest_file(path) or {}
    cases = data.get("cases", [])
    summary = {
        "name": name,
        "source": source,
        "file": path.name,
        "generated_at": data.get("generated_at"),
        "cases": len(cases),
        "started": sum(1 for c in cases if c.get("status") == "started"),
        "types": [c.get("type_label") for c in cases],
    }
    if key is not None:
        _summary_cache[key] = summary
    return summary


def list_manifests(env: str) -> list[dict]:
    """The pending manifest first (if any), then archived ones newest first. Archived manifests are the
    collector's untouched input copies, so their cases are still "started" and can be collected again."""
    manifests = []
    if pending_manifest_path(env).is_file():
        manifests.append(_manifest_summary(PENDING_MANIFEST, "pending", pending_manifest_path(env)))
    for name in reversed(_archived_names(env)):
        manifests.append(_manifest_summary(name, "archived", _archive_dir(env) / name))
    return manifests


def read_manifest(env: str, name: str | None = None) -> dict:
    if name is None:
        # default view: the pending manifest, else the last one the collector took
        if pending_manifest_path(env).is_file():
            name = PENDING_MANIFEST
        elif archived := _archived_names(env):
            name = archived[-1]
        else:
            return {"source": None, "cases": []}
    path = _manifest_path(env, name)
    if path is None or not path.is_file():
        return {"source": None, "name": name, "cases": [], "error": "no such manifest"}
    source = "pending" if name == PENDING_MANIFEST else "archived"
    data = _read_manifest_file(path)
    if data is None:
        return {"source": source, "name": name, "file": path.name, "cases": [], "error": "unreadable manifest"}
    return {
        "source": source,
        "name": name,
        "file": path.name,
        "generated_at": data.get("generated_at"),
        "cases": data.get("cases", []),
    }


def check_manifest_status(env: str, name: str | None = None) -> dict:
    """Ask the API whether the manifest's deliverables have finished generating (scripts/check_deliverable_status.py).
    Run as a subprocess: utils.config reads the env when it's imported, so one panel process can't switch it. It
    uses the env file's account, so deliverables a job made under another account show as "unknown"."""
    manifest = read_manifest(env, name)
    if not manifest.get("source"):
        return {"error": manifest.get("error") or f"no manifest for {env}", "results": []}
    name = manifest["name"]
    path = _manifest_path(env, name)
    if path is None:
        return {"error": "no such manifest", "results": []}
    try:
        proc = subprocess.run(
            [PYTHON, STATUS_CHECKER, "--manifest", str(path), "--json"],
            cwd=ROOT_DIR,
            env={**os.environ, "ENV": env, "PYTHONPATH": str(ROOT_DIR)},
            capture_output=True,
            text=True,
            timeout=STATUS_CHECK_TIMEOUT_SECONDS,
        )
    except subprocess.TimeoutExpired:
        return {"error": f"status check took over {STATUS_CHECK_TIMEOUT_SECONDS}s", "results": []}
    try:
        # the checker's JSON is its last stdout line; anything before it is logging
        data = json.loads(proc.stdout.strip().splitlines()[-1])
    except (IndexError, json.JSONDecodeError):
        tail = (proc.stderr or proc.stdout).strip().splitlines()[-1:] or ["no output"]
        return {"error": f"status check failed: {tail[0][:300]}", "results": []}
    return {"name": name, "checked_at": now(), "results": data["results"]}
