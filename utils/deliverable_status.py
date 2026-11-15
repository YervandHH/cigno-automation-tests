"""Has each deliverable in a manifest finished generating? Answered from the API, without opening the page.

    1. GET /api/research?deliverable=<id>          the record linking the deliverable to its karapp run (runId).
       API-runner cases already carry the run_id in the manifest, so they skip this lookup.
    2. GET <karapp>/workflows/executions/<runId>    the run itself: status, startedAt, completedAt, error.

The research record's own `status` stays "in_progress" after the run ends, and the deliverable's `status` stays
"draft" — only karapp's execution status says whether generation finished. The lookup in 1 needs the account that
created the deliverable (config's, or the *_OVERRIDE one).
"""

from datetime import UTC, datetime

from utils import karapp
from utils.cigno_api import CignoApi, CignoApiError

FINISHED = "finished"
RUNNING = "running"
FAILED = "failed"
NOT_STARTED = "not_started"
UNKNOWN = "unknown"

# karapp execution status -> our state; anything else is UNKNOWN (with the raw status shown)
STATE_BY_KARAPP_STATUS = {
    "completed": FINISHED,
    "running": RUNNING,
    "pending": RUNNING,
    "queued": RUNNING,
    "resumed": RUNNING,
    "failed": FAILED,
    "error": FAILED,
    "interrupted": FAILED,
    "cancelled": FAILED,
    "canceled": FAILED,
}


def deliverable_id(url: str | None) -> str | None:
    tail = (url or "").rstrip("/").rsplit("/", 1)[-1]
    return tail if len(tail) == 24 else None


def _run_id(api: CignoApi, case: dict, did: str) -> str | None:
    if case.get("run_id"):
        return case["run_id"]
    records = api.get(f"/api/research?deliverable={did}").get("research") or []
    records = [r for r in records if r.get("runId")]
    # a regenerated deliverable has one record per run — the newest is the one the page shows
    records.sort(key=lambda r: r.get("created_at") or "", reverse=True)
    return records[0]["runId"] if records else None


def _seconds_between(start: str | None, end: str | None) -> float | None:
    if not start:
        return None
    started = datetime.fromisoformat(start)
    ended = datetime.fromisoformat(end) if end else datetime.now(UTC)
    return (ended - started).total_seconds()


def check_case(api: CignoApi, case: dict) -> dict:
    result = {
        "type_label": case.get("type_label"),
        "deliverable_url": case.get("deliverable_url"),
        "state": UNKNOWN,
        "karapp_status": None,
        "run_id": None,
        "started_at": None,
        "completed_at": None,
        "seconds": None,
        "error": None,
    }
    did = deliverable_id(case.get("deliverable_url"))
    if not did:
        result["state"] = NOT_STARTED
        result["error"] = case.get("error") and case["error"].splitlines()[0]
        return result
    try:
        run_id = _run_id(api, case, did)
    except CignoApiError as e:
        result["error"] = f"research lookup failed: {e}"
        return result
    if not run_id:
        result["error"] = "no karapp run linked to this deliverable (made by another account?)"
        return result
    result["run_id"] = run_id

    detail = karapp.fetch_execution_detail(run_id)
    execution = (detail or {}).get("execution")
    if not execution:
        result["error"] = "karapp has no execution for this run" if detail else "karapp unreachable (KARAPP_API_KEY?)"
        return result
    status = execution.get("status")
    error = execution.get("error")
    result.update(
        karapp_status=status,
        state=STATE_BY_KARAPP_STATUS.get(str(status).lower(), UNKNOWN),
        started_at=execution.get("startedAt"),
        completed_at=execution.get("completedAt"),
        seconds=_seconds_between(execution.get("startedAt"), execution.get("completedAt")),
        error=(error.get("message") if isinstance(error, dict) else error) or None,
    )
    if execution.get("isAwaitingInput") and result["state"] == RUNNING:
        result["error"] = "run is waiting for input"
    return result


def check_cases(api: CignoApi, cases: list[dict]) -> list[dict]:
    return [check_case(api, case) for case in cases]
