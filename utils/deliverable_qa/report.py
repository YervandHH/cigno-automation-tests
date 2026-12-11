"""The HTML QA report built from the collected cases: workflow, deliverable-check, grounding and chat tables, the
screenshot-evidence appendix, Jira bugs and the trend against the previous report."""

import html
import re
import sys
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

from utils import client_facts, config, grounding, jira, qa_report
from utils.deliverable_qa.common import (
    CHECK_ORDER,
    EMPTY_CHECKS,
    MAX_WAIT_SECONDS,
    TITLE_FAIL_WORDS,
    check_enabled,
    format_cost,
    format_duration,
    options,
)
from utils.qa_report import BROKEN, NOT_TESTED, PARTIAL, WORKS, Item
from utils.report_doc import image_to_data_uri, load_chat_results, render_case_shot_grid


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
            doesnt = (
                f"{'Failed' if case.get('deliverable_url') else 'Failed to start'}: {(case.get('error') or '')[:200]}"
            )
            items.append(Item(type_label, BROKEN, doesnt, severity="S1"))
            rows.append([label_cell, input_used, "Failed", "n/a", "n/a", "", doesnt, "S1", ""])
            continue

        if status == "still_generating":
            elapsed = case.get("generation_seconds")
            elapsed_text = (
                f"generating for {format_duration(elapsed)} so far"
                if elapsed is not None
                else "generation time unknown"
            )
            doesnt = (
                f"Still generating after the collector's {MAX_WAIT_SECONDS}s wait ({elapsed_text}; "
                "may just be slow — not confirmed broken)."
            )
            details_label = (
                f"Still generating ({format_duration(elapsed)})" if elapsed is not None else "Still generating"
            )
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
            details_bits.append(format_duration(case["generation_seconds"]))
        if case.get("generation_cost") is not None:
            details_bits.append(format_cost(case["generation_cost"]))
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
        'Verify scores aren\'t written as digits ("4/3/3/4") and no label names the form ("CARD GRID")',
        "Verify each text block has at most one bold phrase and each slide at most three, outside the title",
        "Verify the Executive Summary is one slide and a market sizing section has its chart",
        "Custom workflows (project-eligible agents): verify the slide is client-facing (no methodology, "
        'assumptions, scope or glossary block, no "Reading:" note or open item, no "n/a"), shows no block id '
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
        "Flag only a genuine topic mismatch — not normal summarization, rewording, or dropped detail",
    ],
    "content_layout_match_strict": [
        "Verify (via AI text review) the Layout tab's rendered text contextually matches "
        "the whole section: its title, subtitle, Content tab body and source titles",
        "Flag contradicted facts, hallucinated claims not grounded in the section, a changed "
        "main point/conclusion, or a slide source label matching none of the section's "
        "sources — not normal summarization or rewording",
    ],
    "placeholder": [
        'Verify the title isn\'t unfilled template boilerplate (e.g. "Section title", "Untitled")',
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
    if key == "content_layout_match" and options.strict_content_layout:
        key = "content_layout_match_strict"
    bullets = "".join(f"<li>{item}</li>" for item in _WHAT_WAS_TESTED[key])
    return f"<ul style='margin:0;padding-left:16px;'>{bullets}</ul>"


def build_deliverable_items_and_rows(cases: list[dict]) -> tuple[list[Item], list[list]]:
    items, rows = [], []

    for label, key in CHECK_ORDER:
        if not check_enabled(key):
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
            meta_parts.append(f"Generation time: {format_duration(case['generation_seconds'])}")
        if case.get("generation_cost") is not None:
            meta_parts.append(f"Generation cost: {format_cost(case['generation_cost'])}")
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
    if options.skip_jira or not config.JIRA_PROJECT_KEYS:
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
    chat_sections = None if options.ad_hoc else load_chat_results()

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
    history = {"date": None, "journey_status": {}, "open_issues": {}} if options.ad_hoc else qa_report.load_history()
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
        jira_rows={} if options.appendix_only else build_jira_rows(),  # no Jira section to fill
        infra_errors=infra_errors(cases),
        appendix_only=options.appendix_only,
    )
    evidence_html = build_evidence_appendix_html(cases, chat_sections)
    report_html = qa_report.build_report_html(ctx, open_issues_log, newly_broken, still_open, fixed, evidence_html)
    output_path.write_text(report_html, encoding="utf-8")

    if not dry_run:
        qa_report.save_pending_history(today, current_journey_status, open_issues_log)

    return newly_broken, still_open, fixed
