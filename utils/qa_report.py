"""The Daily QA Report's HTML (build_report_html, styled by qa_report_head.html) and its issue history.

A report run stages today's journey status and open issues to qa-report-pending-history-<env>.json; only
scripts/commit_qa_history.py, run once a person has reviewed the report, promotes it to qa-report-history-<env>.json,
which the next report's trend and newly-broken/fixed diff compare against.
"""

import html
import itertools
import json
from dataclasses import dataclass, field
from pathlib import Path

from utils import config
from utils.report_doc import image_to_data_uri

REPORT_HEAD_PATH = Path(__file__).parent / "qa_report_head.html"

LOGO_PATH = Path(__file__).parent / "assets" / "cigno-logo.png"
_LOGO_DATA_URI = image_to_data_uri(LOGO_PATH)

FAVICON_PATH = Path(__file__).parent / "assets" / "cigno-favicon.png"
_FAVICON_DATA_URI = image_to_data_uri(FAVICON_PATH)

HISTORY_PATH = config.ROOT_DIR / f"qa-report-history-{config.ENV}.json"
PENDING_HISTORY_PATH = config.ROOT_DIR / f"qa-report-pending-history-{config.ENV}.json"

WORKS, PARTIAL, BROKEN, NOT_TESTED = "WORKS", "PARTIAL", "BROKEN", "NOT TESTED"
_STATUS_RANK = {WORKS: 0, PARTIAL: 1, BROKEN: 2}

JOURNEYS = ("Chat", "Workflow generation", "Deliverable", "Document grounding")

_ALLURE_SEVERITY_TO_S = {"blocker": "S1", "critical": "S1", "normal": "S2", "minor": "S3", "trivial": "S3"}


def severity_from_allure(label: str | None) -> str:
    return _ALLURE_SEVERITY_TO_S.get((label or "").lower(), "S2")


@dataclass
class Item:
    label: str
    status: str
    note: str = ""
    severity: str | None = None
    ticket: str = ""


@dataclass
class Issue:
    key: str
    journey: str
    description: str
    severity: str
    ticket: str = ""
    open_since: str = ""


def worst_status(statuses: list[str]) -> str:
    ranked = [s for s in statuses if s in _STATUS_RANK]
    if not ranked:
        return NOT_TESTED
    return max(ranked, key=lambda s: _STATUS_RANK[s])


def issue_key(journey: str, label: str) -> str:
    # Not the description: grouped rows ("14 issue(s) found — e.g. …") reword it every run, which made the
    # same open issue show up as both fixed and newly broken.
    return f"{journey}::{label}"


def _legacy_key(key: str) -> str:
    """History written before keys dropped the description ("journey::label::description")."""
    return "::".join(key.split("::", 2)[:2])


def issues_from_items(journey: str, items: list[Item]) -> list[Issue]:
    return [
        Issue(
            key=issue_key(journey, item.label),
            journey=journey,
            description=f"{item.label}: {item.note}" if item.note else item.label,
            severity=item.severity or "S2",
            ticket=item.ticket,
        )
        for item in items
        if item.status in (PARTIAL, BROKEN)
    ]


def load_history() -> dict:
    if not HISTORY_PATH.is_file():
        return {"date": None, "journey_status": {}, "open_issues": {}}
    return json.loads(HISTORY_PATH.read_text())


def _history_payload(today: str, journey_status: dict[str, str], open_issues: list[Issue]) -> dict:
    return {
        "date": today,
        "journey_status": journey_status,
        "open_issues": {
            i.key: {
                "journey": i.journey,
                "description": i.description,
                "severity": i.severity,
                "ticket": i.ticket,
                "open_since": i.open_since,
            }
            for i in open_issues
        },
    }


def save_pending_history(today: str, journey_status: dict[str, str], open_issues: list[Issue]) -> None:
    PENDING_HISTORY_PATH.write_text(json.dumps(_history_payload(today, journey_status, open_issues), indent=2))


def commit_pending_history() -> dict | None:
    if not PENDING_HISTORY_PATH.is_file():
        return None
    payload = json.loads(PENDING_HISTORY_PATH.read_text())
    HISTORY_PATH.write_text(json.dumps(payload, indent=2))
    PENDING_HISTORY_PATH.unlink()
    return payload


