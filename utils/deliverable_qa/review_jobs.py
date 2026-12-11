"""The claude-backed reviews deferred until every deliverable has been visited, and the thread pool that runs them."""

import sys
import time
from collections import Counter
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import dataclass
from pathlib import Path

from utils import client_facts, config, content_coherence
from utils.deliverable_qa.common import PER_SECTION_CHECK_KEYS, format_duration, log
from utils.deliverable_qa.visual_review import (
    ReviewUnavailable,
    review_content_layout_match,
    review_layout_screenshot,
    review_slide_design,
)

# run_claude() is a blocking subprocess call (dominant cost of this script's run) but does no
# Playwright/browser work, so these jobs are safe to fan out across threads once every section's
# screenshot/text has already been captured by the single sequential Playwright pass.
REVIEW_WORKERS = 8


@dataclass
class ReviewJob:
    """A deferred run_claude() review, with all Playwright-sourced inputs already captured so it
    can execute from a worker thread with no further interaction with the page/section."""

    kind: str  # "visual", "slide_design", "content_layout_match", "section_coherence", "deliverable_coherence", "client_facts", "brief_fidelity"
    checks: dict  # the owning case's checks dict — mutated in place once the review completes
    tag: str
    screenshot_path: Path | None = None
    title: str = ""
    subtitle: str = ""  # content_layout_match only
    source_titles: list[str] | None = None  # content_layout_match only
    content_text: str = ""
    layout_text: str = ""
    sections: list[content_coherence.SectionText] | None = None  # deliverable_coherence / client_facts only
    client: str = ""  # client_facts only
    brief: str = ""  # brief_fidelity only
    scope: dict | None = None  # brief_fidelity only


# How often a long review pass logs that it is still running.
HEARTBEAT_SECONDS = 60
# Web-searching client-facts refreshes run side by side, a few at a time.
CLIENT_FACTS_REFRESH_WORKERS = 3


def _run_review_job(job: ReviewJob) -> list[tuple[str, tuple]]:
    """Runs in the review pool; returns [(checks key, issue entry)] instead of appending, so results land in the
    same order every run regardless of which claude call finishes first."""
    try:
        if job.kind == "visual":
            issue = review_layout_screenshot(job.screenshot_path.relative_to(config.ROOT_DIR))
            return [("layout", (job.tag, f"Visual review: {issue}", job.screenshot_path))] if issue else []
        if job.kind == "slide_design":
            issue = review_slide_design(job.screenshot_path.relative_to(config.ROOT_DIR), job.tag)
            return [("slide_design", (job.tag, f"Slide design review: {issue}", job.screenshot_path))] if issue else []
        if job.kind == "section_coherence":
            issues = content_coherence.review_section(job.tag, job.title, job.content_text, job.layout_text)
            return [("section_coherence", (job.tag, issue, job.screenshot_path)) for issue in issues]
        if job.kind == "deliverable_coherence":
            issues = content_coherence.review_deliverable(job.sections or [])
            return [("deliverable_coherence", (job.tag, issue, None)) for issue in issues]
        if job.kind == "brief_fidelity":
            issues = content_coherence.review_brief(job.brief, job.scope or {}, job.sections or [])
            return [("brief_fidelity", (job.tag, issue, None)) for issue in issues]
        if job.kind == "client_facts":
            issues = client_facts.review(job.client, job.sections or [])
            return [("client_facts", (job.tag, issue, None)) for issue in issues]
        issue = review_content_layout_match(
            job.title, job.subtitle, job.content_text, job.source_titles or [], job.layout_text
        )
        return [("content_layout_match", (job.tag, issue, job.screenshot_path))] if issue else []
    except (ReviewUnavailable, content_coherence.CoherenceUnavailable, client_facts.ClientFactsUnavailable) as e:
        return [("infra_errors", (job.tag, str(e)))]
    except Exception as e:
        print(f"{job.tag}: {job.kind} review failed — {type(e).__name__}: {e}", file=sys.stderr)
        return [("infra_errors", (job.tag, f"{job.kind} review failed: {type(e).__name__}: {e}"))]


def run_review_jobs(jobs: list[ReviewJob]) -> None:
    if not jobs:
        return
    workers = min(REVIEW_WORKERS, len(jobs))
    kinds = ", ".join(f"{count} {kind}" for kind, count in sorted(Counter(j.kind for j in jobs).items()))
    log(f"Review: {len(jobs)} job(s) ({kinds}) on {workers} worker(s)")
    started = time.monotonic()
    results: list[list[tuple[str, tuple]] | None] = [None] * len(jobs)  # by input index: same order every run
    with ThreadPoolExecutor(max_workers=workers) as executor:
        pending = {executor.submit(_run_review_job, job): (i, job, time.monotonic()) for i, job in enumerate(jobs)}
        done_count = 0
        while pending:
            done, _ = wait(pending, timeout=HEARTBEAT_SECONDS, return_when=FIRST_COMPLETED)
            if not done:
                log(
                    f"Review: still running — {done_count}/{len(jobs)} done, {len(pending)} left, "
                    f"{format_duration(time.monotonic() - started)} elapsed"
                )
                continue
            for future in done:
                i, job, job_started = pending.pop(future)
                results[i] = future.result()  # _run_review_job catches its own errors
                done_count += 1
                issues = len(results[i])
                log(
                    f"Review [{done_count}/{len(jobs)}] {job.tag} {job.kind} — "
                    f"{issues} issue(s), {format_duration(time.monotonic() - job_started)}"
                )
    log(f"Review: finished in {format_duration(time.monotonic() - started)}")
    for job, result in zip(jobs, results, strict=True):
        for key, entry in result:
            job.checks[key].append(entry)


def refresh_stale_client_facts(jobs: list[ReviewJob]) -> None:
    """Re-research (with web search) the facts file of every client this run's Client Facts jobs need, when it is
    missing or older than client_facts.MAX_AGE_DAYS. A failed refresh keeps the old file; with no file at all, that
    client's jobs report an infra error instead of a silent pass."""
    clients = sorted({j.client for j in jobs if j.kind == "client_facts"})
    stale = [c for c in clients if client_facts.is_stale(client_facts.load(c))]
    if not stale:
        return
    log(f"Client facts: researching {len(stale)} stale or missing file(s) with web search — {', '.join(stale)}")

    def refresh(client: str) -> str | None:
        try:
            client_facts.refresh(client)
        except client_facts.ClientFactsUnavailable as e:
            return str(e)
        return None

    with ThreadPoolExecutor(max_workers=min(CLIENT_FACTS_REFRESH_WORKERS, len(stale))) as executor:
        errors = dict(zip(stale, executor.map(refresh, stale), strict=True))
    for client, error in errors.items():
        if error:
            print(error, file=sys.stderr)
        if client_facts.load(client) is None:
            for job in [j for j in jobs if j.kind == "client_facts" and j.client == client]:
                job.checks["infra_errors"].append((job.tag, error or client_facts.RESEARCH_FAILED_ERROR))
                jobs.remove(job)


def discard_stale_all_pass_screenshots(cases: list[dict]) -> None:
    """A case's "all clear" full-page screenshot is captured speculatively in check_sections(),
    before its deferred visual-review/content-layout-match jobs have run. Call this once those
    jobs have completed to drop the screenshot for any case a deferred job turned out to flag —
    otherwise the appendix shows both the real issues and a stale "no issues found" screenshot."""
    for case in cases:
        checks = case.get("checks")
        if checks and checks.get("all_pass_screenshot") and any(checks[key] for key in PER_SECTION_CHECK_KEYS):
            checks["all_pass_screenshot"] = None
