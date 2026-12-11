"""One visit to a generated deliverable: wait for it to finish, run its checks, and gather its run metadata and
document grounding."""

import contextlib
import time
from datetime import UTC, datetime
from pathlib import Path

from utils import config, grounding, karapp
from utils.deliverable_qa.checks import check_sections
from utils.deliverable_qa.common import MAX_WAIT_SECONDS, POLL_SECONDS, new_checks
from utils.deliverable_qa.review_jobs import ReviewJob
from utils.deliverable_qa.screenshots import settle_before_screenshot

# How long a deliverable's page gets to show its sections (or its generating state) before the checks start anyway.
PAGE_LOAD_TIMEOUT_MS = 60_000
# How long the Document view gets to show its sections after switching to it.
DOCUMENT_VIEW_TIMEOUT_MS = 15_000


def collect_checks(
    page, deliverable_url: str, jobs: list[ReviewJob], case_info: dict | None = None
) -> tuple[str, dict]:
    page.goto(deliverable_url)
    with contextlib.suppress(Exception):
        page.wait_for_selector(".storyline-section, button:has-text('Cancel generation')", timeout=PAGE_LOAD_TIMEOUT_MS)
    settle_before_screenshot(page)

    deadline = time.monotonic() + MAX_WAIT_SECONDS
    while time.monotonic() < deadline:
        if not page.get_by_role("button", name="Cancel generation").is_visible():
            _require_document(page, deliverable_url)
            return "completed", check_sections(page, jobs, case_info)
        page.wait_for_timeout(POLL_SECONDS * 1000)

    return "still_generating", new_checks()


class GenerationFailed(Exception):
    """Generation ended without a document: the page has no sections to check."""


def _require_document(page, deliverable_url: str) -> None:
    # A deliverable whose run failed opens on the Brief view with a "Generate document" button and no sections
    # (dev 2026-11-15: karapp "Multi-instance execution failed") — checking it would grade an empty page as clean.
    # A finished one opens on the Document view; switch to it once in case this one didn't.
    if page.locator(".storyline-section").count():
        return
    document_view = page.get_by_role("tablist", name="Deliverable view").get_by_role("tab", name="Document")
    if document_view.count():
        document_view.first.click()
        with contextlib.suppress(Exception):
            page.wait_for_selector(".storyline-section", timeout=DOCUMENT_VIEW_TIMEOUT_MS)
    if page.locator(".storyline-section").count():
        return
    from utils.cigno_api import CignoApi
    from utils.deliverable_status import check_case

    reason = None
    with contextlib.suppress(Exception):
        result = check_case(CignoApi(page.request), {"deliverable_url": deliverable_url})
        reason = f"run {result['karapp_status']}: {result['error']}" if result["error"] else result["karapp_status"]
    raise GenerationFailed(f"Generation produced no document (no sections){f' — {reason}' if reason else ''}")


def collect_grounding(page, document_path: str) -> dict:
    from pages.deliverable_page import DeliverablePage

    parts = []
    for index, section in enumerate(DeliverablePage(page).sections(), start=1):
        try:
            section.expand()
            text = section.content_text()
            if text:
                parts.append(f"## {section.tag} — {section.title}\n{text}")
        except Exception:
            parts.append(f"## Section {index}\n(content unavailable — this section's DOM did not settle in time)")
    deliverable_text = "\n\n".join(parts)

    result = grounding.assess_grounding(Path(document_path), deliverable_text)
    return {
        "passed": result.passed,
        "used": result.used,
        "not_used": result.not_used,
        "notes": result.notes,
        "error": result.error,
    }


def collect_run_metadata(page, deliverable_url: str, type_slug: str) -> dict:
    empty = {
        "run_id": None,
        "generation_seconds": None,
        "generation_cost": None,
        "created_at": None,
        "updated_at": None,
    }
    deliverable_id = deliverable_url.rstrip("/").rsplit("/", 1)[-1]
    if not deliverable_id:
        return empty
    try:
        response = page.request.get(f"{config.BASE_URL}/api/deliverables/{deliverable_id}")
        if not response.ok:
            return empty
        data = response.json()["data"]
        created_at = data.get("created_at")
        updated_at = data.get("updated_at")
        run_id = data["version_stamp"]["runId"]

        karapp_execution = karapp.fetch_execution(run_id, type_slug)
        generation_seconds = karapp_execution["generation_seconds"] if karapp_execution else None
        generation_cost = karapp.total_cost(run_id)

        return {
            "run_id": run_id,
            "generation_seconds": generation_seconds,
            "generation_cost": generation_cost,
            "created_at": created_at,
            "updated_at": updated_at,
        }
    except Exception:
        return empty


def collect_generation_elapsed(page, case: dict, type_slug: str) -> float | None:
    """How long a still-generating deliverable has been generating so far: karapp's execution
    start when it can be found, else the deliverable's created_at."""
    started_at = None
    with contextlib.suppress(Exception):
        execution = karapp.fetch_execution(case.get("run_id"), type_slug)
        started_at = execution and execution.get("started_at")
    if not started_at:
        deliverable_id = case["deliverable_url"].rstrip("/").rsplit("/", 1)[-1]
        with contextlib.suppress(Exception):
            response = page.request.get(f"{config.BASE_URL}/api/deliverables/{deliverable_id}")
            if response.ok:
                started_at = response.json()["data"].get("created_at")
    if not started_at:
        return None
    try:
        started = datetime.fromisoformat(started_at)
    except ValueError:
        return None
    if started.tzinfo is None:
        started = started.replace(tzinfo=UTC)
    return (datetime.now(UTC) - started).total_seconds()
