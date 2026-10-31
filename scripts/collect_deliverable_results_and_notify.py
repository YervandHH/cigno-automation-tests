import contextlib
import html
import json

# import random  # only used by the Review & Apply / Section Edit pass, disabled for now
import re
import shutil
import sys
import threading
import time
import uuid
from collections import Counter
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlparse

from utils import config, content_coherence, grounding, jira, karapp, qa_report
from utils.browser_session import authenticated_page
from utils.deliverable_types import DELIVERABLE_TYPES
from utils.qa_report import BROKEN, NOT_TESTED, PARTIAL, WORKS, Item
from utils.report_doc import (
    CLAUDE_AVAILABLE,
    CLAUDE_BIN,
    consume_chat_results,
    image_to_data_uri,
    load_chat_results,
    render_case_shot_grid,
    run_claude,
    trim_whitespace,
)

TYPE_SLUG_BY_LABEL = {dt.label: dt.slug for dt in DELIVERABLE_TYPES.values()}

MANIFEST_PATH = config.ROOT_DIR / f"deliverable-manifest-{config.ENV}.json"
MANIFEST_ARCHIVE_DIR = config.ROOT_DIR / f".deliverable-manifest-archive-{config.ENV}"
EVIDENCE_ASSETS_DIR = config.ROOT_DIR / f".deliverable-doc-assets-{config.ENV}"

MAX_WAIT_SECONDS = 60
POLL_SECONDS = 5

RENDER_SETTLE_MS = 800

# run_claude() is a blocking subprocess call (dominant cost of this script's run) but does no
# Playwright/browser work, so these jobs are safe to fan out across threads once every section's
# screenshot/text has already been captured by the single sequential Playwright pass.
REVIEW_WORKERS = 8

# Deliverable revisits (Playwright-driven) are fanned out across this many independent browser
# sessions — each worker thread owns its own sync_playwright()/browser/context/page and never
# touches another worker's objects (Playwright's sync API isn't thread-safe across shared objects).
REVISIT_WORKERS = 2

VISION_SYSTEM_PROMPT = (
    "You are reviewing a screenshot of one section of an auto-generated business "
    "slide/report layout for visual defects. Report ONLY genuine visual problems: text "
    "overlapping or colliding with other text/shapes, visibly empty content boxes, text "
    "cut off or spilling outside its container, garbled or misaligned elements. Do NOT "
    "flag a long title truncated with an ellipsis (…) — that's expected, correct handling "
    "for a title that doesn't fit its box, not a defect. Do NOT flag a competitor/company "
    "logo tile showing an abbreviated name or initials instead of the full company name — "
    "logos aren't required to spell out the full name (confirmed false positives, manual "
    'review 2026-09-06). Do NOT flag a "CLIENT LOGO" (or similarly-labeled) tile for '
    "showing an empty/unfilled placeholder instead of an actual logo image — this test "
    "environment's sample clients have no real logo asset uploaded, so an empty logo "
    "placeholder is expected here, not a rendering defect (confirmed false positives across "
    "many deliverables, manual review 2026-09-09). Do NOT flag a column header that appears "
    "to overlap or sit oddly against a decorative divider/arrow shape directly beneath it — "
    "that divider is an intentional design element of the template, not a collision "
    "(confirmed false positives, manual review 2026-09-09). Do NOT flag a text/description "
    "box that has empty space or a gap above its body text before the content starts — that's "
    "normal spacing, not a rendering defect (confirmed false positive, manual review "
    "2026-09-13). Do NOT flag two chart legend entries that use visually identical or "
    "hard-to-distinguish marker styles (e.g. two series both using a plain black dot) — "
    "legend marker/color assignment isn't judged here, only genuine layout defects (confirmed "
    "false positive, manual review 2026-09-13). Do NOT flag annotation/callout boxes on a "
    "chart that sit close together or nearly touch a neighboring box without actually "
    "overlapping its text — dense-but-non-overlapping annotation placement is expected, not a "
    "collision (confirmed false positive, manual review 2026-09-13). Do NOT flag annotation/"
    "callout labels stacked directly above a bar chart as overlapping each other or sitting on "
    "top of the bars/axis — this stacked-label-above-bars layout is an intentional template "
    "pattern, not a rendering defect, even when the labels appear dense or close to the chart "
    "area (confirmed false positives, manual review 2026-09-13 and 2026-09-15; e.g. Market Entry "
    "Strategy / \"Roi\", Business Unit Strategy / \"Market In Scope\"). Do NOT flag a decorative "
    "shape or its label (e.g. a curved arc/connector) for being cut off by the section's bottom "
    "boundary — some decorative elements are intentionally allowed to extend past the visible "
    "edge (confirmed false positive, manual review 2026-09-15; AI Strategy / \"Use Case "
    "Deep-dive\"). Do NOT flag icon tiles or similar decorative elements for straddling the "
    "boundary between two adjacent colored quadrant/section boxes — icons intentionally "
    "spanning both halves is a template design choice, not a collision (confirmed false "
    "positive, manual review 2026-09-15; Product Strategy / \"Option Deep-dive\"). Ignore "
    "the surrounding app chrome (sidebar, tabs, toolbar) — only judge the slide/report "
    "content itself. Do not explain your reasoning, and do not describe things that look "
    "fine. If there are no such problems, your entire response must be just the word "
    '"OK" and nothing else — no preamble, no caveats. If there ARE problems, list each '
    "one in one short sentence and do not include the word OK anywhere in your response."
)

CHECK_ORDER = [
    ("Content Tab", "content"),
    ("Layout Tab", "layout"),
    ("Layout Geometry", "layout_geometry"),
    ("Content/Layout Match", "content_layout_match"),
    ("Placeholder Text", "placeholder"),
    ("Section Coherence", "section_coherence"),
    ("Cross-Section Coherence", "deliverable_coherence"),
    ("Confidence Grade", "confidence"),
    ("Tag/Title", "tag_title"),
    ("Subtitle", "subtitle"),
    ("Header", "header"),
    ("Review & Apply", "review_apply"),
    ("Section Edit", "section_edit"),
]
# Set from --only-checks=key1,key2 (comma-separated keys from CHECK_ORDER) so a one-off run
# can scope down to specific checks instead of the full suite. None (the default) runs everything.
ONLY_CHECKS: set[str] | None = None
# Left out unless named in --only-checks. Layout Geometry (DOM-measured text overflow/overlap + empty-chart pixel
# check) hasn't been vetted against real runs the way the other checks have, so it doesn't run by default.
# The two coherence reviews are AI judges that haven't been calibrated against hand-labelled runs yet either.
OPT_IN_CHECKS = {"layout_geometry", "section_coherence", "deliverable_coherence"}
# Set from --strict-content-layout. Off (the default), Content/Layout Match only flags a layout
# that's about a different topic than its content; on, it also flags contradicted facts,
# hallucinated claims and a changed main point/conclusion.
STRICT_CONTENT_LAYOUT = False
# Set from --skip-jira: leave the report's Jira bugs section empty instead of querying Jira.
SKIP_JIRA = False
# Set from --ad-hoc: a one-off report on hand-picked deliverables (the panel's deliverable URLs), not the daily run.
# It is compared against no history (so the daily run's open issues don't all show as "fixed"), leaves out the
# pending chat results, never stages history and gets its own file instead of overwriting the day's report.
AD_HOC = False
# Set from --appendix-only: the HTML keeps only the screenshot-evidence appendix (saved as its own -appendix file).
# Like --dry-run it never stages history or consumes the pending chat results — it isn't the day's report.
APPENDIX_ONLY = False


