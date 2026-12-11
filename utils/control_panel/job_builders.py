"""Turn a page request (kind, env, options) into a Job. Every option is validated here: the steps are built only from
the repo's own commands (settings), so nothing the browser sends is run as a command."""

import json
import re
from pathlib import Path

from utils.config import manifest_path
from utils.control_panel.jobs import Job, OptionError, Step
from utils.control_panel.manifests import archived_manifest_path
from utils.control_panel.settings import (
    API_CUSTOM_WORKFLOW_TEST,
    API_GENERATION_TEST,
    CHAT_COLLECTOR,
    CHAT_TESTS_DIR,
    CLEANUP_SCRIPTS,
    COLLECTOR,
    COLLECTOR_CHECKS,
    COMMIT_HISTORY,
    CUSTOM_WORKFLOW_CASES,
    DELIVERABLE_FLOWS,
    DELIVERABLE_URL,
    ENVS,
    MAX_CLEANUP_DAYS,
    MAX_DELIVERABLE_URLS,
    MAX_WAIT_MINUTES,
    OPT_IN_CHECKS,
    OUTPUT_FORMATS,
    PENDING_MANIFEST,
    PYTHON,
    RUNNERS,
    STATE_DIR,
    UI_CUSTOM_WORKFLOW_TEST,
    UI_GENERATION_TEST,
    chat_tests,
    now,
    timestamped_id,
)
from utils.deliverable_types import DELIVERABLE_TYPES
from utils.slug import param_id

# collector flags that are plain on/off options on the page
COLLECTOR_FLAGS = {
    "dry_run": "--dry-run",
    "strict_content_layout": "--strict-content-layout",
    "skip_jira": "--skip-jira",
    "appendix_only": "--appendix-only",
}


def _bool(options: dict, key: str) -> bool:
    return bool(options.get(key, False))


def _subset(options: dict, key: str, allowed: list[str], *, default_all: bool = True) -> list[str]:
    """The picked values of a checkbox list, in `allowed` order; all of them if the option is missing."""
    values = options.get(key)
    if values is None:
        return list(allowed) if default_all else []
    if not isinstance(values, list) or any(v not in allowed for v in values):
        raise OptionError(f"{key}: expected a subset of {allowed}")
    return [v for v in allowed if v in values]


def _bounded_int(options: dict, key: str, default: int, maximum: int) -> int:
    value = int(options.get(key, default))
    if not 0 <= value <= maximum:
        raise OptionError(f"{key} must be 0-{maximum}")
    return value


def _runner(options: dict) -> str:
    runner = options.get("runner", "api")
    if runner not in RUNNERS:
        raise OptionError("runner must be 'ui' or 'api'")
    return runner


def _pytest(targets: list[str], *, headed: bool = False) -> list[str]:
    return [PYTHON, "-m", "pytest", *targets, "-v", *(["--headed"] if headed else [])]


def _headed(options: dict, runner: str) -> bool:
    """The page's "Show the browser" only applies to the UI runner."""
    return runner == "ui" and _bool(options, "headed")


def _generation_step(options: dict) -> Step:
    runner = _runner(options)
    all_types = list(DELIVERABLE_TYPES)
    types = _subset(options, "types", all_types)
    if not types:
        raise OptionError("pick at least one deliverable type")
    test = API_GENERATION_TEST if runner == "api" else UI_GENERATION_TEST
    if types == all_types:
        targets = [test]
    else:
        # pytest-playwright prefixes ids with the browser only for tests that use a browser (the UI runner)
        prefix = "" if runner == "api" else "chromium-"
        targets = [f"{test}[{prefix}{param_id(DELIVERABLE_TYPES[t].label)}]" for t in types]
    label = f"Start {len(types)} deliverable(s) via {runner.upper()}"
    # Build flow (API runner only — the UI runner reads it off the page): "auto" leaves utils/config.py's per-env
    # default (brief-first on dev, typed elsewhere); "brief" / "typed" force one, e.g. once stage/prod switch over.
    flow = options.get("flow", "auto")
    if flow not in DELIVERABLE_FLOWS:
        raise OptionError(f"flow must be one of {DELIVERABLE_FLOWS}")
    env = {"DELIVERABLE_FLOW": flow} if runner == "api" and flow != "auto" else {}
    if env:
        label += f" ({flow} flow)"
    # output document per type (utils/config.py OUTPUT_FORMATS); PPTX is the default, so only Word picks are passed
    formats = options.get("output_formats") or {}
    if not isinstance(formats, dict) or any(
        slug not in all_types or value not in OUTPUT_FORMATS for slug, value in formats.items()
    ):
        raise OptionError(f"output_formats must map deliverable types to one of {OUTPUT_FORMATS}")
    word = [t for t in types if formats.get(t) == "word"]
    if word:
        env["OUTPUT_FORMATS"] = json.dumps(dict.fromkeys(word, "word"))
        label += f" — {len(word)} as Word"
    # failed cases are recorded in the manifest as "failed" — still worth collecting the rest
    return Step(label, _pytest(targets, headed=_headed(options, runner)), env=env, continue_on_failure=True)