def trend(previous_status: str | None, current_status: str) -> str:
    if previous_status not in _STATUS_RANK or current_status not in _STATUS_RANK:
        return "—"
    if _STATUS_RANK[current_status] < _STATUS_RANK[previous_status]:
        return "Better"
    if _STATUS_RANK[current_status] > _STATUS_RANK[previous_status]:
        return "Worse"
    return "Same"


def diff_issues(
    previous_open: dict, current_open: list[Issue], today: str
) -> tuple[list[Issue], list[Issue], list[str]]:
    # oldest last, so when several legacy keys collapse into one the earliest open_since wins
    by_age = sorted(previous_open.items(), key=lambda kv: kv[1].get("open_since") or "", reverse=True)
    previous_open = {_legacy_key(key): info for key, info in by_age}
    current_keys = {i.key for i in current_open}
    fixed = [info["description"] for key, info in previous_open.items() if key not in current_keys]

    newly_broken, still_open = [], []
    for issue in current_open:
        prior = previous_open.get(issue.key)
        if prior:
            issue.open_since = prior.get("open_since") or today
            issue.ticket = issue.ticket or prior.get("ticket", "")
            still_open.append(issue)
        else:
            issue.open_since = today
            newly_broken.append(issue)

    return newly_broken, still_open, fixed


def top_blockers(all_issues: list[Issue], max_count: int = 3) -> list[Issue]:
    order = {"S1": 0, "S2": 1, "S3": 2}
    return sorted(all_issues, key=lambda i: order.get(i.severity, 1))[:max_count]


_PILL_MAP = {
    WORKS: ("works", "Works"),
    PARTIAL: ("partial", "Partial"),
    BROKEN: ("broken", "Failed"),
    NOT_TESTED: ("not-tested", "Not tested"),
}


def _esc(value) -> str:
    return html.escape(str(value), quote=True)


def _pill(status: str) -> str:
    cls, label = _PILL_MAP.get(status.strip().upper(), ("not-tested", status))
    return f'<span class="pill {cls}">{_esc(label)}</span>'


def _sev(value: str | None) -> str:
    value = (value or "").strip()
    if value in ("S1", "S2", "S3"):
        return f'<span class="sev {value.lower()}">{value}</span>'
    return '<span class="dim">&mdash;</span>'


def _dim_or(value: str | None) -> str:
    return _esc(value) if value and str(value).strip() else '<span class="dim">&mdash;</span>'


def _truncated(value: str | None, limit: int = 150) -> str:
    text = str(value or "")
    if len(text) <= limit:
        return _esc(text)
    return (
        f'<span class="truncatable" tabindex="0" role="button" title="{_esc(text)}">{_esc(text[:limit])}&hellip;</span>'
    )


def _truncated_or_dim(value: str | None, limit: int) -> str:
    text = str(value or "").strip()
    if not text or text == "—":
        return '<span class="dim">&mdash;</span>'
    return _truncated(text, limit)


def _compact(value: str | None) -> str:
    return _truncated_or_dim(value, limit=70)


def _descriptive(value: str | None) -> str:
    return _truncated_or_dim(value, limit=220)


_fact_list_counter = itertools.count()
_pending_fact_templates: list[str] = []


def _fact_list(items: list[str] | None, noun: str) -> str:
    items = [str(i).strip() for i in (items or []) if i and str(i).strip()]
    if not items:
        return '<span class="dim">&mdash;</span>'
    if len(items) == 1:
        return _truncated(items[0], limit=220)

    trigger_id = f"facts-{next(_fact_list_counter)}"
    list_html = "<ol class='fact-list'>" + "".join(f"<li>{_truncated(i, limit=140)}</li>" for i in items) + "</ol>"
    _pending_fact_templates.append(f'<template id="{trigger_id}">{list_html}</template>')
    return (
        f'<span class="truncatable" tabindex="0" role="button" data-modal-target="{trigger_id}">'
        f"{len(items)} {noun} &mdash; view list</span>"
    )


def _fact_list_used(items: list[str] | None) -> str:
    return _fact_list(items, "used")


def _fact_list_not_used(items: list[str] | None) -> str:
    return _fact_list(items, "not used")


_JIRA_STATUS_CLASS = {
    "done": "works",
    "qa complete": "works",
    "in progress": "partial",
    "in review": "partial",
    "to do": "not-tested",
    "on hold": "broken",
}