def _check_enabled(key: str) -> bool:
    if ONLY_CHECKS is None:
        return key not in OPT_IN_CHECKS
    return key in ONLY_CHECKS


EMPTY_CHECKS = {
    "content": [],
    "layout": [],
    "layout_geometry": [],
    "content_layout_match": [],
    "placeholder": [],
    "section_coherence": [],
    "deliverable_coherence": [],
    "confidence": [],
    "tag_title": [],
    "subtitle": [],
    "header": [],
    "review_apply": [],
    "section_edit": [],
    "all_pass_screenshot": None,
    # (tag, message) for checks the tooling couldn't run — reported apart from product issues, see infra_errors()
    "infra_errors": [],
}
HEADER_PSEUDO_TAG = "Header"
# Tag for findings about the deliverable as a whole rather than one section.
WHOLE_DELIVERABLE_PSEUDO_TAG = "Whole deliverable"


def _new_checks() -> dict:
    """A fresh checks dict — dict(EMPTY_CHECKS) would share EMPTY_CHECKS' lists between cases."""
    return {key: ([] if isinstance(value, list) else value) for key, value in EMPTY_CHECKS.items()}

# The keys check_sections() can judge "all clear" on by the time it returns — review_apply/
# section_edit aren't decided until later in main(), so they're deliberately excluded here (as
# they always were).
PER_SECTION_CHECK_KEYS = (
    "content",
    "layout",
    "layout_geometry",
    "content_layout_match",
    "placeholder",
    "section_coherence",
    "deliverable_coherence",
    "confidence",
    "tag_title",
    "subtitle",
    "header",
)


def load_manifest(path: Path | None = None) -> tuple[list[dict], Path] | None:
    if path is not None and path.resolve() != MANIFEST_PATH.resolve():
        # an explicitly chosen manifest (e.g. an archived one, to collect it again) is read where it is, not moved
        if not path.is_file():
            return None
        return json.loads(path.read_text())["cases"], path
    if not MANIFEST_PATH.is_file():
        return None
    MANIFEST_ARCHIVE_DIR.mkdir(exist_ok=True)
    archive_path = MANIFEST_ARCHIVE_DIR / f"{datetime.now(UTC):%Y-%m-%dT%H-%M-%S}.json"
    MANIFEST_PATH.rename(archive_path)
    data = json.loads(archive_path.read_text())
    return data["cases"], archive_path


def collect_checks(page, deliverable_url: str, jobs: list["ReviewJob"]) -> tuple[str, dict]:
    page.goto(deliverable_url)
    with contextlib.suppress(Exception):
        page.wait_for_selector(".storyline-section, button:has-text('Cancel generation')", timeout=60_000)
    _settle_before_screenshot(page)

    deadline = time.monotonic() + MAX_WAIT_SECONDS
    while time.monotonic() < deadline:
        if not page.get_by_role("button", name="Cancel generation").is_visible():
            return "completed", check_sections(page, jobs)
        page.wait_for_timeout(POLL_SECONDS * 1000)

    return "still_generating", _new_checks()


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


def _format_duration(seconds: float) -> str:
    total = round(seconds)
    hours, remainder = divmod(total, 3600)
    minutes, secs = divmod(remainder, 60)
    parts = []
    if hours:
        parts.append(f"{hours}h")
    if hours or minutes:
        parts.append(f"{minutes}m")
    parts.append(f"{secs:02d}s" if parts else f"{secs}s")
    return " ".join(parts)


def _format_cost(cost: float) -> str:
    return f"${cost:.2f}"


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


def _evidence_screenshot(page) -> Path | None:
    try:
        EVIDENCE_ASSETS_DIR.mkdir(exist_ok=True)
        path = EVIDENCE_ASSETS_DIR / f"{uuid.uuid4().hex}.png"
        _settle_before_screenshot(page)
        page.screenshot(path=str(path), full_page=True)
        trim_whitespace(path)
        return path
    except Exception:
        return None


def collect_review_apply_check(page, deliverable_url: str) -> tuple[str, str, Path | None] | None:
    from pages.deliverable_page import DeliverablePage

    page.goto(deliverable_url)
    with contextlib.suppress(Exception):
        page.wait_for_selector(".storyline-section, button:has-text('Cancel generation')", timeout=60_000)
    try:
        deliverable_page = DeliverablePage(page)
        deliverable_page.click_review()
        started = deliverable_page.apply_review_corrections()
    except Exception as e:
        return (HEADER_PSEUDO_TAG, f"Review & Apply check failed: {type(e).__name__}: {e}", _evidence_screenshot(page))
    if started:
        return None
    return (
        HEADER_PSEUDO_TAG,
        "Review & Apply: the apply job never visibly started within the wait budget.",
        _evidence_screenshot(page),
    )


def collect_section_edit_check(page, deliverable_url: str) -> tuple[str, str, Path | None] | None:
    from pages.deliverable_page import DeliverablePage

    page.goto(deliverable_url)
    with contextlib.suppress(Exception):
        page.wait_for_selector(".storyline-section, button:has-text('Cancel generation')", timeout=60_000)
    try:
        sections = DeliverablePage(page).sections()
        if not sections:
            return (HEADER_PSEUDO_TAG, "Section Edit: deliverable has no sections to edit.", _evidence_screenshot(page))
        started = sections[0].request_update("Remove one bullet point from the section.")
    except Exception as e:
        return (HEADER_PSEUDO_TAG, f"Section Edit check failed: {type(e).__name__}: {e}", _evidence_screenshot(page))
    if started:
        return None
    return (
        HEADER_PSEUDO_TAG,
        "Section Edit: the section update never visibly started.",
        _evidence_screenshot(page),
    )


def _dedupe_issues(issues: list[str]) -> list[str]:
    from collections import Counter

    counts = Counter(issues)
    return [f"{text} (×{n})" if n > 1 else text for text, n in counts.items()]


@dataclass
class ReviewJob:
    """A deferred run_claude() review, with all Playwright-sourced inputs already captured so it
    can execute from a worker thread with no further interaction with the page/section."""

    kind: str  # "visual", "content_layout_match", "section_coherence" or "deliverable_coherence"
    checks: dict  # the owning case's checks dict — mutated in place once the review completes
    tag: str
    screenshot_path: Path | None = None
    title: str = ""
    subtitle: str = ""  # content_layout_match only
    source_titles: list[str] | None = None  # content_layout_match only
    content_text: str = ""
    layout_text: str = ""
    sections: list[content_coherence.SectionText] | None = None  # deliverable_coherence only


HEARTBEAT_SECONDS = 60
_log_lock = threading.Lock()


def _log(message: str) -> None:
    """Timestamped progress line, flushed at once; the lock keeps concurrent workers' lines whole."""
    with _log_lock:
        print(f"[{datetime.now():%H:%M:%S}] {message}", flush=True)


