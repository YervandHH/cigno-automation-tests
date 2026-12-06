import contextlib
import html
import json
import re
import shutil
import sys
import threading
import time
import traceback
import uuid
from collections import Counter
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import dataclass
from datetime import UTC, datetime
from itertools import pairwise
from pathlib import Path
from urllib.parse import urlparse

from utils import client_facts, config, content_coherence, grounding, jira, karapp, qa_report
from utils.browser_session import authenticated_page
from utils.deliverable_prompts import brief_for_question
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
    "cut off or spilling outside its container, garbled or misaligned elements. A title "
    "truncated with an ellipsis (…) IS a defect: titles must be shortened to fit, never cut. "
    "This applies to the slide's own text only — the layout-template buttons above the slide (e.g. "
    '"HPO / Frame…", "Current layout") are app chrome. '
    "Do NOT flag a competitor/company "
    "logo tile showing an abbreviated name or initials instead of the full company name — "
    "logos aren't required to spell out the full name (confirmed false positives, manual "
    "review 2026-09-06). Do NOT flag a column header that appears "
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
    "Deep-dive\"). On a matrix, quadrant, scoring grid or rating chart, DO flag it when it "
    "doesn't differentiate: every option carries the same rating or score, or all points sit "
    "bunched in one spot so nothing is ranked; and DO flag a colour that contradicts its label "
    "(e.g. a high-risk or low-score item shown in green). On a chart, DO flag a bar or segment the "
    "chart's own labels promise but that isn't drawn, duplicated axis ticks or categories, and cut-off data "
    "labels. Do NOT flag icon tiles or similar decorative elements for straddling the "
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
    ("Slide Rules", "slide_rules"),
    ("Slide Design", "slide_design"),
    ("Content/Layout Match", "content_layout_match"),
    ("Placeholder Text", "placeholder"),
    ("Sources", "sources"),
    ("Section Coherence", "section_coherence"),
    ("Cross-Section Coherence", "deliverable_coherence"),
    ("Client Facts", "client_facts"),
    ("Brief Fidelity", "brief_fidelity"),
    ("Confidence Grade", "confidence"),
    ("Tag/Title", "tag_title"),
    ("Subtitle", "subtitle"),
    ("Header", "header"),
]
# Set from --only-checks=key1,key2 (comma-separated keys from CHECK_ORDER) so a one-off run
# can scope down to specific checks instead of the full suite. None (the default) runs everything.
ONLY_CHECKS: set[str] | None = None
# Left out unless named in --only-checks. Layout Geometry (DOM-measured text overflow/overlap + empty-chart pixel
# check) hasn't been vetted against real runs the way the other checks have, so it doesn't run by default.
# The two coherence reviews used to be opt-in too; they run by default since 2026-11-03, when several criteria of the
# Agent QA Lifecycle doc (C1, C4, C17, A2, A6) were added to their prompts.
# Slide Design (AI review of the screenshot against the judgement rules of the "Slide rules for project-eligible agents"
# doc, added 2026-11-18) is opt-in until it has been vetted against real runs too.
OPT_IN_CHECKS = {"layout_geometry", "slide_design"}
# C1: the doc asks for action titles of ~15 words; generated titles routinely run 20+, and a cap that low flagged
# nearly every section (2026-11-03), so only a runaway title of this many words or more is reported.
TITLE_FAIL_WORDS = 40
# B15: share of the slide title's words that must come from the section title and subtitle.
TITLE_FIDELITY_MIN_SHARE = 0.5
# B2: a title or sources box below this share of the deliverable's usual size for it counts as shrunk.
FONT_SHRINK_RATIO = 0.9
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
    "slide_rules": [],
    "slide_design": [],
    "content_layout_match": [],
    "placeholder": [],
    "sources": [],
    "section_coherence": [],
    "deliverable_coherence": [],
    "client_facts": [],
    "brief_fidelity": [],
    "confidence": [],
    "tag_title": [],
    "subtitle": [],
    "header": [],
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


