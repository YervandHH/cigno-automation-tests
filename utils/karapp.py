"""Read-only calls to karapp, the workflow engine that runs deliverable generation: a run's timing and cost for the
report, and its execution status (utils/deliverable_status.py)."""

from datetime import datetime

import requests

from utils import config

# The per-type workflows stage and prod still run (DELIVERABLE_FLOW "typed"). Dev runs everything through the one
# custom-project workflow, whose runs fetch_execution reads by execution id instead.
WORKFLOW_ID_BY_TYPE_SLUG = {
    "ai_strategy": "6a22aeecded6fb0a42fbfcdd",
    "product_strategy": "6a1df3c80b4a5be28b45ae02",
    "data_maturity_assessment": "6a1ef964dca17eda5c6bef3f",
    "merger_acquisition": "69de2acc82195a5927ef4137",
    "business_unit_strategy": "6a317fd1c7bdd97d61d94063",
    "market_entry_strategy": "6a31618ec7bdd97d61d93c9b",
    "regulatory_change_management": "69de2e1482195a5927ef416b",
    "vendor_selection": "6a1c51af3c2276b53a1516e1",
}

PAGE_SIZE = 100
MAX_PAGES = 10


def _get(path: str, params: dict | None = None) -> dict | None:
    """None for any failure (unreachable, error status, not JSON): karapp data only enriches the report."""
    try:
        response = requests.get(
            f"{config.KARAPP_BASE_URL}{path}", headers={"X-API-Key": config.KARAPP_API_KEY}, params=params, timeout=30
        )
        return response.json() if response.ok else None
    except (requests.RequestException, ValueError):
        return None


def _timing(execution: dict) -> dict:
    started_at = execution.get("startedAt")
    completed_at = execution.get("completedAt")
    generation_seconds = None
    if started_at and completed_at:
        # fromisoformat (3.11+) takes the trailing Z and timestamps with or without fractions
        generation_seconds = (datetime.fromisoformat(completed_at) - datetime.fromisoformat(started_at)).total_seconds()
    return {"started_at": started_at, "completed_at": completed_at, "generation_seconds": generation_seconds}


def fetch_execution(run_id: str, type_slug: str | None = None) -> dict | None:
    """Start/end/duration of one karapp run. Read straight from the execution by its id — on dev every deliverable
    runs the one custom-project workflow; failing that, found in the listing of its type's workflow (stage/prod)."""
    detail = fetch_execution_detail(run_id)
    if detail and detail.get("success") and detail.get("execution"):
        return _timing(detail["execution"])

    workflow_id = WORKFLOW_ID_BY_TYPE_SLUG.get(type_slug or "")
    if not workflow_id or not config.KARAPP_API_KEY or not run_id:
        return None

    offset = 0
    for _ in range(MAX_PAGES):
        data = _get(f"/workflows/{workflow_id}/executions", {"offset": offset, "pageSize": PAGE_SIZE})
        if data is None:
            return None

        for execution in data.get("executions", []):
            if execution.get("executionId") == run_id:
                return _timing(execution)

        if not data.get("hasMore"):
            return None
        offset += PAGE_SIZE

    return None


def fetch_execution_detail(execution_id: str) -> dict | None:
    if not config.KARAPP_API_KEY or not execution_id:
        return None
    return _get(f"/workflows/executions/{execution_id}")


def total_cost(execution_id: str) -> float | None:
    detail = fetch_execution_detail(execution_id)
    if not detail or not detail.get("success"):
        return None
    steps = detail.get("execution", {}).get("stepHistory", [])
    return sum(step["totalCost"] for step in steps if step.get("totalCost") is not None)