def _run_review_job(job: ReviewJob) -> list[tuple[str, tuple]]:
    """Runs in the review pool; returns [(checks key, issue entry)] instead of appending, so results land in the
    same order every run regardless of which claude call finishes first."""
    try:
        if job.kind == "visual":
            issue = review_layout_screenshot(job.screenshot_path.relative_to(config.ROOT_DIR))
            return [("layout", (job.tag, f"Visual review: {issue}", job.screenshot_path))] if issue else []
        if job.kind == "section_coherence":
            issues = content_coherence.review_section(job.tag, job.title, job.content_text, job.layout_text)
            return [("section_coherence", (job.tag, issue, job.screenshot_path)) for issue in issues]
        if job.kind == "deliverable_coherence":
            issues = content_coherence.review_deliverable(job.sections or [])
            return [("deliverable_coherence", (job.tag, issue, None)) for issue in issues]
        issue = review_content_layout_match(
            job.title, job.subtitle, job.content_text, job.source_titles or [], job.layout_text
        )
        return [("content_layout_match", (job.tag, issue, job.screenshot_path))] if issue else []
    except (ReviewUnavailable, content_coherence.CoherenceUnavailable) as e:
        return [("infra_errors", (job.tag, str(e)))]
    except Exception as e:
        print(f"{job.tag}: {job.kind} review failed — {type(e).__name__}: {e}", file=sys.stderr)
        return [("infra_errors", (job.tag, f"{job.kind} review failed: {type(e).__name__}: {e}"))]


def run_review_jobs(jobs: list[ReviewJob]) -> None:
    if not jobs:
        return
    workers = min(REVIEW_WORKERS, len(jobs))
    kinds = ", ".join(f"{count} {kind}" for kind, count in sorted(Counter(j.kind for j in jobs).items()))
    _log(f"Review: {len(jobs)} job(s) ({kinds}) on {workers} worker(s)")
    started = time.monotonic()
    results: list[list[tuple[str, tuple]] | None] = [None] * len(jobs)  # by input index: same order every run
    with ThreadPoolExecutor(max_workers=workers) as executor:
        pending = {executor.submit(_run_review_job, job): (i, job, time.monotonic()) for i, job in enumerate(jobs)}
        done_count = 0
        while pending:
            done, _ = wait(pending, timeout=HEARTBEAT_SECONDS, return_when=FIRST_COMPLETED)
            if not done:
                _log(
                    f"Review: still running — {done_count}/{len(jobs)} done, {len(pending)} left, "
                    f"{_format_duration(time.monotonic() - started)} elapsed"
                )
                continue
            for future in done:
                i, job, job_started = pending.pop(future)
                results[i] = future.result()  # _run_review_job catches its own errors
                done_count += 1
                issues = len(results[i])
                _log(
                    f"Review [{done_count}/{len(jobs)}] {job.tag} {job.kind} — "
                    f"{issues} issue(s), {_format_duration(time.monotonic() - job_started)}"
                )
    _log(f"Review: finished in {_format_duration(time.monotonic() - started)}")
    for job, result in zip(jobs, results, strict=True):
        for key, entry in result:
            job.checks[key].append(entry)


def _discard_stale_all_pass_screenshots(cases: list[dict]) -> None:
    """A case's "all clear" full-page screenshot is captured speculatively in check_sections(),
    before its deferred visual-review/content-layout-match jobs have run. Call this once those
    jobs have completed to drop the screenshot for any case a deferred job turned out to flag —
    otherwise the appendix shows both the real issues and a stale "no issues found" screenshot."""
    for case in cases:
        checks = case.get("checks")
        if checks and checks.get("all_pass_screenshot") and any(checks[key] for key in PER_SECTION_CHECK_KEYS):
            checks["all_pass_screenshot"] = None


def _check_one_section(
    section, checks: dict, jobs: list[ReviewJob], section_texts: list[content_coherence.SectionText]
) -> None:
    tag = section.tag
    tag_missing_issue = section.tag_missing_issue() if _check_enabled("tag_title") else None
    tag_title_issue = section.tag_title_issue() if _check_enabled("tag_title") else None
    confidence_issue = section.confidence_issue() if _check_enabled("confidence") else None
    confidence_comment_issue = section.confidence_comment_issue() if _check_enabled("confidence") else None
    subtitle_issue = section.subtitle_issue() if _check_enabled("subtitle") else None

    section.expand()

    content_issues = _dedupe_issues(section.content_issues()) if _check_enabled("content") else []
    layout_issues = _dedupe_issues(section.layout_issues()) if _check_enabled("layout") else []
    placeholder_issues = _dedupe_issues(section.placeholder_issues()) if _check_enabled("placeholder") else []
    geometry_issues = (
        _dedupe_issues(section.layout_geometry_issues() + section.layout_chart_issues())
        if _check_enabled("layout_geometry")
        else []
    )

    has_layout_content = section.locator.locator('[data-layout-content="true"]').count() > 0
    want_visual_review = _check_enabled("layout") and CLAUDE_AVAILABLE and has_layout_content

    content_text = layout_text = ""
    if CLAUDE_AVAILABLE and any(
        _check_enabled(key) for key in ("content_layout_match", "section_coherence", "deliverable_coherence")
    ):
        content_text = section.content_text()
        layout_text = section.layout_text()
    want_match_review = _check_enabled("content_layout_match") and bool(content_text and layout_text)
    want_coherence_review = _check_enabled("section_coherence") and bool(content_text or layout_text)
    if _check_enabled("deliverable_coherence") and content_text:
        section_texts.append(content_coherence.SectionText(tag=tag, title=section.title, content=content_text))

    # One shared screenshot covers the DOM-detected layout issues (if any), the visual review
    # job, and the content/layout-match job — all three want the same "section on its Layout
    # tab" view, so capture it once up front instead of once per consumer.
    want_layout_screenshot = (
        layout_issues
        or geometry_issues
        or placeholder_issues
        or want_visual_review
        or want_match_review
        or want_coherence_review
    )
    layout_screenshot = screenshot_section(section, show="layout") if want_layout_screenshot else None

    if want_visual_review:
        jobs.append(ReviewJob(kind="visual", checks=checks, tag=tag, screenshot_path=layout_screenshot))
    if want_match_review:
        jobs.append(
            ReviewJob(
                kind="content_layout_match",
                checks=checks,
                tag=tag,
                screenshot_path=layout_screenshot,
                title=section.title,
                subtitle=section.subtitle,
                source_titles=section.source_titles(),
                content_text=content_text,
                layout_text=layout_text,
            )
        )
    if want_coherence_review:
        jobs.append(
            ReviewJob(
                kind="section_coherence",
                checks=checks,
                tag=tag,
                screenshot_path=layout_screenshot,
                title=section.title,
                content_text=content_text,
                layout_text=layout_text,
            )
        )

    content_screenshot = screenshot_section(section, show="content") if content_issues else None
    for issue in content_issues:
        checks["content"].append((tag, issue, content_screenshot))

    for issue in layout_issues:
        checks["layout"].append((tag, issue, layout_screenshot))

    for issue in geometry_issues:
        checks["layout_geometry"].append((tag, issue, layout_screenshot))

    for issue in placeholder_issues:
        checks["placeholder"].append((tag, issue, layout_screenshot))

    metadata_screenshot = None
    if (tag_title_issue or confidence_issue or subtitle_issue) and not (content_issues or layout_issues):
        metadata_screenshot = screenshot_section(section, show=None)

    if tag_title_issue:
        checks["tag_title"].append((tag, tag_title_issue, metadata_screenshot))
    if tag_missing_issue:
        checks["tag_title"].append((tag, tag_missing_issue, None))
    if confidence_issue:
        checks["confidence"].append((tag, confidence_issue, metadata_screenshot))
    if confidence_comment_issue:
        checks["confidence"].append((tag, confidence_comment_issue, None))
    if subtitle_issue:
        checks["subtitle"].append((tag, subtitle_issue, metadata_screenshot))