# The keys check_sections() can judge "all clear" on by the time it returns.
PER_SECTION_CHECK_KEYS = (
    "content",
    "layout",
    "layout_geometry",
    "slide_rules",
    "slide_design",
    "content_layout_match",
    "placeholder",
    "sources",
    "section_coherence",
    "deliverable_coherence",
    "client_facts",
    "brief_fidelity",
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


def collect_checks(page, deliverable_url: str, jobs: list["ReviewJob"], case_info: dict | None = None) -> tuple[str, dict]:
    page.goto(deliverable_url)
    with contextlib.suppress(Exception):
        page.wait_for_selector(".storyline-section, button:has-text('Cancel generation')", timeout=60_000)
    _settle_before_screenshot(page)

    deadline = time.monotonic() + MAX_WAIT_SECONDS
    while time.monotonic() < deadline:
        if not page.get_by_role("button", name="Cancel generation").is_visible():
            _require_document(page, deliverable_url)
            return "completed", check_sections(page, jobs, case_info)
        page.wait_for_timeout(POLL_SECONDS * 1000)

    return "still_generating", _new_checks()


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
            page.wait_for_selector(".storyline-section", timeout=15_000)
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


def _dedupe_issues(issues: list[str]) -> list[str]:
    from collections import Counter

    counts = Counter(issues)
    return [f"{text} (×{n})" if n > 1 else text for text, n in counts.items()]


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


def refresh_stale_client_facts(jobs: list[ReviewJob]) -> None:
    """Re-research (with web search) the facts file of every client this run's Client Facts jobs need, when it is
    missing or older than client_facts.MAX_AGE_DAYS. A failed refresh keeps the old file; with no file at all, that
    client's jobs report an infra error instead of a silent pass."""
    clients = sorted({j.client for j in jobs if j.kind == "client_facts"})
    stale = [c for c in clients if client_facts.is_stale(client_facts.load(c))]
    if not stale:
        return
    _log(f"Client facts: researching {len(stale)} stale or missing file(s) with web search — {', '.join(stale)}")

    def refresh(client: str) -> str | None:
        try:
            client_facts.refresh(client)
        except client_facts.ClientFactsUnavailable as e:
            return str(e)
        return None

    with ThreadPoolExecutor(max_workers=min(3, len(stale))) as executor:
        errors = dict(zip(stale, executor.map(refresh, stale), strict=True))
    for client, error in errors.items():
        if error:
            print(error, file=sys.stderr)
        if client_facts.load(client) is None:
            for job in [j for j in jobs if j.kind == "client_facts" and j.client == client]:
                job.checks["infra_errors"].append((job.tag, error or client_facts.RESEARCH_FAILED_ERROR))
                jobs.remove(job)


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
    section,
    checks: dict,
    jobs: list[ReviewJob],
    section_texts: list[content_coherence.SectionText],
    deck: "DeckRecord",
    project_agent: bool = False,
) -> None:
    from pages.deliverable_page import FIGURE_RE, UNFILLED_FIGURE_RE, _is_placeholder_text

    tag = section.tag
    title = section.title
    tag_missing_issue = section.tag_missing_issue() if _check_enabled("tag_title") else None
    tag_title_issue = section.tag_title_issue() if _check_enabled("tag_title") else None
    title_length_issue = None
    if _check_enabled("tag_title") and len(title.split()) >= TITLE_FAIL_WORDS:
        title_length_issue = (
            f"Title runs {len(title.split())} words ({TITLE_FAIL_WORDS} or more) — a paragraph used as a title, not "
            "an action title."
        )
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
    want_design_review = _check_enabled("slide_design") and CLAUDE_AVAILABLE and has_layout_content

    content_text = layout_text = ""
    if any(_check_enabled(key) for key in ("placeholder", "sources", "slide_rules")) or (
        CLAUDE_AVAILABLE
        and any(
            _check_enabled(key)
            for key in (
                "content_layout_match",
                "section_coherence",
                "deliverable_coherence",
                "client_facts",
                "brief_fidelity",
            )
        )
    ):
        content_text = section.content_text()
        layout_text = section.layout_text()
    want_match_review = _check_enabled("content_layout_match") and CLAUDE_AVAILABLE and bool(content_text and layout_text)
    want_coherence_review = _check_enabled("section_coherence") and bool(content_text or layout_text)
    if (
        any(_check_enabled(key) for key in ("deliverable_coherence", "client_facts", "brief_fidelity"))
        and content_text
    ):
        section_texts.append(content_coherence.SectionText(tag=tag, title=title, content=content_text))

    slides = section.slide_facts() if any(_check_enabled(k) for k in ("placeholder", "sources", "slide_rules")) else []
    citations = section.citation_count() if (_check_enabled("sources") or want_match_review) else 0
    source_rows = section.source_rows() if citations else []
    source_titles = list(dict.fromkeys(row for row in source_rows if row))

    if _check_enabled("placeholder"):
        # C4: a figure left as "not supplied in brief" / "TBD" / "[insert …]"; B10/B12: placeholder chart labels
        for match in dict.fromkeys(m.group(0) for m in UNFILLED_FIGURE_RE.finditer(f"{content_text}\n{layout_text}")):
            placeholder_issues.append(f'Unfilled figure: "{match}" where a value or a labelled estimate belongs.')
        for label in dict.fromkeys(t for slide in slides for t in slide["chartTexts"] if _is_placeholder_text(t)):
            placeholder_issues.append(f'Chart shows a placeholder label ("{label}").')

    sources_issues: list[str] = []
    if _check_enabled("sources"):
        # D7: the same source listed twice, or a row with no readable name
        repeated = [title for title, n in Counter(r for r in source_rows if r).items() if n > 1]
        sources_issues += [f'Source listed more than once in the sources panel ("{title[:80]}").' for title in repeated]
        if any(not row for row in source_rows):
            sources_issues.append("A source in the sources panel has no name.")
        source_boxes = [box for slide in slides for box in slide["sources"]]
        # D6: an empty source box on a section that does cite sources, or a stray mark where the sources belong
        if citations and source_boxes and not any(re.search(r"\w", box["text"]) for box in source_boxes):
            sources_issues.append("The slide's sources box is empty although the section cites sources.")
        if any(box["text"] and not re.search(r"\w", box["text"]) for box in source_boxes):
            sources_issues.append("Stray mark in the slide's sources box instead of a source.")
        # D1: figures with no source anywhere — no citation in the content and nothing in the slide's sources box
        if (
            has_layout_content
            and slides
            and FIGURE_RE.search(content_text)
            and not citations
            and not any(re.search(r"\w", box["text"]) for box in source_boxes)
        ):
            sources_issues.append("Section states figures but cites no source (no citations, empty sources box).")
        deck.source_names += source_titles + [box["text"] for box in source_boxes]
        if citations and deck.click_section is None:
            deck.click_section = section

    slide_issues: list[str] = []
    if _check_enabled("slide_rules") and slides:
        # a Word document's cover page isn't the section's own first page
        first = next((slide for slide in slides if not slide.get("cover")), slides[0])
        slide_issues += _title_fidelity_issues(first, title, section.subtitle, content_text)
        slide_issues += _pagination_issues(slides)
        slide_issues += _doc_slide_rule_issues(
            tag, slides, layout_text, f"{title}\n{section.subtitle}\n{content_text}", project_agent
        )
        deck.slides.append((tag, slides))

    # One shared screenshot covers the DOM-detected layout issues (if any), the visual review
    # job, and the content/layout-match job — all three want the same "section on its Layout
    # tab" view, so capture it once up front instead of once per consumer.
    want_layout_screenshot = (
        layout_issues
        or geometry_issues
        or placeholder_issues
        or slide_issues
        or sources_issues
        or want_visual_review
        or want_design_review
        or want_match_review
        or want_coherence_review
    )
    layout_screenshot = screenshot_section(section, show="layout") if want_layout_screenshot else None

    if want_visual_review:
        jobs.append(ReviewJob(kind="visual", checks=checks, tag=tag, screenshot_path=layout_screenshot))
    if want_design_review:
        jobs.append(ReviewJob(kind="slide_design", checks=checks, tag=tag, screenshot_path=layout_screenshot))
    if want_match_review:
        jobs.append(
            ReviewJob(
                kind="content_layout_match",
                checks=checks,
                tag=tag,
                screenshot_path=layout_screenshot,
                title=title,
                subtitle=section.subtitle,
                source_titles=source_titles,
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
                title=title,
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

    for issue in _dedupe_issues(slide_issues):
        checks["slide_rules"].append((tag, issue, layout_screenshot))

    for issue in sources_issues:
        checks["sources"].append((tag, issue, layout_screenshot))

    metadata_screenshot = None
    if (tag_title_issue or confidence_issue or subtitle_issue) and not (content_issues or layout_issues):
        metadata_screenshot = screenshot_section(section, show=None)

    if tag_title_issue:
        checks["tag_title"].append((tag, tag_title_issue, metadata_screenshot))
    if tag_missing_issue:
        checks["tag_title"].append((tag, tag_missing_issue, None))
    if title_length_issue:
        checks["tag_title"].append((tag, title_length_issue, None))
    if confidence_issue:
        checks["confidence"].append((tag, confidence_issue, metadata_screenshot))
    if confidence_comment_issue:
        checks["confidence"].append((tag, confidence_comment_issue, None))
    if subtitle_issue:
        checks["subtitle"].append((tag, subtitle_issue, metadata_screenshot))


# Words too common to say whether a slide title and a section title make the same point.
_TITLE_STOPWORDS = {
    "with", "from", "that", "this", "into", "across", "their", "will", "than", "over", "under", "between",
    "while", "which", "where", "each", "only", "most", "more", "versus", "against", "through", "should", "must",
}  # fmt: skip
_NUMBER_RE = re.compile(r"\d+(?:[.,]\d+)*")


def _words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", text.lower()) if len(w) >= 4 and w not in _TITLE_STOPWORDS}


def _numbers(text: str) -> set[str]:
    """Numbers as values, so "2.0" and "2", or "1,500" and "1500", count as the same figure."""
    out = set()
    for raw in _NUMBER_RE.findall(text):
        try:
            out.add(f"{float(raw.replace(',', '')):g}")
        except ValueError:
            out.add(raw)
    return out


def _title_fidelity_issues(first_slide: dict, title: str, subtitle: str, content_text: str) -> list[str]:
    """B15: the slide's title box makes the same point as the section header. On the HPO template the slide title is a
    shortened section title followed by a shortened subtitle (confirmed 2026-11-03), so an exact match would fail every
    section: instead most of its words must come from the section's title and subtitle, and every number in it must
    appear in the section."""
    header = first_slide.get("header")
    if not header or not header["text"]:
        return []
    issues = []
    words = _words(header["text"])
    shared = words & _words(f"{title} {subtitle}")
    if words and len(shared) / len(words) < TITLE_FIDELITY_MIN_SHARE:
        issues.append(f'Slide title "{header["text"][:90]}" doesn\'t match the section title "{title[:90]}".')
    extra = _numbers(header["text"]) - _numbers(f"{title} {subtitle} {content_text}")
    if extra:
        issues.append(f'Slide title "{header["text"][:90]}" has figures the section doesn\'t: {", ".join(sorted(extra))}.')
    return issues


_PAGE_NUMBER_RES = (
    re.compile(r"(?:seite|page|slide|folie)\s*(\d{1,3})\s*$", re.IGNORECASE),
    re.compile(r"^\s*(\d{1,3})\s*(?:/|of|von)\s*(\d{1,3})\s*$", re.IGNORECASE),
)


def _pagination_issues(slides: list[dict]) -> list[str]:
    """B17: page numbers on a section's slides count up by one, and an "N / M" number never exceeds its total. Each
    section's slides are numbered on their own ("Seite 01" on every first slide, confirmed 2026-11-03)."""
    found = []
    for slide in slides:
        number = total = None
        for text in slide["pageTexts"]:
            for pattern in _PAGE_NUMBER_RES:
                if m := pattern.search(text):
                    number = int(m.group(1))
                    total = int(m.group(2)) if m.lastindex and m.lastindex > 1 else None
                    break
            if number is not None:
                break
        found.append((number, total))
    numbered = [(i, n, t) for i, (n, t) in enumerate(found, start=1) if n is not None]
    issues = [f"Slide {i} is numbered {n} of {t}." for i, n, t in numbered if t is not None and n > t]
    for (i1, n1, _), (i2, n2, _) in pairwise(numbered):
        if n2 - n1 != i2 - i1:
            issues.append(f"Page numbers jump from {n1} on slide {i1} to {n2} on slide {i2}.")
    return issues


# Rules from the "Slide rules for project-eligible agents" doc (2026-11-18). "Overarching" rules hold for every composed
# slide; "project" rules only for project-eligible (catalog) agents, i.e. this repo's custom workflow cases.
# Overarching 26: a label naming the slide's form ("CARD GRID", "PERSONA CARDS 1–3") instead of its content.
_FORM_LABEL_RE = re.compile(
    r"^(?:card|tile|panel|kpi|figure) (?:grid|row|tiles?)$|^(?:[a-z]+ )?(?:cards?|tiles?|panels?) \d+(?:\s*[–-]\s*\d+)?$",
    re.IGNORECASE,
)
# Overarching 24: scores written as digits ("4/3/3/4") instead of rating marks.
_DIGIT_SCORES_RE = re.compile(r"(?<![\d/.])[0-5](?:\s*/\s*[0-5]){2,}(?![\d/.])")
# Project 9: a block id or name ("AB-001") left on the slide.
_BLOCK_ID_RE = re.compile(r"\b[A-Z]{2}-\d{3}\b")
# Project 3: what a client-facing slide never shows — a box that is a methodology/assumptions/scope heading, a
# "Reading:" note, open items, and "n/a" for a missing value. Assumptions and exclusions are allowed on fee or contract
# sections.
_METHOD_HEADING_RE = re.compile(
    r"^(?:methodology|method|approach and method|sources and dating|sources & dating|assumptions|key assumptions"
    r"|caveats|limitations|scope|perimeter|scope and perimeter|glossary|definitions|open items|calculation)$",
    re.IGNORECASE,
)
_FEE_SECTION_RE = re.compile(r"\b(?:fee|fees|contract|pricing|price|terms)\b", re.IGNORECASE)
_OPEN_ITEM_RE = re.compile(r"\bto be confirmed\b|\binformation needed\b|\bTBC\b|^reading\s*:", re.IGNORECASE)
_NA_RE = re.compile(r"(?<![\w/])n/a(?![\w/])", re.IGNORECASE)
# Project 6: a figure (number with unit, currency or percent) on the slide must come from the section's text.
_SLIDE_FIGURE_RE = re.compile(
    r"(?:[$€£¥]|\b(?:USD|EUR|CHF|GBP)\s?)(\d+(?:[.,']\d+)*)|(\d+(?:[.,']\d+)*)\s?(?:%|bn\b|billion\b|m\b|million\b|k\b)",
    re.IGNORECASE,
)
BOLD_PER_SLIDE = 3
WORD_EXEC_SUMMARY_PAGES = 2


def _figure_value(raw: str) -> float | None:
    try:
        return float(raw.replace(",", "").replace("'", ""))
    except ValueError:
        return None


def _decimals(raw: str) -> int:
    raw = raw.replace(",", "").replace("'", "")
    return len(raw.split(".")[1]) if "." in raw else 0


def _invented_figures(layout_texts: list[str], source_text: str) -> list[str]:
    """Figures on the slide whose value appears nowhere in the section's text, allowing the slide to round a figure
    (12.34% in the text shown as 12.3% or 12%)."""
    known = [v for raw in _NUMBER_RE.findall(source_text) if (v := _figure_value(raw)) is not None]
    invented = []
    for text in layout_texts:
        for m in _SLIDE_FIGURE_RE.finditer(text):
            raw = m.group(1) or m.group(2)
            value = _figure_value(raw)
            if value is None:
                continue
            places = _decimals(raw)
            if not any(round(k, places) == value for k in known):
                invented.append(m.group(0).strip())
    return list(dict.fromkeys(invented))


def _doc_slide_rule_issues(
    tag: str, slides: list[dict], layout_text: str, source_text: str, project_agent: bool
) -> list[str]:
    """The rules of the "Slide rules for project-eligible agents" doc that can be read off the slide's text and DOM
    without judgement. The rest of its rules are judged on the screenshot by the Slide Design review."""
    issues = []
    texts = [t for slide in slides for t in slide.get("texts", [])]
    all_text = layout_text  # every box including tables, which texts leaves out

    # Overarching 27: em-dashes are replaced by a comma, colon or parentheses (the engine fixes them, so any left is a bug)
    if dash_lines := [line for line in all_text.splitlines() if "—" in line]:
        issues.append(f'Em-dash on the slide ("{dash_lines[0][:60]}"); a comma, colon or parentheses belong there.')
    # Overarching 24
    if m := _DIGIT_SCORES_RE.search(all_text):
        issues.append(f'Scores written as digits ("{m.group(0)}") instead of rating marks.')
    # Overarching 26
    for text in dict.fromkeys(t for t in texts if _FORM_LABEL_RE.match(t.strip())):
        issues.append(f'Label names the form, not the content ("{text}").')
    # Overarching 10: at most one bold phrase per text block and three per slide, outside the title
    for number, slide in enumerate(slides, start=1):
        where = f" on slide {number}" if len(slides) > 1 else ""
        runs = slide.get("boldRuns", [])
        for box in runs:
            if box["runs"] > 1:
                issues.append(f'Text block "{box["text"]}" has {box["runs"]} bold phrases{where} (one at most).')
        total = sum(box["runs"] for box in runs)
        if total > BOLD_PER_SLIDE:
            issues.append(f"{total} bold phrases{where} outside the title ({BOLD_PER_SLIDE} at most per slide).")
    # Overarching 7 / project 4: the Executive Summary is one slide. A Word document's may run over two pages (confirmed
    # 2026-12-06), its cover page not counted.
    content_slides = [slide for slide in slides if not slide.get("cover")]
    if any(slide.get("doc") for slide in slides):
        if "executive summary" in tag.lower() and len(content_slides) > WORD_EXEC_SUMMARY_PAGES:
            issues.append(
                f"Executive Summary runs over {len(content_slides)} pages; it must fit on {WORD_EXEC_SUMMARY_PAGES}."
            )
    elif "executive summary" in tag.lower() and len(content_slides) > 1:
        issues.append(f"Executive Summary runs over {len(content_slides)} slides; it must be one slide.")
    # Project 5: market sizing always has its bar chart
    if "market siz" in tag.lower() and not any(slide.get("hasChart") for slide in slides):
        issues.append("Market sizing section has no chart; it always shows a bar chart, even with two values.")

    if not project_agent:
        return issues
    # Project 9
    if m := _BLOCK_ID_RE.search(all_text):
        issues.append(f'Block id "{m.group(0)}" shown on the slide.')
    # Project 3: client-facing only
    fee_section = bool(_FEE_SECTION_RE.search(tag))
    for text in dict.fromkeys(texts):
        stripped = text.strip().rstrip(":")
        if _METHOD_HEADING_RE.match(stripped) and not (fee_section and "assumption" in stripped.lower()):
            issues.append(f'Not client-facing: a "{stripped}" block on the slide.')
        elif m := _OPEN_ITEM_RE.search(text):
            issues.append(f'Not client-facing: open item or reading note on the slide ("{m.group(0)}" in "{text[:60]}").')
    if m := _NA_RE.search(all_text):
        issues.append(f'Not client-facing: a missing value shown as "{m.group(0)}" instead of leaving the row out.')
    # Project 6: no made-up figures
    if invented := _invented_figures(all_text.splitlines(), source_text):
        shown = ", ".join(invented[:5]) + (f" and {len(invented) - 5} more" if len(invented) > 5 else "")
        issues.append(f"Figures on the slide that the section's text doesn't have: {shown}.")
    return issues


@dataclass
class DeckRecord:
    """What check_sections() gathers across sections for the deliverable-level checks."""

    slides: list[tuple[str, list[dict]]]  # (section tag, its slide facts)
    source_names: list[str]  # every source title and sources-box text, for D3
    click_section: object | None = None  # first section with citations, for the D2 click-through


def _font_shrink_issues(deck: DeckRecord) -> list[tuple[str, str]]:
    """B2: slide titles and sources keep the template's font size. The template's size isn't readable from the page,
    so the most common size across the deliverable's slides stands in for it; a box well below it was shrunk to fit."""
    issues = []
    for role, label in (("header", "Slide title"), ("sources", "Sources line")):
        sizes = [
            (tag, number, box["font"])
            for tag, slides in deck.slides
            for number, slide in enumerate(slides, start=1)
            for box in ([slide["header"]] if role == "header" and slide["header"] else slide.get(role) or [])
            if role != "header" or box
        ]
        sizes = [(tag, number, size) for tag, number, size in sizes if size]
        if len(sizes) < 3:
            continue
        usual = Counter(size for _, _, size in sizes).most_common(1)[0][0]
        for tag, number, size in sizes:
            if size < usual * FONT_SHRINK_RATIO:
                issues.append((tag, f"{label} on slide {number} is set at {size:g}px, smaller than the usual {usual:g}px — shrunk to fit instead of shortened."))
    return issues


def _section_failure_diagnostics(
    page, index: int, tag: str, error: Exception, started_after_s: float, failed_after_s: float
) -> tuple[str | None, Path | None]:
    """Logs everything needed to explain a crashed section check — the full traceback, the repo-code step that
    raised, and which sections were open at that moment — and captures the page as it was. A check that timed out
    has usually lost its element (another section's open view replaced it, seen on first visits only, 2026-11-10),
    which the open-section state at failure time shows. Returns (step, screenshot path); never raises."""
    step = None
    with contextlib.suppress(Exception):
        frames = [
            f
            for f in traceback.extract_tb(error.__traceback__)
            if f.filename.startswith(str(config.ROOT_DIR)) and "/.venv/" not in f.filename
        ]
        if frames:
            step = f"{frames[-1].name}() at {Path(frames[-1].filename).name}:{frames[-1].lineno}"

    state = "page state unavailable"
    with contextlib.suppress(Exception):
        state = page.evaluate(
            """(index) => {
                const sections = [...document.querySelectorAll('.storyline-section')];
                const open = sections.flatMap((s, i) => s.querySelector('[data-layout-content="true"]') ? [i + 1] : []);
                const target = sections[index - 1];
                const tab = target?.querySelector('[role="tab"][aria-selected="true"]')?.textContent?.trim();
                const dialogs = document.querySelectorAll('[role="dialog"], [role="tooltip"]').length;
                return `${sections.length} section(s); open: [${open.join(', ') || 'none'}]; this section `
                    + (target ? `present, selected tab: ${tab || 'none'}` : 'GONE')
                    + `; dialogs/tooltips: ${dialogs}; generating: `
                    + !![...document.querySelectorAll('button')].find(b => /Cancel generation/.test(b.textContent));
            }""",
            index,
        )

    screenshot = None
    with contextlib.suppress(Exception):
        EVIDENCE_ASSETS_DIR.mkdir(exist_ok=True)
        screenshot = EVIDENCE_ASSETS_DIR / f"{uuid.uuid4().hex}.png"
        page.screenshot(path=str(screenshot), full_page=True)
        trim_whitespace(screenshot)
    if screenshot is not None and not screenshot.is_file():
        screenshot = None

    trace = "".join(traceback.format_exception(error)).rstrip()
    _log(
        f"Section check failed: section {index} ({tag}) in {step or 'unknown step'} — started {started_after_s:.1f}s "
        f"into the deliverable's checks, failed after {failed_after_s:.1f}s; {state}; url {page.url}; "
        f"screenshot {screenshot or 'not captured'}\n{trace}"
    )
    return step, screenshot


def check_sections(page, jobs: list[ReviewJob], case_info: dict | None = None) -> dict:
    from pages.deliverable_page import DeliverablePage

    case_info = case_info or {}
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
    deck = DeckRecord(slides=[], source_names=[])
    checks_started = time.monotonic()
    for index, section in enumerate(deliverable_page.sections(), start=1):
        section_started = time.monotonic()
        try:
            _check_one_section(section, checks, jobs, section_texts, deck, bool(case_info.get("project_agent")))
        except Exception as e:
            try:
                tag = section.tag
            except Exception:
                tag = f"Section {index}"
            step, screenshot = _section_failure_diagnostics(
                page, index, tag, e, section_started - checks_started, time.monotonic() - section_started
            )
            checks[section_error_key].append(
                (
                    tag,
                    f"Section check failed{f' in {step}' if step else ''}: {type(e).__name__}: "
                    f"{str(e).splitlines()[0][:200]}",
                    screenshot,
                )
            )

    if _check_enabled("slide_rules"):
        for tag, issue in _font_shrink_issues(deck):
            checks["slide_rules"].append((tag, issue, None))

    if _check_enabled("sources"):
        document_path = case_info.get("document_path")
        if document_path:
            # D3: the uploaded document shows up among the deliverable's sources
            stem = Path(document_path).stem.lower()
            if not any(stem in name.lower() or "input document" in name.lower() for name in deck.source_names):
                checks["sources"].append(
                    (WHOLE_DELIVERABLE_PSEUDO_TAG, f'The uploaded document "{Path(document_path).name}" isn\'t listed in any section\'s sources.', None)
                )
        if deck.click_section is not None:
            # D2: one click per deliverable — opening a source works
            try:
                issue = deck.click_section.source_click_issue()
            except Exception as e:
                issue = f"Source click-through check failed: {type(e).__name__}: {str(e).splitlines()[0][:200]}"
            if issue:
                checks["sources"].append((deck.click_section.tag, issue, None))

    if section_texts and _check_enabled("deliverable_coherence"):
        jobs.append(
            ReviewJob(
                kind="deliverable_coherence",
                checks=checks,
                tag=WHOLE_DELIVERABLE_PSEUDO_TAG,
                sections=section_texts,
            )
        )
    client = case_info.get("client")
    if section_texts and client and _check_enabled("client_facts"):
        jobs.append(
            ReviewJob(
                kind="client_facts",
                checks=checks,
                tag=WHOLE_DELIVERABLE_PSEUDO_TAG,
                sections=section_texts,
                client=client,
            )
        )
    brief = case_info.get("brief")
    if section_texts and brief and _check_enabled("brief_fidelity"):
        jobs.append(
            ReviewJob(
                kind="brief_fidelity",
                checks=checks,
                tag=WHOLE_DELIVERABLE_PSEUDO_TAG,
                sections=section_texts,
                brief=brief,
                scope=case_info.get("scope") or {},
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


# The judgement rules of the "Slide rules for project-eligible agents" doc (2026-11-18) that the Slide Rules check
# can't read off the DOM: the overarching rules 1-9, 11, 13, 14, 16-23 and the look rules of project rule 9. Layout
# defects (overlap, cut-off text) are the Layout check's, so they're left out here.
SLIDE_DESIGN_SYSTEM_PROMPT = (
    "You are checking a screenshot of one section of an auto-generated consulting deck (one or more slides) against "
    "the deck's slide design rules. Judge only the slides themselves, not the app chrome around them (sidebar, tabs, "
    "toolbar, the layout-template buttons above the slide). Flag a rule only when the slide clearly breaks it:\n"
    "- One structure per set of items: the same items (trends, companies, options) appear twice on a slide, or "
    "again on a later slide of the section, instead of once in one table with their scores and statuses as marks "
    "inside it. Allowed: a drawing of the items (tree, waterfall, chart, 2x2) beside one table that adds owners, "
    "dates or an assessment.\n"
    "- One reading path: columns side by side and rows stacked on the same slide; a band of figures across the top "
    "of columns of another kind; a block above columns that spans half of two columns.\n"
    "- Position implies relationship: blocks in one row or column that are about different subjects.\n"
    "- Proximity: a label sitting nearer another block than the one it names; a note not directly under the block "
    "it qualifies.\n"
    "- Parallel columns: when each column is one entity (a bank, a persona), its figures aren't inside its own "
    "column, or the columns don't show the same figures in the same order.\n"
    "- Conclusion beneath: a conclusion or next steps placed as an extra column beside parallel columns instead of "
    "one line or block beneath them.\n"
    "- Executive summary: an executive summary that isn't three full-width blocks stacked, each a bold one-sentence "
    "message with three bullets, or that has figure tiles, columns or a side panel.\n"
    "- One focal point: two or more elements competing for the eye (two highlighted series, several accent-coloured "
    "bars), or a highlighted element that doesn't prove the title.\n"
    "- Colour has one meaning: the accent used on anything but the focal point; red/amber/green used for anything "
    "but status; a loss in the colour of a gain; a series changing colour between slides; decorative colour.\n"
    "- One container style: cards and panels mixed, a box inside a box, a dark or accent-filled panel with light "
    "text, a column header drawn as a dark filled band (it should be a caps label over a thin rule), or a banner "
    "repeating the title.\n"
    "- A box fits its content: a box or card more than a third empty.\n"
    "- Columns start on one line: side-by-side columns starting at different heights, or a column whose header "
    "isn't at its top.\n"
    "- Main message first: the block carrying the title's message isn't the left column or top band.\n"
    "- A chart earns its place: a chart of fewer than three data points (except a market sizing chart, which may "
    "have two), or a chart whose values are all about the same.\n"
    "- Big numbers: more than one row of figure tiles on a slide, or figure tiles set larger than the title.\n"
    "- Same data, same treatment: scores not drawn as Harvey balls, statuses not as status dots, shares not as a "
    "doughnut, or the same kind of data drawn two different ways in the section.\n"
    "- Every visual encoding explained: rating marks with no scale key in the section, colour tags or icons with no "
    "legend.\n"
    "- Every element carries information: a grid of cards each holding only a word or two and an icon; a company "
    "logo more than once on a slide.\n"
    "- Slides never repeat: a later slide of the section showing what an earlier one already shows.\n"
    '- Figure tiles carry input figures: a tile counting the slide\'s own items ("5 divisions") or stating the '
    'method\'s settings ("scale 1-5").\n'
    "- Takeaway: a takeaway line that repeats the title.\n"
    "Do NOT flag: a matrix, chart or diagram of the items beside cards or a table that add detail on them (allowed "
    "by the first rule); figure tiles because they restate or derive from each other; cards with a thin accent "
    "border beside a shaded chart (that is one container style); a note whose topic you'd have placed elsewhere. "
    "When in doubt, don't flag (a manual trial on 2026-11-18 found those flags weak).\n"
    "Section being reviewed: {tag}. Do not explain your reasoning, and do not describe things that follow the rules. "
    'If no rule is clearly broken, your entire response must be just the word "OK" and nothing else. If one is, '
    "list each problem in one short sentence naming the rule and, when there are several slides, the slide number, "
    "and do not include the word OK anywhere in your response."
)


def review_slide_design(image_path: Path, tag: str) -> str | None:
    verdict = run_claude(
        f"Check this screenshot against the slide design rules: {image_path}",
        SLIDE_DESIGN_SYSTEM_PROMPT.replace("{tag}", tag),
        timeout=180,
    )
    return _verdict_issue(verdict, "slide design review unavailable (claude CLI failed or timed out)")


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
            # with a deliverable URL it did start: generation or the revisit failed, and the error says which
            doesnt = f"{'Failed' if case.get('deliverable_url') else 'Failed to start'}: {(case.get('error') or '')[:200]}"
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
    "slide_rules": [
        "Verify the slide's title makes the same point as the section title: most of its words come from the "
        "section title and subtitle, and it has no figure the section doesn't",
        "Verify page numbers on a section's slides count up by one and never exceed their total",
        "Verify slide titles and sources lines aren't shrunk below the deliverable's usual font size for them",
        "Verify there are no em-dashes on the slide",
        "Verify scores aren't written as digits (\"4/3/3/4\") and no label names the form (\"CARD GRID\")",
        "Verify each text block has at most one bold phrase and each slide at most three, outside the title",
        "Verify the Executive Summary is one slide and a market sizing section has its chart",
        "Custom workflows (project-eligible agents): verify the slide is client-facing (no methodology, "
        "assumptions, scope or glossary block, no \"Reading:\" note or open item, no \"n/a\"), shows no block id "
        "(\"AB-001\") and has no figure the section's text doesn't",
    ],
    "slide_design": [
        "Verify (via AI review of a screenshot) the slides follow the design rules: one structure per set of "
        "items, one reading path, one focal point, one meaning per colour, one container style, no box more than "
        "a third empty, columns starting on one line, main message first, charts of three or more points, one row "
        "of figure tiles, the same data drawn the same way, scale keys and legends, no decorative card grids, no "
        "slide repeating another, and no takeaway repeating the title",
    ],
    "sources": [
        "Verify a section that states figures cites a source (a citation or a filled sources box)",
        "Verify no source is listed twice in a section's sources panel and every source has a name",
        "Verify the slide's sources box isn't empty when the section cites sources, and holds no stray mark",
        "Verify the uploaded document appears in the deliverable's sources (document-based types)",
        "Click one source per deliverable and verify it opens (a 404, 410 or 5xx answer is a broken link)",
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
        'text (e.g. "Click to add text", "Lorem ipsum", "Column 1", "[Series 2]", "[Player]")',
        'Verify no figure is left as "not supplied in brief", "unverified estimate", "TBD" or "[insert …]", and no '
        "chart shows a placeholder label",
    ],
    "section_coherence": [
        "Verify (via AI text review of each section's Content and Layout tabs) no pipeline internals leaked "
        "into client-facing text — raw JSON, markdown/code syntax, template variables, agent or node names, "
        "the agent talking about itself or its instructions, error messages",
        "Verify each section makes logical sense: no conclusions that don't follow, no figures impossible on "
        "their face, no self-contradictions, no prose sentences cut off mid-thought",
        "Verify the section title states the section's point rather than a topic label, and no figure the "
        'section relies on is shown as "n/a" or left blank',
        "Every finding must quote the offending text verbatim — findings whose quote isn't in the section are "
        "discarded",
    ],
    "deliverable_coherence": [
        "Verify (via AI text review of all sections together) the sections don't contradict each other on "
        "figures, dates, assessments or recommendations",
        "Verify entities are named consistently, sections don't duplicate each other, nothing refers to an "
        "analysis that isn't there, and the conclusion follows from the earlier sections",
        "Verify the recommendation is stated up front, the plan implements the recommended option with the same "
        "parameters throughout, and no plan or 'latest' period is already in the past",
        "Every finding must quote the offending text verbatim — findings whose quotes aren't in the "
        "deliverable are discarded",
    ],
    "client_facts": [
        "Verify (via AI text review of all sections together) the deliverable's statements about the client "
        "(ownership, leadership, structure, latest reported figures, recent corporate events) agree with the "
        "client's facts file — current facts researched with web search from official sources, re-researched "
        f"once older than {client_facts.MAX_AGE_DAYS} days",
        "Flag a wrong fact, or an older value presented as the latest one; statements the facts file doesn't "
        "cover aren't judged",
        "Every finding must quote the offending text verbatim and names the verified fact and its source",
    ],
    "brief_fidelity": [
        "Verify (via AI text review of all sections against the brief and its scope fields) the deliverable "
        "doesn't alter or contradict anything the brief states",
        "Verify every load-bearing part of the brief (an expected output, a scope item, a requested analysis) "
        "is addressed somewhere",
        "Every finding must quote its evidence verbatim (the deliverable, or the brief for an ignored input)",
    ],
    "confidence": [
        "Verify the section has an AI confidence grade",
        "Verify hovering the confidence rating shows a generated comment",
    ],
    "tag_title": [
        'Verify the section shows its type tag (e.g. "Market Sizing")',
        "Verify the section's title is distinct from its tag, not left unset",
        f"Verify the title is shorter than {TITLE_FAIL_WORDS} words",
    ],
    "subtitle": [
        "Verify the section shows a one-line subtitle under its title",
        "Verify the subtitle doesn't repeat the title",
    ],
    "header": [
        "Verify the deliverable's full name appears in the panel header",
        "Verify the panel header shows when the deliverable was last updated",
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


def _case_info(case: dict) -> dict:
    """What the deliverable-level checks need to know about a case beyond its page: the brief it was generated from
    (with the dataset brief's scope fields and client when it is one) and its uploaded document."""
    question = case.get("question") or ""
    brief = brief_for_question(question)
    return {
        "client": brief.client if brief else None,
        "brief": "" if question.startswith("(default") else question,
        "scope": dict(brief.extra_fields) if brief else {},
        "document_path": case.get("document_path"),
        # custom workflows are built from catalog (project-eligible) agents, whose slides are client-facing
        "project_agent": case.get("type_label", "").startswith("Custom workflow:"),
    }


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
                    status, checks = collect_checks(page, case["deliverable_url"], jobs, _case_info(case))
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
                except GenerationFailed as e:
                    _log(f"Visit: {case['type_label']} — {e}")
                    case["status"] = "failed"
                    case["error"] = str(e)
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


def main() -> int:
    global ONLY_CHECKS, STRICT_CONTENT_LAYOUT, SKIP_JIRA, AD_HOC, APPENDIX_ONLY

    dry_run = "--dry-run" in sys.argv[1:]
    STRICT_CONTENT_LAYOUT = "--strict-content-layout" in sys.argv[1:]
    SKIP_JIRA = "--skip-jira" in sys.argv[1:]
    AD_HOC = "--ad-hoc" in sys.argv[1:]
    APPENDIX_ONLY = "--appendix-only" in sys.argv[1:]
    dry_run = dry_run or AD_HOC or APPENDIX_ONLY

    only_arg = next((a for a in sys.argv[1:] if a.startswith("--only-checks=")), None)
    if only_arg:
        ONLY_CHECKS = set(only_arg.split("=", 1)[1].split(","))
        unknown = ONLY_CHECKS - {key for _, key in CHECK_ORDER}
        if unknown:
            print(f"--only-checks: unknown check(s) {sorted(unknown)} — valid: {[k for _, k in CHECK_ORDER]}", file=sys.stderr)
            return 2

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

        refresh_stale_client_facts(review_jobs)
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
