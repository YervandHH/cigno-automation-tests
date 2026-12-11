"""The per-section checks run on a deliverable's page, and the deliverable-level checks built on what they gather."""

import contextlib
import re
import time
import traceback
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from utils import config, content_coherence
from utils.deliverable_qa import slide_rules
from utils.deliverable_qa.common import (
    CHECK_ORDER,
    HEADER_PSEUDO_TAG,
    PER_SECTION_CHECK_KEYS,
    TITLE_FAIL_WORDS,
    WHOLE_DELIVERABLE_PSEUDO_TAG,
    check_enabled,
    log,
    new_checks,
)
from utils.deliverable_qa.review_jobs import ReviewJob
from utils.deliverable_qa.screenshots import new_evidence_path, screenshot_section, settle_before_screenshot
from utils.report_doc import CLAUDE_AVAILABLE, trim_whitespace


@dataclass
class DeckRecord:
    """What check_sections() gathers across sections for the deliverable-level checks."""

    slides: list[tuple[str, list[dict]]]  # (section tag, its slide facts)
    source_names: list[str]  # every source title and sources-box text, for D3
    click_section: object | None = None  # first section with citations, for the D2 click-through


def _dedupe_issues(issues: list[str]) -> list[str]:
    counts = Counter(issues)
    return [f"{text} (×{n})" if n > 1 else text for text, n in counts.items()]