def check_sections(page, jobs: list[ReviewJob]) -> dict:
    from pages.deliverable_page import DeliverablePage

    checks = _new_checks()

    deliverable_page = DeliverablePage(page)
    if _check_enabled("header"):
        try:
            for issue in deliverable_page.header_issues():
                checks["header"].append((HEADER_PSEUDO_TAG, issue, None))
        except Exception as e:
            checks["header"].append((HEADER_PSEUDO_TAG, f"Header check failed: {type(e).__name__}: {e}", None))

    section_error_key = next((key for _, key in CHECK_ORDER if _check_enabled(key)), "content")
    section_texts: list[content_coherence.SectionText] = []
    for index, section in enumerate(deliverable_page.sections(), start=1):
        try:
            _check_one_section(section, checks, jobs, section_texts)
        except Exception as e:
            try:
                tag = section.tag
            except Exception:
                tag = f"Section {index}"
            checks[section_error_key].append(
                (tag, f"Section check failed: {type(e).__name__}: {str(e).splitlines()[0][:200]}", None)
            )

    if section_texts:
        jobs.append(
            ReviewJob(
                kind="deliverable_coherence",
                checks=checks,
                tag=WHOLE_DELIVERABLE_PSEUDO_TAG,
                sections=section_texts,
            )
        )

    # At this point content_layout_match/visual-review verdicts are still pending (they run later,
    # across a thread pool — see ReviewJob) so "all clear" here is only provisional: a deferred
    # job may yet add an issue to checks["layout"]/checks["content_layout_match"]. Callers must
    # re-check after run_review_jobs() completes and discard this screenshot if so — see
    # _discard_stale_all_pass_screenshots().
    if not any(checks[key] for key in PER_SECTION_CHECK_KEYS):
        EVIDENCE_ASSETS_DIR.mkdir(exist_ok=True)
        path = EVIDENCE_ASSETS_DIR / f"{uuid.uuid4().hex}.png"
        _settle_before_screenshot(page)
        page.screenshot(path=str(path), full_page=True)
        trim_whitespace(path)
        checks["all_pass_screenshot"] = path

    return checks


def _settle_before_screenshot(page) -> None:
    with contextlib.suppress(Exception):
        page.evaluate("document.fonts.ready")
    page.wait_for_timeout(RENDER_SETTLE_MS)


def screenshot_section(section, show: str | None) -> Path:
    if show == "content":
        section.show_content_tab()
    elif show == "layout":
        section.show_layout_tab()
    _settle_before_screenshot(section.locator.page)
    EVIDENCE_ASSETS_DIR.mkdir(exist_ok=True)
    path = EVIDENCE_ASSETS_DIR / f"{uuid.uuid4().hex}.png"
    section.screenshot(str(path))
    trim_whitespace(path)
    return path


class ReviewUnavailable(Exception):
    """The claude CLI failed or timed out — a tooling problem, not a finding about the deliverable."""


def _verdict_issue(verdict: str | None, unavailable: str) -> str | None:
    """claude ends a clean review with a bare "OK"; anything else is the issue text."""
    if verdict is None:
        raise ReviewUnavailable(unavailable)
    if not verdict:
        return None
    last_line = verdict.splitlines()[-1].strip().rstrip(".").upper()
    return None if last_line == "OK" else verdict


def review_layout_screenshot(image_path: Path) -> str | None:
    verdict = run_claude(f"Review this screenshot for visual defects: {image_path}", VISION_SYSTEM_PROMPT, timeout=120)
    return _verdict_issue(verdict, "visual review unavailable (claude CLI failed or timed out)")


CONTENT_LAYOUT_MATCH_SYSTEM_PROMPT = (
    "You are checking one section of an auto-generated business slide/report against "
    "itself: the SECTION as the app shows it (its title, subtitle, CONTENT TAB body text and "
    "the titles of the sources it cites) versus the text actually rendered in its LAYOUT TAB. "
    "Judge the layout against the section as a whole — the title and subtitle state its "
    "headline and main point. This is a high-level topic check only — do NOT nitpick wording, "
    "summarization, condensing, bullet-izing, reordering, paraphrasing, or dropped detail; "
    "all of that is expected and fine. Flag an issue ONLY if the layout is about a "
    "noticeably different subject or topic than the content — i.e. they are not talking "
    "about the same thing at all. Do not explain your reasoning, and do not describe "
    "things that match. If there is no such topic mismatch, your entire response must "
    'be just the word "OK" and nothing else — no preamble, no caveats. If the topics do '
    "mismatch, answer in exactly these three lines and nothing else:\n"
    "Content says: <a few words on what the section is about>\n"
    "Layout says: <a few words on what the slide is about>\n"
    "Explanation: <one short sentence in plain everyday language, understandable by someone "
    "who knows nothing about the topic>\n"
    "Do not include the word OK anywhere in your response."
)

# Used instead of CONTENT_LAYOUT_MATCH_SYSTEM_PROMPT when run with --strict-content-layout.
CONTENT_LAYOUT_MATCH_STRICT_SYSTEM_PROMPT = (
    "You are comparing one section of an auto-generated business slide/report against "
    "itself: the SECTION as the app shows it (its title, subtitle, CONTENT TAB body text and "
    "the titles of the sources it cites) versus the text actually rendered in its LAYOUT TAB. "
    "Judge the layout against the section as a whole: the title and subtitle state its main "
    "point, the body holds its facts, and the source list is what it draws on. The layout is expected to condense, bullet, reformat, paraphrase, or drop "
    "minor supporting detail to fit the slide — none of that alone is a defect. Flag ONLY "
    "genuine contextual mismatches between the two: the layout states a fact, figure, or "
    "claim that contradicts the content, the layout includes a claim with no basis anywhere "
    "in the content (hallucinated), or the layout's framing changes the section's main point "
    "or conclusion from what the section's title, subtitle and body say, or the layout attributes "
    "a claim to a source (e.g. a \"Source:\" line) that matches none of the section's sources. "
    "Layout source labels are routinely shortened or reworded (\"JPMorganChase LLM Suite blog\" "
    "for a longer page title) — only flag a source that plainly isn't in the list. When the "
    "section's source list is empty or absent, skip the source comparison. Do NOT flag normal summarization, reordering, "
    "rewording, or omission of minor secondary detail. Do not explain your reasoning, and do "
    "not describe things that match. If there are no such problems, your entire response must "
    'be just the word "OK" and nothing else — no preamble, no caveats. If there ARE problems, '
    "report each one in exactly these three lines, with a blank line between problems and "
    "nothing else around them:\n"
    'Content says: "<the relevant words, quoted word-for-word from the section\'s title, '
    'subtitle, body or source list>"\n'
    'Layout says: "<the conflicting words, quoted word-for-word from the layout text>"\n'
    "Explanation: <one or two short sentences in plain everyday language that someone who "
    "knows nothing about the topic would understand: what is different and why it matters. "
    "No jargon or analyst terms such as prescriptive, framing or basis>\n"
    "Keep each quote to just the words that conflict, not whole paragraphs. When the layout "
    "says something the section has nothing on, write: Content says: (nothing about this). "
    "Do not include the word OK anywhere in your response."
)