def _jira_status_pill(status: str | None) -> str:
    cls = _JIRA_STATUS_CLASS.get((status or "").strip().lower(), "not-tested")
    return f'<span class="pill {cls}">{_esc(status or "—")}</span>'


_CELL_RENDERERS = {
    "text": _esc,
    "truncate": _truncated,
    "pill": _pill,
    "jira_status": _jira_status_pill,
    "sev": _sev,
    "dim": _dim_or,
    "compact": _compact,
    "descriptive": _descriptive,
    "facts_used": _fact_list_used,
    "facts_not_used": _fact_list_not_used,
    "raw": lambda v: v,
}


def _table(headers: list[str], rows: list[list], kinds: list[str], wide: bool = False) -> str:
    thead = "".join(f"<th>{_esc(h)}</th>" for h in headers)
    tbody = "".join(
        "<tr>" + "".join(f"<td>{_CELL_RENDERERS[k](v)}</td>" for v, k in zip(row, kinds, strict=True)) + "</tr>"
        for row in rows
    )
    cls = ' class="wide"' if wide else ""
    return f'<div class="tablewrap"><table{cls}><thead><tr>{thead}</tr></thead><tbody>{tbody}</tbody></table></div>'


def _table_or_note(headers: list[str], rows: list[list], kinds: list[str], empty_note: str, wide: bool = False) -> str:
    if rows:
        return _table(headers, rows, kinds, wide)
    return f'<p class="note">{_esc(empty_note)}</p>'


def _bullet_list_or_dash(items: list[str]) -> str:
    items = [i for i in items if i and i.strip()]
    if not items:
        return '<span class="dim">&mdash;</span>'
    return "<ul style='margin:0;padding-left:18px;'>" + "".join(f"<li>{_truncated(i)}</li>" for i in items) + "</ul>"


@dataclass
class ReportContext:
    date_str: str
    journey_items: dict[str, list[Item]] = field(default_factory=dict)
    journey_trend: dict[str, str] = field(default_factory=dict)
    journey_summary: dict[str, str] = field(default_factory=dict)
    workflow_rows: list[list[str]] = field(default_factory=list)
    deliverable_rows: list[list[str]] = field(default_factory=list)
    chat_rows: list[list[str]] = field(default_factory=list)
    grounding_rows: list[list[str]] = field(default_factory=list)
    jira_rows: dict[str, list[list[str]]] = field(default_factory=dict)
    # Checks the test tooling itself couldn't run (e.g. the claude CLI failed) — not product defects, so they
    # stay out of the journey status and the issue history.
    infra_errors: list[str] = field(default_factory=list)
    # Only the masthead and the screenshot-evidence appendix — no summary, tables, issues or Jira sections.
    appendix_only: bool = False


