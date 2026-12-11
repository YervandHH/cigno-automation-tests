"""Revisit the deliverables a generation run started, check them and build the Daily QA Report (test-overview-*.html).

The pipeline lives in utils/deliverable_qa/ (see its __init__); --help lists the flags (RunOptions in
utils/deliverable_qa/common.py explains each). A real run stages history; scripts/commit_qa_history.py commits it.
"""

import argparse
import json
import shutil
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlparse

from utils import config, qa_report
from utils.browser_session import authenticated_page
from utils.deliverable_prompts import brief_for_question
from utils.deliverable_qa.collect import (
    GenerationFailed,
    collect_checks,
    collect_generation_elapsed,
    collect_grounding,
    collect_run_metadata,
)
from utils.deliverable_qa.common import CHECK_ORDER, EVIDENCE_ASSETS_DIR, format_duration, log, options
from utils.deliverable_qa.report import build_html_report
from utils.deliverable_qa.review_jobs import (
    ReviewJob,
    discard_stale_all_pass_screenshots,
    refresh_stale_client_facts,
    run_review_jobs,
)
from utils.deliverable_types import DELIVERABLE_TYPES
from utils.report_doc import CLAUDE_AVAILABLE, CLAUDE_BIN, consume_chat_results

TYPE_SLUG_BY_LABEL = {dt.label: dt.slug for dt in DELIVERABLE_TYPES.values()}

MANIFEST_PATH = config.MANIFEST_PATH
MANIFEST_ARCHIVE_DIR = config.manifest_archive_dir()

# Deliverable revisits (Playwright-driven) are fanned out across this many independent browser
# sessions — each worker thread owns its own sync_playwright()/browser/context/page and never
# touches another worker's objects (Playwright's sync API isn't thread-safe across shared objects).
REVISIT_WORKERS = 2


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
    """Owns one fully independent Playwright session (own sync_playwright()/browser/context/page) and revisits its
    subset of cases one by one. Returns this worker's review jobs for the caller to merge."""
    jobs: list[ReviewJob] = []

    try:
        with _logged_in_page() as page:
            for case in worker_cases:
                case_started = time.monotonic()
                log(f"Visit: {case['type_label']} — started")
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
                    log(f"Visit: {case['type_label']} — {status}, {format_duration(time.monotonic() - case_started)}")
                except GenerationFailed as e:
                    log(f"Visit: {case['type_label']} — {e}")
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


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Revisit the deliverables a generation run started, check them and build the Daily QA Report. "
        "Without --manifest the pending manifest is read and archived.",
    )
    parser.add_argument(
        "--manifest", type=lambda p: Path(p).expanduser(), help="an archived manifest to collect again (read in place)"
    )
    parser.add_argument(
        "--only-checks",
        type=lambda keys: set(keys.split(",")),
        metavar="KEY,KEY",
        help=f"run only these checks: {', '.join(k for _, k in CHECK_ORDER)}",
    )
    parser.add_argument(
        "--strict-content-layout",
        action="store_true",
        help="Content/Layout Match also flags contradicted facts, invented claims and a changed main point",
    )
    parser.add_argument("--skip-jira", action="store_true", help="leave the report's Jira bugs section empty")
    parser.add_argument("--dry-run", action="store_true", help="build the report but don't stage history")
    parser.add_argument(
        "--ad-hoc", action="store_true", help="one-off report on hand-picked deliverables (implies --dry-run)"
    )
    parser.add_argument("--appendix-only", action="store_true", help="only the screenshot appendix (implies --dry-run)")
    return parser.parse_args(argv)


def main() -> int:
    args = parse_args()
    options.strict_content_layout = args.strict_content_layout
    options.skip_jira = args.skip_jira
    options.ad_hoc = args.ad_hoc
    options.appendix_only = args.appendix_only
    dry_run = args.dry_run or options.ad_hoc or options.appendix_only

    if args.only_checks:
        options.only_checks = args.only_checks
        unknown = options.only_checks - {key for _, key in CHECK_ORDER}
        if unknown:
            print(
                f"--only-checks: unknown check(s) {sorted(unknown)} — valid: {[k for _, k in CHECK_ORDER]}",
                file=sys.stderr,
            )
            return 2

    manifest_path = args.manifest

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
        # Collected across every deliverable (not per case) so run_review_jobs() fans all the claude calls out at once.
        review_jobs: list[ReviewJob] = []

        worker_count = min(REVISIT_WORKERS, len(to_visit))
        log(f"Visit: {len(to_visit)} deliverable(s) on {worker_count} worker(s)")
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
        discard_stale_all_pass_screenshots(to_visit)

    suffix = f"-adhoc-{datetime.now(UTC):%H%M%S}" if options.ad_hoc else ""
    suffix += "-appendix" if options.appendix_only else ""  # never in place of the day's full report
    log("Building the report")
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