def review_content_layout_match(
    title: str, subtitle: str, content_text: str, source_titles: list[str], layout_text: str
) -> str | None:
    if not content_text or not layout_text:
        return None
    if STRICT_CONTENT_LAYOUT:
        ask = "Compare these two versions of the same deliverable section for contextual mismatches."
        system_prompt = CONTENT_LAYOUT_MATCH_STRICT_SYSTEM_PROMPT
    else:
        ask = "Check whether these two versions of the same deliverable section are about the same topic."
        system_prompt = CONTENT_LAYOUT_MATCH_SYSTEM_PROMPT
    sources = "\n".join(f"- {t}" for t in source_titles) or "(none listed)"
    prompt = (
        f"{ask}\n\nSECTION TITLE:\n{title or '(none)'}\n\nSECTION SUBTITLE:\n{subtitle or '(none)'}\n\n"
        f"CONTENT TAB (section body):\n{content_text}\n\nSECTION SOURCES (titles):\n{sources}\n\n"
        f"LAYOUT TAB (rendered slide text):\n{layout_text}"
    )
    verdict = run_claude(prompt, system_prompt, timeout=120)
    return _verdict_issue(verdict, "content/layout match review unavailable (claude CLI failed or timed out)")


def build_summary(case: dict) -> str:
    """For completed cases — build_workflow_items_and_rows handles failed / still-generating ones itself."""
    checks = case.get("checks", EMPTY_CHECKS)
    all_issues = [(label, tag, issue) for label, key in CHECK_ORDER for tag, issue, _ in checks[key]]
    if not all_issues:
        return "No issues found."

    failed_labels = list(dict.fromkeys(label for label, _, _ in all_issues))
    _, example_tag, example_issue = all_issues[0]
    count = len(all_issues)
    return f'{count} issue{"s" if count != 1 else ""} found across {", ".join(failed_labels)} — e.g. "{example_tag}": {example_issue}'


def _appendix_anchor_id(type_label: str) -> str:
    return "evidence-" + re.sub(r"[^a-z0-9]+", "-", type_label.lower()).strip("-")


def _has_appendix_entry(case: dict) -> bool:
    checks = case.get("checks", EMPTY_CHECKS)
    return any(checks.get(key) for _, key in CHECK_ORDER) or bool(checks.get("all_pass_screenshot"))


# Checks that judge what the content says, not how it renders — they feed the workflow table's Content quality.
CONTENT_QUALITY_KEYS = ("content", "section_coherence", "deliverable_coherence")


def _quality_label(issue_count: int) -> str:
    if issue_count == 0:
        return "Good"
    if issue_count <= 2:
        return "Acceptable"
    return "Weak"


def build_workflow_items_and_rows(cases: list[dict]) -> tuple[list[Item], list[list]]:
    items, rows = [], []

    for case in cases:
        type_label = case["type_label"]
        label_cell = (
            f'<a href="#{_appendix_anchor_id(type_label)}">{html.escape(type_label)}</a>'
            if _has_appendix_entry(case)
            else html.escape(type_label)
        )
        input_used = case.get("question") or "(default template prompt)"
        status = case["status"]

        if status == "failed":
            doesnt = f"Failed to start: {(case.get('error') or '')[:200]}"
            items.append(Item(type_label, BROKEN, doesnt, severity="S1"))
            rows.append([label_cell, input_used, "Failed", "n/a", "n/a", "", doesnt, "S1", ""])
            continue

        if status == "still_generating":
            elapsed = case.get("generation_seconds")
            elapsed_text = f"generating for {_format_duration(elapsed)} so far" if elapsed is not None else "generation time unknown"
            doesnt = (
                f"Still generating after the collector's {MAX_WAIT_SECONDS}s wait ({elapsed_text}; "
                "may just be slow — not confirmed broken)."
            )
            details_label = f"Still generating ({_format_duration(elapsed)})" if elapsed is not None else "Still generating"
            items.append(Item(type_label, PARTIAL, doesnt, severity="S2"))
            rows.append([label_cell, input_used, details_label, "n/a", "n/a", "", doesnt, "S2", ""])
            continue

        checks = case.get("checks", EMPTY_CHECKS)
        issue_count = sum(len(checks[key]) for _, key in CHECK_ORDER)
        summary = build_summary(case)
        item_status = WORKS if issue_count == 0 else PARTIAL
        items.append(Item(type_label, item_status, summary, severity=None if issue_count == 0 else "S2"))
        works = summary if issue_count == 0 else ""
        doesnt = "" if issue_count == 0 else summary
        details_bits = []
        if case.get("generation_seconds") is not None:
            details_bits.append(_format_duration(case["generation_seconds"]))
        if case.get("generation_cost") is not None:
            details_bits.append(_format_cost(case["generation_cost"]))
        details_label = ", ".join(details_bits)
        rows.append(
            [
                label_cell,
                input_used,
                details_label,
                _quality_label(sum(len(checks[key]) for key in CONTENT_QUALITY_KEYS)),
                _quality_label(len(checks["layout"])),
                works,
                doesnt,
                "" if issue_count == 0 else "S2",
                "",
            ]
        )

    return items, rows