def _custom_workflow_step(options: dict) -> Step:
    """Custom-workflow deliverables (catalog agents + prompt + framing questions): the ad-hoc case and/or saved
    structures, which the tests create first if the account lacks them. Like the standard generation run, the tests
    record each case in the manifest, so the collector reports on them."""
    runner = _runner(options)
    all_cases = [key for key, _ in CUSTOM_WORKFLOW_CASES]
    cases = _subset(options, "cases", all_cases)
    if not cases:
        raise OptionError("pick at least one custom-workflow case")
    file, suffix, prefix = (
        (API_CUSTOM_WORKFLOW_TEST, "_via_api", "") if runner == "api" else (UI_CUSTOM_WORKFLOW_TEST, "", "chromium-")
    )
    if cases == all_cases:
        targets = [file]
    else:
        targets = [
            f"{file}::test_create_custom_workflow_deliverable{suffix}"
            if case == "adhoc"
            else f"{file}::test_generate_from_saved_custom_workflow{suffix}[{prefix}{case}]"
            for case in cases
        ]
    # a failed case is recorded in the manifest as "failed" — still worth collecting the rest
    return Step(
        f"Create {len(cases)} custom-workflow deliverable(s) via {runner.upper()}",
        _pytest(targets, headed=_headed(options, runner)),
        continue_on_failure=True,
    )


def _chat_steps(options: dict) -> list[Step]:
    available = chat_tests()
    tests = _subset(options, "chat_tests", available)
    if not tests:
        raise OptionError("pick at least one chat test")
    targets = [CHAT_TESTS_DIR] if tests == available else [f"{CHAT_TESTS_DIR}/{t}.py" for t in tests]
    return [
        Step(f"Chat regression ({len(tests)} test file(s))", _pytest(targets), continue_on_failure=True),
        # continue: the deliverable report doesn't need chat results, so a failure here mustn't skip it
        Step("Collect chat results", [PYTHON, CHAT_COLLECTOR], continue_on_failure=True),
    ]


def _url_manifest(urls) -> tuple[Path, int]:
    """A manifest of "manual" cases (as hand-added ones look) for deliverables generated outside the panel's runs,
    so the collector reports on them like any other manifest. Written under STATE_DIR, never the pending manifest.
    Returns its path and number of cases."""
    if not isinstance(urls, list) or not all(isinstance(u, str) for u in urls):
        raise OptionError("deliverable_urls must be a list of URLs")
    urls = list(dict.fromkeys(u.strip().rstrip("/") for u in urls if u.strip()))
    if len(urls) > MAX_DELIVERABLE_URLS:
        raise OptionError(f"at most {MAX_DELIVERABLE_URLS} deliverable URLs per report")
    cases = []
    for url in urls:
        match = DELIVERABLE_URL.match(url)
        if not match:
            raise OptionError(f"not a deliverable URL (expected https://<app>/deliverable/<id>): {url}")
        cases.append(
            {
                "type_label": f"Deliverable {match.group(1)}",
                "question": None,
                "document_path": None,
                "runner": "manual",
                "deliverable_url": url,
                "status": "started",
            }
        )
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    path = STATE_DIR / f"url-manifest-{timestamped_id()}.json"
    path.write_text(json.dumps({"generated_at": now(), "cases": cases}, indent=2), encoding="utf-8")
    return path, len(cases)


