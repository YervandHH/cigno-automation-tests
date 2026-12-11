"""What every part of the deliverable collector shares: the check registry, the run's command-line options, the
evidence directory and progress logging."""

import threading
from dataclasses import dataclass
from datetime import datetime

from utils import config

EVIDENCE_ASSETS_DIR = config.ROOT_DIR / f".deliverable-doc-assets-{config.ENV}"

# How long the collector waits for a deliverable that is still generating, and how often it looks again.
MAX_WAIT_SECONDS = 60
POLL_SECONDS = 5

# (report label, --only-checks key), in report order. The control panel offers the same list (settings.COLLECTOR_CHECKS).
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
# The keys check_sections() can judge "all clear" on by the time it returns: every check.
PER_SECTION_CHECK_KEYS = tuple(key for _, key in CHECK_ORDER)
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

EMPTY_CHECKS = {
    **{key: [] for key in PER_SECTION_CHECK_KEYS},
    "all_pass_screenshot": None,
    # (tag, message) for checks the tooling couldn't run — reported apart from product issues, see infra_errors()
    "infra_errors": [],
}
HEADER_PSEUDO_TAG = "Header"
# Tag for findings about the deliverable as a whole rather than one section.
WHOLE_DELIVERABLE_PSEUDO_TAG = "Whole deliverable"


@dataclass
class RunOptions:
    """Set once by the collector's main() from its command-line flags."""

    # --only-checks=key1,key2 (keys from CHECK_ORDER) scopes a one-off run down to specific checks. None (the default)
    # runs everything but OPT_IN_CHECKS.
    only_checks: set[str] | None = None
    # --strict-content-layout. Off (the default), Content/Layout Match only flags a layout that's about a different
    # topic than its content; on, it also flags contradicted facts, hallucinated claims and a changed main
    # point/conclusion.
    strict_content_layout: bool = False
    # --skip-jira: leave the report's Jira bugs section empty instead of querying Jira.
    skip_jira: bool = False
    # --ad-hoc: a one-off report on hand-picked deliverables (the panel's deliverable URLs), not the daily run. It is
    # compared against no history (so the daily run's open issues don't all show as "fixed"), leaves out the pending
    # chat results, never stages history and gets its own file instead of overwriting the day's report.
    ad_hoc: bool = False
    # --appendix-only: the HTML keeps only the screenshot-evidence appendix (saved as its own -appendix file). Like
    # --dry-run it never stages history or consumes the pending chat results — it isn't the day's report.
    appendix_only: bool = False


options = RunOptions()


def check_enabled(key: str) -> bool:
    if options.only_checks is None:
        return key not in OPT_IN_CHECKS
    return key in options.only_checks


def new_checks() -> dict:
    """A fresh checks dict — dict(EMPTY_CHECKS) would share EMPTY_CHECKS' lists between cases."""
    return {key: ([] if isinstance(value, list) else value) for key, value in EMPTY_CHECKS.items()}


_log_lock = threading.Lock()


def log(message: str) -> None:
    """Timestamped progress line, flushed at once; the lock keeps concurrent workers' lines whole."""
    with _log_lock:
        print(f"[{datetime.now():%H:%M:%S}] {message}", flush=True)


def format_duration(seconds: float) -> str:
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


def format_cost(cost: float) -> str:
    return f"${cost:.2f}"