_WHAT_WAS_TESTED = {
    "content": [
        "Verify the Content tab finishes rendering and isn't stuck mid-generation",
        "Verify the Content tab isn't empty",
        "Verify the Content tab shows readable prose, not raw JSON",
    ],
    "layout": [
        "Verify the Layout tab finishes rendering and isn't stuck mid-generation",
        "Verify the Layout tab shows a rendered design, not raw JSON",
        "Verify no text or bullet-list box within the layout is empty",
        "Verify (via AI visual review of a screenshot) there's no overlapping/colliding "
        "elements, cut-off or spilling text, or garbled/misaligned content",
    ],
    "layout_geometry": [
        "Verify no visible text or bullet-list box renders outside the layout's content area",
        "Verify no two visible text boxes overlap each other (measured from the rendered text, not the DOM boxes)",
        "Verify no chart image is empty (axes and labels but no plotted data)",
    ],
    "content_layout_match": [
        "Verify (via AI text review) the Layout tab talks about the same high-level topic "
        "as the whole section: its title, subtitle, Content tab body and source titles",
        "Flag only a genuine topic mismatch — not normal summarization, rewording, or "
        "dropped detail",
    ],
    "content_layout_match_strict": [
        "Verify (via AI text review) the Layout tab's rendered text contextually matches "
        "the whole section: its title, subtitle, Content tab body and source titles",
        "Flag contradicted facts, hallucinated claims not grounded in the section, a changed "
        "main point/conclusion, or a slide source label matching none of the section's "
        "sources — not normal summarization or rewording",
    ],
    "placeholder": [
        'Verify the title isn\'t unfilled template boilerplate (e.g. "Section title", '
        '"Untitled")',
        "Verify no text or bullet-list box in the layout still shows unfilled placeholder "
        'text (e.g. "Click to add text", "Lorem ipsum")',
    ],
    "section_coherence": [
        "Verify (via AI text review of each section's Content and Layout tabs) no pipeline internals leaked "
        "into client-facing text — raw JSON, markdown/code syntax, template variables, agent or node names, "
        "the agent talking about itself or its instructions, error messages",
        "Verify each section makes logical sense: no conclusions that don't follow, no figures impossible on "
        "their face, no self-contradictions, no prose sentences cut off mid-thought",
        "Every finding must quote the offending text verbatim — findings whose quote isn't in the section are "
        "discarded",
    ],
    "deliverable_coherence": [
        "Verify (via AI text review of all sections together) the sections don't contradict each other on "
        "figures, dates, assessments or recommendations",
        "Verify entities are named consistently, sections don't duplicate each other, nothing refers to an "
        "analysis that isn't there, and the conclusion follows from the earlier sections",
        "Every finding must quote the offending text verbatim — findings whose quotes aren't in the "
        "deliverable are discarded",
    ],
    "confidence": [
        "Verify the section has an AI confidence grade",
        "Verify hovering the confidence rating shows a generated comment",
    ],
    "tag_title": [
        'Verify the section shows its type tag (e.g. "Market Sizing")',
        "Verify the section's title is distinct from its tag, not left unset",
    ],
    "subtitle": ["Verify the section shows a one-line subtitle under its title"],
    "header": [
        "Verify the deliverable's full name appears in the panel header",
        "Verify the deliverable's type tag appears in the panel header",
    ],
    "review_apply": [
        "Run Review on one deliverable from this run, wait for its suggested corrections",
        "Push (keep) roughly half the suggested corrections, ignore the rest",
        "Submit the kept corrections and verify the apply job visibly starts processing",
    ],
    "section_edit": [
        "Open one section's Update-section panel on another deliverable from this run",
        'Submit a basic instruction (e.g. "remove a bullet point"), scoped to that section only',
        "Verify the section visibly starts regenerating",
    ],
}


def _tested_note_html(key: str) -> str:
    if key == "content_layout_match" and STRICT_CONTENT_LAYOUT:
        key = "content_layout_match_strict"
    bullets = "".join(f"<li>{item}</li>" for item in _WHAT_WAS_TESTED[key])
    return f"<ul style='margin:0;padding-left:16px;'>{bullets}</ul>"


def build_deliverable_items_and_rows(cases: list[dict]) -> tuple[list[Item], list[list]]:
    items, rows = [], []

    for label, key in CHECK_ORDER:
        if not _check_enabled(key):
            continue
        entries = [(c["type_label"], tag, issue) for c in cases for tag, issue, _ in c.get("checks", EMPTY_CHECKS)[key]]
        tested_note = _tested_note_html(key)
        if not entries:
            items.append(Item(label, WORKS, "No issues found."))
            rows.append([label, tested_note, WORKS, "No issues found.", "", "", ""])
        else:
            example_case, example_tag, example_issue = entries[0]
            note = f'{len(entries)} issue(s) found — e.g. "{example_case}" / "{example_tag}": {example_issue}'
            items.append(Item(label, PARTIAL, note, severity="S2"))
            rows.append([label, tested_note, PARTIAL, "", note, "S2", ""])

    return items, rows


def _grounding_status_and_severity(passed: bool | None) -> tuple[str, str | None]:
    if passed is None:
        return NOT_TESTED, None
    if passed:
        return WORKS, None
    return BROKEN, "S1"


def build_grounding_items_and_rows(cases: list[dict]) -> tuple[list[Item], list[list]]:
    items, rows = [], []

    for case in cases:
        result = case.get("grounding")
        if result is None:
            continue

        type_label = case["type_label"]
        document_name = Path(case["document_path"]).name if case.get("document_path") else "—"
        passed = result.get("passed")
        status, severity = _grounding_status_and_severity(passed)

        if result.get("error"):
            works, doesnt = [], [result["error"]]
        else:
            works = list(result.get("used") or [])
            doesnt = list(result.get("not_used") or [])
            extra = result.get("notes") or ""
            if extra.strip().lower() not in ("", "none", "—"):
                doesnt.append(f"Note: {extra}")

        if result.get("error"):
            note = result["error"]
        elif passed:
            note = "Source document is used in the deliverable."
        else:
            note = "Source document is not reflected in the deliverable."
        items.append(Item(type_label, status, note, severity=severity))
        rows.append([type_label, document_name, status, works, doesnt, severity or "", ""])

    return items, rows


def build_chat_items_and_rows(chat_sections: list[dict] | None) -> tuple[list[Item], list[list]]:
    items, rows = [], []
    for section in chat_sections or []:
        passed = section["status"] == "passed"
        status = WORKS if passed else BROKEN
        severity = None if passed else qa_report.severity_from_allure(section.get("severity"))
        works = "Passed." if passed else ""
        doesnt = "" if passed else (section.get("failure_message") or "(no failure message captured)")[:300]
        items.append(Item(section["title"], status, doesnt or works, severity=severity))
        rows.append([section["title"], section.get("test_name", ""), status, works, doesnt, severity or "", ""])
    return items, rows


def summarize_journey(items: list[Item]) -> str:
    from collections import Counter

    counts = Counter(item.status for item in items)
    total = len(items)
    not_tested = counts.get(NOT_TESTED, 0)
    if not_tested == total:
        return "No automated coverage yet."

    tested = total - not_tested
    parts = [f"{counts.get(WORKS, 0)}/{tested} checks passed"]
    if counts.get(BROKEN, 0):
        parts.append(f"{counts[BROKEN]} broken")
    if counts.get(PARTIAL, 0):
        parts.append(f"{counts[PARTIAL]} partial")
    if not_tested:
        parts.append(f"{not_tested} not tested this run")
    summary = "; ".join(parts) + "."

    flagged = [item.label for item in items if item.status in (BROKEN, PARTIAL)]
    if flagged:
        summary += f" ({', '.join(flagged)})"
    return summary