def _collect_step(options: dict, env: str, *, manifest: str | None = None) -> Step:
    """`manifest` is "pending" (the file the generation run writes; the collector archives it as it reads it)
    or the file name of an archived manifest, which the collector then reads in place. Deliverable URLs in
    `options` (Report tab) replace the manifest entirely."""
    argv = [PYTHON, COLLECTOR]
    # only when the caller didn't fix the manifest — the full run always collects what it just started
    urls = options.get("deliverable_urls") if manifest is None else None
    manifest = manifest or options.get("manifest") or PENDING_MANIFEST
    label = "Collect deliverable results & build report"
    if urls:
        path, count = _url_manifest(urls)
        # --ad-hoc: its own report file, no history diff or staging (see RunOptions.ad_hoc in utils/deliverable_qa/common.py)
        argv += [f"--manifest={path}", "--ad-hoc"]
        label = f"Collect {count} deliverable URL(s) & build one-off report"
    elif manifest == PENDING_MANIFEST:
        if options.get("require_manifest") and not manifest_path(env).is_file():
            raise OptionError(f"no pending manifest for {env} — start some deliverables or pick an archived one")
    else:
        path = archived_manifest_path(env, manifest)
        if path is None:
            raise OptionError(f"no archived manifest {manifest!r} for {env}")
        argv.append(f"--manifest={path}")
        label = f"Collect archived manifest {path.stem} & build report"
    argv += [flag for key, flag in COLLECTOR_FLAGS.items() if _bool(options, key)]
    all_checks = [key for key, _ in COLLECTOR_CHECKS]
    default_checks = [key for key in all_checks if key not in OPT_IN_CHECKS]
    checks = _subset(options, "checks", all_checks) if "checks" in options else default_checks
    if not checks:
        raise OptionError("pick at least one check")
    if checks != default_checks:
        argv.append(f"--only-checks={','.join(checks)}")
    return Step(label, argv)


def _full_run_steps(options: dict, env: str) -> tuple[list[Step], str]:
    steps = [_generation_step(options)]
    # same runner/headed options as the standard generation; `cases` picks which custom workflows
    if options.get("include_custom_workflow", True):
        steps.append(_custom_workflow_step(options))
    if _bool(options, "include_chat"):
        steps += _chat_steps(options)
    # off: stop after starting the runs and collect later (Report tab, or a separately scheduled collector)
    if not options.get("include_collect", True):
        return steps, "Daily run (no report)"
    wait_minutes = _bounded_int(options, "wait_minutes", 30, MAX_WAIT_MINUTES)
    steps.append(
        Step(f"Wait for generation ({wait_minutes} min after start)", wait_seconds=wait_minutes * 60, wait_from_step=0)
    )
    steps.append(_collect_step(options, env, manifest=PENDING_MANIFEST))
    return steps, "Full daily run"


def _cleanup_steps(options: dict) -> tuple[list[Step], str]:
    targets = _subset(options, "targets", list(CLEANUP_SCRIPTS))
    if not targets:
        raise OptionError("pick at least one thing to clean up")
    # 0 = everything created up to now, today's items included (the scripts' cutoff is now - N days)
    days = _bounded_int(options, "days", 2, MAX_CLEANUP_DAYS)
    mode = "--dry-run" if options.get("dry_run", True) else "--yes"
    age = f"older than {days}d" if days else "— all, including today's"
    steps = [
        Step(
            f"Clean up {t.replace('_', ' ')} {age}",
            [PYTHON, CLEANUP_SCRIPTS[t], "--days", str(days), mode],
            continue_on_failure=True,
        )
        for t in targets
    ]
    return steps, "Clean up test data" + (" (dry run)" if mode == "--dry-run" else "")


def parse_account(account) -> tuple[str, str] | None:
    """The Account fields: both blank means the env file's account; otherwise both are required."""
    if account is None:
        return None
    if not isinstance(account, dict):
        raise OptionError("account must be an object")
    email, password = account.get("email") or "", account.get("password") or ""
    if not isinstance(email, str) or not isinstance(password, str):
        raise OptionError("account email and password must be strings")
    email = email.strip()
    if not email and not password:
        return None
    if not email or not password:
        raise OptionError("give both the account email and password, or leave both blank for the env file's account")
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
        raise OptionError("account email doesn't look like an email address")
    return email, password


def build_job(kind: str, env: str, options: dict, account_email: str | None = None) -> Job:
    if env not in ENVS:
        raise OptionError(f"env must be one of {ENVS}")
    if not isinstance(options, dict):
        raise OptionError("options must be an object")

    if kind == "full":
        steps, title = _full_run_steps(options, env)
    elif kind == "generate":
        steps, title = [_generation_step(options)], "Generate deliverables"
    elif kind == "custom_workflow":
        steps, title = [_custom_workflow_step(options)], "Custom workflow"
    elif kind == "chat":
        steps, title = _chat_steps(options), "Chat regression"
    elif kind == "collect":
        steps, title = [_collect_step({**options, "require_manifest": True}, env)], "Build QA report"
    elif kind == "commit_history":
        steps, title = [Step("Commit reviewed QA history", [PYTHON, COMMIT_HISTORY])], "Commit QA history"
    elif kind == "cleanup":
        steps, title = _cleanup_steps(options)
    else:
        raise OptionError(f"unknown job kind {kind!r}")

    return Job(
        id=timestamped_id(), kind=kind, title=title, env=env, options=options, steps=steps, account_email=account_email
    )