def build_report_html(
    ctx: ReportContext,
    open_issues_log: list[Issue],
    newly_broken: list[Issue],
    still_open: list[Issue],
    fixed: list[str],
    evidence_appendix_html: str,
) -> str:
    _pending_fact_templates.clear()

    journey_rows = [
        [
            journey,
            worst_status([i.status for i in ctx.journey_items.get(journey, [])]),
            ctx.journey_trend.get(journey, "—"),
            ctx.journey_summary.get(journey, ""),
        ]
        for journey in JOURNEYS
    ]

    blockers = top_blockers([*newly_broken, *still_open])
    blocker_rows = [
        [i + 1, b.journey, b.description, b.severity, b.ticket, b.open_since] for i, b in enumerate(blockers)
    ]

    changed_row = [
        [
            _bullet_list_or_dash([i.description for i in newly_broken]),
            _bullet_list_or_dash(fixed),
            _bullet_list_or_dash([f"{i.description} (since {i.open_since})" for i in still_open]),
        ]
    ]

    issues_rows = [
        [i.ticket, i.journey, i.description, i.severity, "Open", "", i.open_since, ""] for i in open_issues_log
    ]

    # built apart from the body so an appendix-only report can leave them out
    lede_items = "".join(
        f"<li><b>{row[0]}</b> &mdash; {_truncated(row[6] if row[6] and row[6] != '—' else row[5], 130)}</li>"
        for row in ctx.workflow_rows
    )
    overview_html = f"""  <p class="lede">{
        len(ctx.workflow_rows)
    } deliverable type(s) generated live and re-checked once fully rendered:</p>
  <ul class="lede-list">
    {lede_items}
  </ul>

  <div class="meta-strip">
    <div class="cell"><div class="k">Date</div><div class="v">{_esc(ctx.date_str)}</div></div>
    <div class="cell"><div class="k">Tester</div><div class="v">Automated QA run</div></div>
    <div class="cell"><div class="k">Environment / build</div><div class="v mono">{_esc(config.ENV)}, {
        _esc(config.BASE_URL)
    }</div></div>
    <div class="cell"><div class="k">Test period</div><div class="v">Overnight scheduled run</div></div>
    <div class="cell"><div class="k">Date of report</div><div class="v">{_esc(ctx.date_str)}</div></div>
  </div>

  <nav class="toc">
    <div class="toc-label">On this page</div>
    <a href="#summary">1&nbsp;&middot;&nbsp;Summary</a>
    <a href="#chat">2&nbsp;&middot;&nbsp;Chat</a>
    <a href="#workflow">3&nbsp;&middot;&nbsp;Workflow gen.</a>
    <a href="#deliverable">4&nbsp;&middot;&nbsp;Deliverable</a>
    <a href="#grounding">5&nbsp;&middot;&nbsp;Document grounding</a>
    <a href="#issues">6&nbsp;&middot;&nbsp;Open issues</a>
    <a href="#jira-bugs">7&nbsp;&middot;&nbsp;Jira bugs</a>
    <a href="#evidence">Appendix</a>
  </nav>
"""
    sections_html = f"""    <section class="card" id="summary">
      <h2><span class="idx">01</span> Summary of the day</h2>
      <p class="sub">1.1 Status by user journey &mdash; status is the worst status found in that journey.</p>
      {
        _table(
            ["User journey", "Status", "Trend vs yesterday", "One line summary"],
            journey_rows,
            ["text", "pill", "text", "text"],
        )
    }

      <h3>1.2 Top blockers today (max 3)</h3>
      {
        _table(
            ["#", "Journey", "Defect", "Severity", "Ticket", "Since"],
            blocker_rows,
            ["text", "text", "truncate", "sev", "dim", "text"],
        )
        if blockers
        else '<p class="note">No blocking issues found today.</p>'
    }

      <h3>1.3 What changed since yesterday</h3>
      {
        _table(
            ["Issues", "Fixed and verified", "Still open from previous days"],
            changed_row,
            ["raw", "raw", "raw"],
        )
    }
      {
        "<h3>1.4 Checks that could not run</h3>"
        '<p class="note">Test tooling failures, not product defects &mdash; left out of the status above and the '
        "issue history.</p>" + _bullet_list_or_dash(ctx.infra_errors)
        if ctx.infra_errors
        else ""
    }
    </section>

    <section class="card" id="chat">
      <h2><span class="idx">02</span> Chat</h2>
      <p class="sub">One row per automated chat-regression test.</p>
      {
        _table_or_note(
            ["Scenario type", "What was tested", "Status", "What works", "What doesn't work", "Severity", "Ticket"],
            ctx.chat_rows,
            ["text", "text", "pill", "compact", "descriptive", "sev", "dim"],
            "No chat-regression results to merge in today.",
        )
    }
    </section>

    <section class="card" id="workflow">
      <h2><span class="idx">03</span> Workflow generation</h2>
      <p class="sub">One row per deliverable type generated this run.</p>
      {
        _table_or_note(
            [
                "Workflow",
                "Input used",
                "Details",
                "Content quality",
                "Layout quality",
                "What works",
                "What doesn't work",
                "Sev.",
                "Ticket",
            ],
            ctx.workflow_rows,
            ["raw", "truncate", "text", "text", "text", "compact", "descriptive", "sev", "dim"],
            "No deliverables generated today.",
            wide=True,
        )
    }
    </section>

    <section class="card" id="deliverable">
      <h2><span class="idx">04</span> Deliverable</h2>
      <p class="sub">One row per automated check type, aggregated across every completed deliverable this run.</p>
      {
        _table_or_note(
            ["Feature", "What was tested", "Status", "What works", "What doesn't work", "Severity", "Ticket"],
            ctx.deliverable_rows,
            ["text", "raw", "pill", "compact", "descriptive", "sev", "dim"],
            "No completed deliverables to check today.",
        )
    }
    </section>

    <section class="card" id="grounding">
      <h2><span class="idx">05</span> Document grounding</h2>
      <p class="sub">One row per completed deliverable whose type required an uploaded source document &mdash; whether that document's content actually shows up in the finished deliverable.</p>
      {
        _table_or_note(
            [
                "Deliverable type",
                "Source document",
                "Status",
                "What works",
                "What doesn't work",
                "Severity",
                "Ticket",
            ],
            ctx.grounding_rows,
            ["text", "text", "pill", "facts_used", "facts_not_used", "sev", "dim"],
            "No source-document deliverables generated today.",
            wide=True,
        )
    }
    </section>

    <section class="card" id="issues">
      <h2><span class="idx">06</span> Open issues log <span style="font-weight:400;color:var(--text-faint);font-size:13px;">(cumulative)</span></h2>
      {
        _table(
            ["Ticket", "Journey", "Defect", "Severity", "Status", "Owner", "Open since", "Note"],
            issues_rows,
            ["dim", "text", "truncate", "sev", "text", "dim", "text", "dim"],
        )
        if issues_rows
        else '<p class="note">No open issues carried over.</p>'
    }
    </section>

    <section class="card" id="jira-bugs">
      <h2><span class="idx">07</span> Jira bugs</h2>
      <p class="sub">Open bugs by project, plus anything resolved in the last 2 days.</p>
      {
        "".join(
            f"<h3>{_esc(project)}</h3>"
            + _table_or_note(
                ["Key", "Summary", "Status", "Priority", "Assignee", "Resolution time", "Updated"],
                rows,
                ["raw", "truncate", "jira_status", "dim", "dim", "dim", "text"],
                f"No open {project} bugs.",
                wide=True,
            )
            for project, rows in ctx.jira_rows.items()
        )
        if ctx.jira_rows
        else '<p class="note">Jira bug data not fetched this run.</p>'
    }
    </section>

"""
    body = f"""<body>

<div class="page{" appendix-only" if ctx.appendix_only else ""}">

  <div class="masthead">
    <div class="brand">
      <div class="logo-badge">{f'<img src="{_LOGO_DATA_URI}" alt="Cigno">' if _LOGO_DATA_URI else "CG"}</div>
      <div>
        <div class="kicker">Cigno Platform &middot; Automated</div>
        <h1>{"Screenshot Evidence" if ctx.appendix_only else "Daily QA Report"}</h1>
      </div>
    </div>
    <div class="runbadge"><b>{_esc(ctx.date_str)}</b></div>
  </div>

{"" if ctx.appendix_only else overview_html}
  <main>

{"" if ctx.appendix_only else sections_html}    <section class="card" id="evidence">
      <h2>Appendix &middot; Screenshot evidence</h2>
      <p class="sub">Every screenshot behind a PARTIAL/BROKEN row, grouped by case, captioned with the issue(s) found on it.</p>
      {evidence_appendix_html}
    </section>

    <footer class="legend">
      <div><b>Status</b> &middot; Works / Partial / Failed / Not tested</div>
      <div><b>Severity</b> &middot; <span class="sev s1">S1</span> blocks the journey &middot; <span class="sev s2">S2</span> wrong/unusable &middot; <span class="sev s3">S3</span> cosmetic</div>
      <div><b>Trend</b> &middot; vs. the previous daily report</div>
    </footer>

  </main>
</div>

<div id="detail-modal" class="modal-overlay" hidden>
  <div class="modal-panel" role="dialog" aria-modal="true" aria-labelledby="detail-modal-title">
    <div class="modal-head">
      <span id="detail-modal-title">Full text</span>
      <button type="button" class="modal-close" aria-label="Close">&times;</button>
    </div>
    <div class="modal-body" id="detail-modal-body"></div>
  </div>
</div>

{"".join(_pending_fact_templates)}

</body>
</html>
"""
    head = REPORT_HEAD_PATH.read_text(encoding="utf-8")
    if _FAVICON_DATA_URI:
        head = head.replace('href="__FAVICON_DATA_URI__"', f'href="{_FAVICON_DATA_URI}"')
    else:
        head = head.replace('<link rel="icon" type="image/png" href="__FAVICON_DATA_URI__">\n', "")
    return head + "\n" + body