def build_evidence_appendix_html(cases: list[dict], chat_sections: list[dict] | None) -> str:
    case_blocks = []
    for case in cases:
        if not _has_appendix_entry(case):
            continue
        checks = case.get("checks", EMPTY_CHECKS)
        figures = render_case_shot_grid(checks, CHECK_ORDER, case["type_label"])
        all_pass_uri = image_to_data_uri(checks.get("all_pass_screenshot"))
        if all_pass_uri:
            figures += (
                '<figure class="shot-card"><span class="shot-zoom" tabindex="0" role="button">'
                f'<img src="{all_pass_uri}" loading="lazy" alt="{html.escape(case["type_label"])} screenshot"></span>'
                '<div class="shot-issues ok">No issues found &mdash; full-page screenshot for reference.</div></figure>'
            )
        meta_parts = []
        if case.get("run_id"):
            meta_parts.append(f"Run ID: {case['run_id']}")
        if case.get("generation_seconds") is not None:
            meta_parts.append(f"Generation time: {_format_duration(case['generation_seconds'])}")
        if case.get("generation_cost") is not None:
            meta_parts.append(f"Generation cost: {_format_cost(case['generation_cost'])}")
        meta_html = (
            f' <span class="dim" style="font-weight:400;font-size:12px;">{" &middot; ".join(meta_parts)}</span>'
            if meta_parts
            else ""
        )
        case_blocks.append(
            f'<div class="evidence-case" id="{_appendix_anchor_id(case["type_label"])}">'
            f"<h3>{html.escape(case['type_label'])}{meta_html}</h3>"
            f'<div class="shot-grid">{figures}</div></div>'
        )

    for section in chat_sections or []:
        if section["status"] != "passed" and section.get("screenshot_path"):
            uri = image_to_data_uri(section["screenshot_path"])
            img_html = (
                f'<span class="shot-zoom" tabindex="0" role="button">'
                f'<img src="{uri}" loading="lazy" alt="{html.escape(section["title"])} screenshot"></span>'
                if uri
                else ""
            )
            # the failure message quotes the assistant's actual reply — escape it (cut before escaping, so an
            # entity is never split)
            failure = html.escape((section.get("failure_message") or "")[:500])
            case_blocks.append(
                f'<div class="evidence-case"><h3>{html.escape(section["title"])}</h3><div class="shot-grid">'
                f'<figure class="shot-card">{img_html}<ul class="shot-issues"><li>{failure}</li></ul></figure>'
                "</div></div>"
            )

    if not case_blocks:
        return '<p class="note">No failures this run — nothing to show.</p>'
    return "\n".join(case_blocks)


def infra_errors(cases: list[dict]) -> list[str]:
    errors = [
        f"{case['type_label']} / {tag}: {message}"
        for case in cases
        for tag, message in case.get("checks", EMPTY_CHECKS).get("infra_errors", [])
    ]
    errors += [
        f"{case['type_label']} / document grounding: {result['error']}"
        for case in cases
        if (result := case.get("grounding")) and result.get("error") == grounding.UNAVAILABLE_ERROR
    ]
    return errors


def build_jira_rows() -> dict[str, list[list[str]]]:
    if SKIP_JIRA or not config.JIRA_PROJECT_KEYS:
        return {}
    try:
        bugs_by_project = jira.fetch_report_bugs(config.JIRA_PROJECT_KEYS)
    except Exception as e:
        print(f"Jira fetch failed — Jira bugs section will be empty: {type(e).__name__}: {e}", file=sys.stderr)
        return {}
    return {
        project: [
            [
                f'<a href="{html.escape(bug["url"])}" target="_blank" rel="noopener">{html.escape(bug["key"] or "")}</a>',
                bug["summary"] or "",
                bug["status"] or "",
                bug["priority"] or "",
                bug["assignee"] or "",
                bug["resolution_time"] or "",
                (bug["updated"] or "")[:10],
            ]
            for bug in bugs
        ]
        for project, bugs in bugs_by_project.items()
    }


def build_html_report(
    cases: list[dict], output_path: Path, dry_run: bool
) -> tuple[list[qa_report.Issue], list[qa_report.Issue], list[str]]:
    chat_sections = None if AD_HOC else load_chat_results()

    chat_items, chat_rows = build_chat_items_and_rows(chat_sections)
    workflow_items, workflow_rows = build_workflow_items_and_rows(cases)
    deliverable_items, deliverable_rows = build_deliverable_items_and_rows(cases)
    grounding_items, grounding_rows = build_grounding_items_and_rows(cases)

    journey_items = {
        "Chat": chat_items,
        "Workflow generation": workflow_items,
        "Deliverable": deliverable_items,
        "Document grounding": grounding_items,
    }

    today = f"{datetime.now(UTC):%Y-%m-%d}"
    history = {"date": None, "journey_status": {}, "open_issues": {}} if AD_HOC else qa_report.load_history()
    current_journey_status = {
        name: qa_report.worst_status([i.status for i in items]) for name, items in journey_items.items()
    }
    journey_trend = {
        name: qa_report.trend(history["journey_status"].get(name), status)
        for name, status in current_journey_status.items()
    }
    journey_summary = {name: summarize_journey(items) for name, items in journey_items.items()}

    current_open = [
        issue
        for name, items in journey_items.items()
        if name != "Workflow generation"
        for issue in qa_report.issues_from_items(name, items)
    ]
    newly_broken, still_open, fixed = qa_report.diff_issues(history.get("open_issues", {}), current_open, today)
    open_issues_log = [*still_open, *newly_broken]

    ctx = qa_report.ReportContext(
        date_str=today,
        journey_items=journey_items,
        journey_trend=journey_trend,
        journey_summary=journey_summary,
        workflow_rows=workflow_rows,
        deliverable_rows=deliverable_rows,
        chat_rows=chat_rows,
        grounding_rows=grounding_rows,
        jira_rows={} if APPENDIX_ONLY else build_jira_rows(),  # no Jira section to fill
        infra_errors=infra_errors(cases),
        appendix_only=APPENDIX_ONLY,
    )
    evidence_html = build_evidence_appendix_html(cases, chat_sections)
    report_html = qa_report.build_report_html(ctx, open_issues_log, newly_broken, still_open, fixed, evidence_html)
    output_path.write_text(report_html, encoding="utf-8")

    if not dry_run:
        qa_report.save_pending_history(today, current_journey_status, open_issues_log)

    return newly_broken, still_open, fixed


def _logged_in_page():
    # device_scale_factor=2: sharper screenshots for the report's visual review
    return authenticated_page(device_scale_factor=2)


def _revisit_worker(worker_cases: list[dict]) -> list[ReviewJob]:
    """Owns one fully independent Playwright session (own sync_playwright()/browser/context/page)
    and sequentially revisits its assigned subset of cases, mirroring the per-case behavior of the
    old single-threaded loop exactly. Returns this worker's review jobs for the caller to merge."""
    jobs: list[ReviewJob] = []

    try:
        with _logged_in_page() as page:
            for case in worker_cases:
                case_started = time.monotonic()
                _log(f"Visit: {case['type_label']} — started")
                try:
                    status, checks = collect_checks(page, case["deliverable_url"], jobs)
                    case["status"] = status
                    case["checks"] = checks
                    type_slug = TYPE_SLUG_BY_LABEL.get(case["type_label"])
                    if status == "still_generating":
                        case["generation_seconds"] = collect_generation_elapsed(page, case, type_slug)
                    if status == "completed":
                        case.update(collect_run_metadata(page, case["deliverable_url"], type_slug))
                        if case.get("document_path"):
                            case["grounding"] = collect_grounding(page, case["document_path"])
                    _log(
                        f"Visit: {case['type_label']} — {status}, "
                        f"{_format_duration(time.monotonic() - case_started)}"
                    )
                except Exception as e:
                    print(f"{case['type_label']}: revisit failed — {type(e).__name__}: {e}", file=sys.stderr)
                    case["status"] = "failed"
                    case["error"] = f"Revisit failed: {type(e).__name__}: {str(e).splitlines()[0][:300]}"
    except Exception as e:
        # browser launch / login failed: report this worker's unvisited cases instead of losing the whole run
        print(f"revisit worker failed before finishing — {type(e).__name__}: {e}", file=sys.stderr)
        for case in worker_cases:
            if case["status"] == "started":
                case["status"] = "failed"
                case["error"] = f"Revisit login failed: {type(e).__name__}: {str(e).splitlines()[0][:300]}"

    return jobs