def _check_one_section(
    section,
    checks: dict,
    jobs: list[ReviewJob],
    section_texts: list[content_coherence.SectionText],
    deck: DeckRecord,
    project_agent: bool = False,
) -> None:
    from pages.deliverable_page import FIGURE_RE, UNFILLED_FIGURE_RE, _is_placeholder_text

    tag = section.tag
    title = section.title
    tag_missing_issue = section.tag_missing_issue() if check_enabled("tag_title") else None
    tag_title_issue = section.tag_title_issue() if check_enabled("tag_title") else None
    title_length_issue = None
    if check_enabled("tag_title") and len(title.split()) >= TITLE_FAIL_WORDS:
        title_length_issue = (
            f"Title runs {len(title.split())} words ({TITLE_FAIL_WORDS} or more) — a paragraph used as a title, not "
            "an action title."
        )
    confidence_issue = section.confidence_issue() if check_enabled("confidence") else None
    confidence_comment_issue = section.confidence_comment_issue() if check_enabled("confidence") else None
    subtitle_issue = section.subtitle_issue() if check_enabled("subtitle") else None

    section.expand()

    content_issues = _dedupe_issues(section.content_issues()) if check_enabled("content") else []
    layout_issues = _dedupe_issues(section.layout_issues()) if check_enabled("layout") else []
    placeholder_issues = _dedupe_issues(section.placeholder_issues()) if check_enabled("placeholder") else []
    geometry_issues = (
        _dedupe_issues(section.layout_geometry_issues() + section.layout_chart_issues())
        if check_enabled("layout_geometry")
        else []
    )

    has_layout_content = section.locator.locator('[data-layout-content="true"]').count() > 0
    want_visual_review = check_enabled("layout") and CLAUDE_AVAILABLE and has_layout_content
    want_design_review = check_enabled("slide_design") and CLAUDE_AVAILABLE and has_layout_content

    content_text = layout_text = ""
    if any(check_enabled(key) for key in ("placeholder", "sources", "slide_rules")) or (
        CLAUDE_AVAILABLE
        and any(
            check_enabled(key)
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
    want_match_review = (
        check_enabled("content_layout_match") and CLAUDE_AVAILABLE and bool(content_text and layout_text)
    )
    want_coherence_review = check_enabled("section_coherence") and bool(content_text or layout_text)
    if any(check_enabled(key) for key in ("deliverable_coherence", "client_facts", "brief_fidelity")) and content_text:
        section_texts.append(content_coherence.SectionText(tag=tag, title=title, content=content_text))

    slides = section.slide_facts() if any(check_enabled(k) for k in ("placeholder", "sources", "slide_rules")) else []
    citations = section.citation_count() if (check_enabled("sources") or want_match_review) else 0
    source_rows = section.source_rows() if citations else []
    source_titles = list(dict.fromkeys(row for row in source_rows if row))

    if check_enabled("placeholder"):
        # C4: a figure left as "not supplied in brief" / "TBD" / "[insert …]"; B10/B12: placeholder chart labels
        for match in dict.fromkeys(m.group(0) for m in UNFILLED_FIGURE_RE.finditer(f"{content_text}\n{layout_text}")):
            placeholder_issues.append(f'Unfilled figure: "{match}" where a value or a labelled estimate belongs.')
        for label in dict.fromkeys(t for slide in slides for t in slide["chartTexts"] if _is_placeholder_text(t)):
            placeholder_issues.append(f'Chart shows a placeholder label ("{label}").')

    sources_issues: list[str] = []
    if check_enabled("sources"):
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
    if check_enabled("slide_rules") and slides:
        # a Word document's cover page isn't the section's own first page
        first = next((slide for slide in slides if not slide.get("cover")), slides[0])
        slide_issues += slide_rules.title_fidelity_issues(first, title, section.subtitle, content_text)
        slide_issues += slide_rules.pagination_issues(slides)
        slide_issues += slide_rules.doc_slide_rule_issues(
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
        screenshot = new_evidence_path()
        page.screenshot(path=str(screenshot), full_page=True)
        trim_whitespace(screenshot)
    if screenshot is not None and not screenshot.is_file():
        screenshot = None

    trace = "".join(traceback.format_exception(error)).rstrip()
    log(
        f"Section check failed: section {index} ({tag}) in {step or 'unknown step'} — started {started_after_s:.1f}s "
        f"into the deliverable's checks, failed after {failed_after_s:.1f}s; {state}; url {page.url}; "
        f"screenshot {screenshot or 'not captured'}\n{trace}"
    )
    return step, screenshot


def check_sections(page, jobs: list[ReviewJob], case_info: dict | None = None) -> dict:
    from pages.deliverable_page import DeliverablePage

    case_info = case_info or {}
    checks = new_checks()

    deliverable_page = DeliverablePage(page)
    if check_enabled("header"):
        try:
            for issue in deliverable_page.header_issues():
                checks["header"].append((HEADER_PSEUDO_TAG, issue, None))
        except Exception as e:
            checks["header"].append((HEADER_PSEUDO_TAG, f"Header check failed: {type(e).__name__}: {e}", None))

    section_error_key = next((key for _, key in CHECK_ORDER if check_enabled(key)), "content")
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

    if check_enabled("slide_rules"):
        for tag, issue in slide_rules.font_shrink_issues(deck.slides):
            checks["slide_rules"].append((tag, issue, None))

    if check_enabled("sources"):
        document_path = case_info.get("document_path")
        if document_path:
            # D3: the uploaded document shows up among the deliverable's sources
            stem = Path(document_path).stem.lower()
            if not any(stem in name.lower() or "input document" in name.lower() for name in deck.source_names):
                checks["sources"].append(
                    (
                        WHOLE_DELIVERABLE_PSEUDO_TAG,
                        f"The uploaded document \"{Path(document_path).name}\" isn't listed in any section's sources.",
                        None,
                    )
                )
        if deck.click_section is not None:
            # D2: one click per deliverable — opening a source works
            try:
                issue = deck.click_section.source_click_issue()
            except Exception as e:
                issue = f"Source click-through check failed: {type(e).__name__}: {str(e).splitlines()[0][:200]}"
            if issue:
                checks["sources"].append((deck.click_section.tag, issue, None))

    if section_texts and check_enabled("deliverable_coherence"):
        jobs.append(
            ReviewJob(
                kind="deliverable_coherence",
                checks=checks,
                tag=WHOLE_DELIVERABLE_PSEUDO_TAG,
                sections=section_texts,
            )
        )
    client = case_info.get("client")
    if section_texts and client and check_enabled("client_facts"):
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
    if section_texts and brief and check_enabled("brief_fidelity"):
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
        path = new_evidence_path()
        settle_before_screenshot(page)
        page.screenshot(path=str(path), full_page=True)
        trim_whitespace(path)
        checks["all_pass_screenshot"] = path

    return checks