def _run_review_apply_and_section_edit(review_case: dict, edit_case: dict | None) -> None:
    """Runs Review & Apply and (if an edit_case was picked) Section Edit, each in its own
    short-lived logged-in browser session, concurrently with each other."""

    def run_review_apply() -> None:
        with _logged_in_page() as page:
            result = collect_review_apply_check(page, review_case["deliverable_url"])
            if result:
                review_case["checks"]["review_apply"].append(result)

    def run_section_edit() -> None:
        with _logged_in_page() as page:
            result = collect_section_edit_check(page, edit_case["deliverable_url"])
            if result:
                edit_case["checks"]["section_edit"].append(result)

    tasks = [run_review_apply]
    if edit_case is not None:
        tasks.append(run_section_edit)
    with ThreadPoolExecutor(max_workers=len(tasks)) as executor:
        list(executor.map(lambda task: task(), tasks))


def main() -> int:
    global ONLY_CHECKS, STRICT_CONTENT_LAYOUT, SKIP_JIRA, AD_HOC, APPENDIX_ONLY

    dry_run = "--dry-run" in sys.argv[1:]
    STRICT_CONTENT_LAYOUT = "--strict-content-layout" in sys.argv[1:]
    SKIP_JIRA = "--skip-jira" in sys.argv[1:]
    AD_HOC = "--ad-hoc" in sys.argv[1:]
    APPENDIX_ONLY = "--appendix-only" in sys.argv[1:]
    dry_run = dry_run or AD_HOC or APPENDIX_ONLY
    # skip_review_edit = "--skip-review-edit" in sys.argv[1:]  # unused while the pass below is disabled

    only_arg = next((a for a in sys.argv[1:] if a.startswith("--only-checks=")), None)
    if only_arg:
        ONLY_CHECKS = set(only_arg.split("=", 1)[1].split(","))
        unknown = ONLY_CHECKS - {key for _, key in CHECK_ORDER}
        if unknown:
            print(f"--only-checks: unknown check(s) {sorted(unknown)} — valid: {[k for _, k in CHECK_ORDER]}", file=sys.stderr)
            return 2
        # review_apply/section_edit aren't per-section checks gated by _check_enabled() inline —
        # they're a separate pass below, gated only by skip_review_edit — so scoping down to other
        # checks must also skip that pass unless the caller explicitly asked to keep it.
        # if not (ONLY_CHECKS & {"review_apply", "section_edit"}):
        #     skip_review_edit = True

    manifest_arg = next((a for a in sys.argv[1:] if a.startswith("--manifest=")), None)
    manifest_path = Path(manifest_arg.split("=", 1)[1]).expanduser() if manifest_arg else None

    # before load_manifest(): it archives the pending manifest, so failing after it would lose the pending copy
    if not config.TEST_USER_EMAIL or not config.TEST_USER_PASSWORD:
        print(
            f"TEST_USER_EMAIL / TEST_USER_PASSWORD not set in .env.{config.ENV} — cannot revisit deliverables",
            file=sys.stderr,
        )
        return 1

    manifest = load_manifest(manifest_path)
    if manifest is None:
        missing = manifest_path or MANIFEST_PATH
        print(f"{missing} not found — nothing to collect (did the generation job run?)", file=sys.stderr)
        return 1 if manifest_path else 0  # a manifest named explicitly must exist
    cases, _ = manifest

    if not CLAUDE_AVAILABLE:
        print(f"claude CLI not found at {CLAUDE_BIN} — Layout Tab's visual review will be skipped", file=sys.stderr)

    # the browser logs in on BASE_URL only, so a deliverable on another env's host would load logged out
    base_host = urlparse(config.BASE_URL).netloc
    for case in cases:
        host = urlparse(case.get("deliverable_url") or "").netloc
        if case["status"] == "started" and host and host != base_host:
            case["status"] = "failed"
            case["error"] = f"Deliverable is on {host}, but this report runs against {base_host} (ENV={config.ENV})"

    to_visit = [c for c in cases if c["status"] == "started"]

    if to_visit:
        # Collected across every deliverable visited in this run (not reset per-case) so the
        # thread pool below has the full set of run_claude() calls to fan out over at once.
        review_jobs: list[ReviewJob] = []

        worker_count = min(REVISIT_WORKERS, len(to_visit))
        _log(f"Visit: {len(to_visit)} deliverable(s) on {worker_count} worker(s)")
        # Round-robin split — order doesn't matter, and this guarantees every case lands in
        # exactly one chunk (no drops/duplicates) regardless of len(to_visit) % worker_count.
        chunks = [to_visit[i::worker_count] for i in range(worker_count)]
        with ThreadPoolExecutor(max_workers=worker_count) as executor:
            # Gathering results here (main thread only) means each worker's jobs list is merged
            # one at a time with no concurrent append — no lock needed, nothing dropped/raced.
            for worker_jobs in executor.map(_revisit_worker, chunks):
                review_jobs.extend(worker_jobs)

        # Review & Apply / Section Edit checks disabled for now — timing out flakily and
        # polluting the report with false "newly broken" issues.
        # completed_cases = [c for c in to_visit if c["status"] == "completed"]
        # if not skip_review_edit and completed_cases:
        #     review_case = completed_cases[0]
        #     edit_case = random.choice(completed_cases[1:]) if len(completed_cases) > 1 else None
        #     _run_review_apply_and_section_edit(review_case, edit_case)

        run_review_jobs(review_jobs)
        _discard_stale_all_pass_screenshots(to_visit)

    suffix = f"-adhoc-{datetime.now(UTC):%H%M%S}" if AD_HOC else ""
    suffix += "-appendix" if APPENDIX_ONLY else ""  # never in place of the day's full report
    _log("Building the report")
    html_path = config.ROOT_DIR / f"test-overview-{datetime.now(UTC):%Y-%m-%d}-{config.ENV}{suffix}.html"
    try:
        newly_broken, still_open, fixed = build_html_report(cases, html_path, dry_run)
        if not dry_run:
            consume_chat_results()  # only now: a dry run or a failed build keeps them for the next report
        if dry_run:
            print(f"Dry run — HTML report saved to {html_path} (history not updated)")
        else:
            print(
                f"HTML report saved to {html_path} — {len(newly_broken)} newly broken, "
                f"{len(still_open)} still open, {len(fixed)} fixed since yesterday. "
                f"Staged to {qa_report.PENDING_HISTORY_PATH.name} for review — run "
                f"scripts/commit_qa_history.py once you're happy with it to update "
                f"qa-report-history.json."
            )
    finally:
        shutil.rmtree(EVIDENCE_ASSETS_DIR, ignore_errors=True)

    # the report still shows these cases as failed, but a run that couldn't even log in mustn't look like it passed
    if any((c.get("error") or "").startswith("Revisit login failed") for c in cases):
        print(f"Could not log in as {config.TEST_USER_EMAIL} — check the account's email and password", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
