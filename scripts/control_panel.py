"""Local control panel: queue test runs and build the Daily QA Report from a browser.

    uv run python scripts/control_panel.py              # then open http://127.0.0.1:8765
    uv run python scripts/control_panel.py --port 9000

It starts processes on this machine and has no login, so it only listens on 127.0.0.1 and rejects
requests whose Host isn't localhost (DNS rebinding) or that lack the panel's own header (cross-site posts).
Jobs are a fixed menu of the repo's own commands — nothing the browser sends is run as a command.

Jobs run one at a time: every pytest run wipes allure-results/ (--clean-alluredir), which the chat
collector reads, and the deliverable collector consumes the manifest the generation run writes.
Logs go to logs/control-panel/<job id>.log and the job list to logs/control-panel/jobs.json.

A job can run on another account than the env file's (the Account fields): its email is saved with the job, its
password is only held in memory until the job ends and handed to the steps as TEST_USER_*_OVERRIDE (see config).
"""

import argparse
import contextlib
import json
import os
import re
import signal
import subprocess
import sys
import threading
import time
import uuid
from collections import deque
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

ROOT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT_DIR))

from utils.custom_workflow_cases import SAVED_WORKFLOW_CASES  # noqa: E402
from utils.deliverable_types import DELIVERABLE_TYPES  # noqa: E402
from utils.slug import param_id  # noqa: E402

# Python loads these once at startup, so editing them does nothing until the panel restarts (the page is re-read
# from disk on every load). The panel compares their mtimes against startup to offer a restart.
SERVER_CODE = [Path(__file__).resolve(), ROOT_DIR / "utils" / "deliverable_types.py"]


def _mtimes(paths: list[Path]) -> dict[Path, float]:
    return {p: p.stat().st_mtime for p in paths if p.is_file()}


STARTUP_MTIMES = _mtimes(SERVER_CODE)


def changed_server_code() -> list[str]:
    return [p.relative_to(ROOT_DIR).as_posix() for p, m in _mtimes(SERVER_CODE).items() if m != STARTUP_MTIMES.get(p)]


PAGE_PATH = Path(__file__).with_suffix(".html")
STATE_DIR = ROOT_DIR / "logs" / "control-panel"
JOBS_PATH = STATE_DIR / "jobs.json"
MAX_JOBS_KEPT = 100
MAX_LOG_CHUNK = 256 * 1024
MAX_BODY_BYTES = 1024 * 1024
KILL_GRACE_SECONDS = 10

ENVS = ["dev", "stage", "prod"]
PYTHON = sys.executable

UI_GENERATION_TEST = "tests/ui/deliverables/test_deliverable_generation.py::test_generate_deliverable"
API_GENERATION_TEST = "tests/api/deliverables/test_deliverable_generation_api.py::test_generate_deliverable_via_api"
DELIVERABLE_FLOWS = ("auto", "brief", "typed")
OUTPUT_FORMATS = ("pptx", "word")  # mirrors utils/config.py OUTPUT_FORMATS
UI_CUSTOM_WORKFLOW_TEST = "tests/ui/deliverables/test_custom_workflow_generation.py"
API_CUSTOM_WORKFLOW_TEST = "tests/api/deliverables/test_custom_workflow_api.py"
# (key, label) of every custom-workflow case: the ad-hoc one plus each saved structure (see utils/custom_workflow_cases)
CUSTOM_WORKFLOW_CASES = [("adhoc", "Ad-hoc agents (Market Entry + Regulatory Impact)")] + [
    (case.slug, f"Saved: {case.name}") for case in SAVED_WORKFLOW_CASES
]
COLLECTOR = "scripts/collect_deliverable_results_and_notify.py"
CHAT_COLLECTOR = "scripts/collect_chat_results.py"
STATUS_CHECKER = "scripts/check_deliverable_status.py"
STATUS_CHECK_TIMEOUT_SECONDS = 180
COMMIT_HISTORY = "scripts/commit_qa_history.py"
CLEANUP_SCRIPTS = {
    "projects": "scripts/cleanup_old_projects.py",
    "chats": "scripts/cleanup_old_chats.py",
    "work_sessions": "scripts/cleanup_old_work_sessions.py",
}
# Keys the collector's --only-checks accepts (see CHECK_ORDER / _check_enabled in the collector).
COLLECTOR_CHECKS = [
    ("content", "Content Tab"),
    ("layout", "Layout Tab"),
    ("layout_geometry", "Layout Geometry"),
    ("slide_rules", "Slide Rules"),
    ("slide_design", "Slide Design"),
    ("content_layout_match", "Content/Layout Match"),
    ("placeholder", "Placeholder Text"),
    ("sources", "Sources"),
    ("section_coherence", "Section Coherence"),
    ("deliverable_coherence", "Cross-Section Coherence"),
    ("client_facts", "Client Facts"),
    ("brief_fidelity", "Brief Fidelity"),
    ("confidence", "Confidence Grade"),
    ("tag_title", "Tag/Title"),
    ("subtitle", "Subtitle"),
    ("header", "Header"),
]
# Unchecked unless picked — the collector leaves these out when it isn't given --only-checks (its OPT_IN_CHECKS).
OPT_IN_CHECKS = {"layout_geometry", "slide_design"}
PENDING_MANIFEST = "pending"
# what load_manifest() in the collector names its archive copies: %Y-%m-%dT%H-%M-%S.json
ARCHIVED_MANIFEST_NAME = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}-\d{2}-\d{2}\.json$")
# what the app links a deliverable as: <origin>/deliverable/<24-hex id>
DELIVERABLE_URL = re.compile(r"^https://[\w.-]+(?::\d+)?/deliverable/([0-9a-f]{24})/?$")
MAX_DELIVERABLE_URLS = 20
REPORT_NAME = re.compile(r"^test-overview-(\d{4}-\d{2}-\d{2})-([a-z]+)(?:-[\w-]+)?\.html$")


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _chat_tests() -> list[str]:
    return sorted(p.stem for p in (ROOT_DIR / "tests" / "ui" / "chat").glob("test_*.py"))


def _env_available(env: str) -> bool:
    return (ROOT_DIR / f".env.{env}").is_file() or (
        (ROOT_DIR / f".env.{env}.enc").is_file() and bool(os.environ.get("ENV_SECRET_KEY"))
    )


# ---------------------------------------------------------------------------------------------- jobs


@dataclass
class Step:
    label: str
    argv: list[str] | None = None
    env: dict[str, str] = field(default_factory=dict)  # added to the job's environment for this step only
    # wait step: pause until `wait_seconds` after step `wait_from_step` finished (or after the wait starts)
    wait_seconds: int = 0
    wait_from_step: int | None = None
    continue_on_failure: bool = False
    status: str = "pending"  # pending | running | passed | failed | skipped | cancelled
    exit_code: int | None = None
    started_at: str | None = None
    finished_at: str | None = None
    wait_until: float | None = None


@dataclass
class Job:
    id: str
    kind: str
    title: str
    env: str
    options: dict
    steps: list[Step]
    status: str = "queued"  # queued | running | passed | failed | cancelled | interrupted
    created_at: str = field(default_factory=_now)
    started_at: str | None = None
    finished_at: str | None = None
    current_step: int | None = None
    account_email: str | None = None  # None: the env file's TEST_USER_EMAIL

    @property
    def log_path(self) -> Path:
        return STATE_DIR / f"{self.id}.log"

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "Job":
        data = {**data, "steps": [Step(**step) for step in data["steps"]]}
        return cls(**data)


class OptionError(ValueError):
    pass


def _bool(options: dict, key: str) -> bool:
    return bool(options.get(key, False))


def _subset(options: dict, key: str, allowed: list[str], *, default_all: bool = True) -> list[str]:
    values = options.get(key)
    if values is None:
        return list(allowed) if default_all else []
    if not isinstance(values, list) or any(v not in allowed for v in values):
        raise OptionError(f"{key}: expected a subset of {allowed}")
    return [v for v in allowed if v in values]


def _generation_step(options: dict) -> Step:
    runner = options.get("runner", "api")
    if runner not in ("ui", "api"):
        raise OptionError("runner must be 'ui' or 'api'")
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
    argv = [PYTHON, "-m", "pytest", *targets, "-v"]
    if runner == "ui" and _bool(options, "headed"):
        argv.append("--headed")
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
    return Step(label, argv, env=env, continue_on_failure=True)


def _custom_workflow_step(options: dict) -> Step:
    """Custom-workflow deliverables (catalog agents + prompt + framing questions): the ad-hoc case and/or saved
    structures, which the tests create first if the account lacks them. Like the standard generation run, the tests
    record each case in the manifest, so the collector reports on them."""
    runner = options.get("runner", "api")
    if runner not in ("ui", "api"):
        raise OptionError("runner must be 'ui' or 'api'")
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
    argv = [PYTHON, "-m", "pytest", *targets, "-v"]
    if runner == "ui" and _bool(options, "headed"):
        argv.append("--headed")
    # a failed case is recorded in the manifest as "failed" — still worth collecting the rest
    return Step(
        f"Create {len(cases)} custom-workflow deliverable(s) via {runner.upper()}", argv, continue_on_failure=True
    )


def _chat_steps(options: dict) -> list[Step]:
    available = _chat_tests()
    tests = _subset(options, "chat_tests", available)
    if not tests:
        raise OptionError("pick at least one chat test")
    targets = ["tests/ui/chat"] if tests == available else [f"tests/ui/chat/{t}.py" for t in tests]
    return [
        Step(
            f"Chat regression ({len(tests)} test file(s))",
            [PYTHON, "-m", "pytest", *targets, "-v"],
            continue_on_failure=True,
        ),
        # continue: the deliverable report doesn't need chat results, so a failure here mustn't skip it
        Step("Collect chat results", [PYTHON, CHAT_COLLECTOR], continue_on_failure=True),
    ]


def _url_manifest(urls) -> Path:
    """A manifest of "manual" cases (as hand-added ones look) for deliverables generated outside the panel's runs,
    so the collector reports on them like any other manifest. Written under STATE_DIR, never the pending manifest."""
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
    path = STATE_DIR / f"url-manifest-{datetime.now():%Y%m%d-%H%M%S}-{uuid.uuid4().hex[:6]}.json"
    path.write_text(json.dumps({"generated_at": _now(), "cases": cases}, indent=2), encoding="utf-8")
    return path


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
        path = _url_manifest(urls)
        # --ad-hoc: its own report file, no history diff or staging (see AD_HOC in the collector)
        argv += [f"--manifest={path}", "--ad-hoc"]
        label = f"Collect {len(json.loads(path.read_text())['cases'])} deliverable URL(s) & build one-off report"
    elif manifest == PENDING_MANIFEST:
        if options.get("require_manifest") and not pending_manifest_path(env).is_file():
            raise OptionError(f"no pending manifest for {env} — start some deliverables or pick an archived one")
    else:
        path = archived_manifest_path(env, manifest)
        if path is None:
            raise OptionError(f"no archived manifest {manifest!r} for {env}")
        argv.append(f"--manifest={path}")
        label = f"Collect archived manifest {path.stem} & build report"
    if _bool(options, "dry_run"):
        argv.append("--dry-run")
    if _bool(options, "strict_content_layout"):
        argv.append("--strict-content-layout")
    if _bool(options, "skip_jira"):
        argv.append("--skip-jira")
    if _bool(options, "appendix_only"):
        argv.append("--appendix-only")
    all_checks = [key for key, _ in COLLECTOR_CHECKS]
    default_checks = [key for key in all_checks if key not in OPT_IN_CHECKS]
    checks = _subset(options, "checks", all_checks) if "checks" in options else default_checks
    if not checks:
        raise OptionError("pick at least one check")
    if checks != default_checks:
        argv.append(f"--only-checks={','.join(checks)}")
    return Step(label, argv)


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
        steps = [_generation_step(options)]
        # same runner/headed options as the standard generation; `cases` picks which custom workflows
        if options.get("include_custom_workflow", True):
            steps.append(_custom_workflow_step(options))
        if _bool(options, "include_chat"):
            steps += _chat_steps(options)
        # off: stop after starting the runs and collect later (Report tab, or a separately scheduled collector)
        if options.get("include_collect", True):
            wait_minutes = int(options.get("wait_minutes", 30))
            if not 0 <= wait_minutes <= 180:
                raise OptionError("wait_minutes must be 0-180")
            steps.append(
                Step(
                    f"Wait for generation ({wait_minutes} min after start)",
                    wait_seconds=wait_minutes * 60,
                    wait_from_step=0,
                )
            )
            steps.append(_collect_step(options, env, manifest=PENDING_MANIFEST))
        title = "Full daily run" if options.get("include_collect", True) else "Daily run (no report)"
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
        targets = _subset(options, "targets", list(CLEANUP_SCRIPTS))
        if not targets:
            raise OptionError("pick at least one thing to clean up")
        days = int(options.get("days", 2))
        # 0 = everything created up to now, today's items included (the scripts' cutoff is now - N days)
        if not 0 <= days <= 365:
            raise OptionError("days must be 0-365")
        mode = "--dry-run" if options.get("dry_run", True) else "--yes"
        steps = [
            Step(
                f"Clean up {t.replace('_', ' ')} " + (f"older than {days}d" if days else "— all, including today's"),
                [PYTHON, CLEANUP_SCRIPTS[t], "--days", str(days), mode],
                continue_on_failure=True,
            )
            for t in targets
        ]
        title = "Clean up test data" + (" (dry run)" if mode == "--dry-run" else "")
    else:
        raise OptionError(f"unknown job kind {kind!r}")

    return Job(
        id=f"{datetime.now():%Y%m%d-%H%M%S}-{uuid.uuid4().hex[:6]}",
        kind=kind,
        title=title,
        env=env,
        options=options,
        steps=steps,
        account_email=account_email,
    )


class JobRunner:
    def __init__(self):
        self.lock = threading.RLock()
        self.wake = threading.Condition(self.lock)
        self.jobs: dict[str, Job] = {}
        self.queue: deque[str] = deque()
        self.proc: subprocess.Popen | None = None
        self.cancel_requested: set[str] = set()
        self.skip_wait_requested: set[str] = set()
        # job id -> password for jobs with an account_email; never written to jobs.json or the log
        self.passwords: dict[str, str] = {}
        self.restarting = False
        self._load()
        threading.Thread(target=self._worker, daemon=True, name="job-runner").start()

    # persistence
    def _load(self) -> None:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        if not JOBS_PATH.is_file():
            return
        try:
            for data in json.loads(JOBS_PATH.read_text()):
                job = Job.from_dict(data)
                if job.status in ("queued", "running"):
                    job.status = "interrupted"  # the panel was stopped while this was pending
                    job.finished_at = job.finished_at or _now()
                    for step in job.steps:
                        if step.status in ("pending", "running"):
                            step.status = "cancelled"
                self.jobs[job.id] = job
        except (json.JSONDecodeError, TypeError, KeyError):
            pass

    def _save(self) -> None:
        with self.lock:
            ordered = sorted(self.jobs.values(), key=lambda j: j.created_at)
            finished = [j for j in ordered if j.status not in ("queued", "running")]
            pruned = {j.id for j in finished[: max(0, len(ordered) - MAX_JOBS_KEPT)]}  # oldest finished only
            for job_id in pruned:
                self.jobs[job_id].log_path.unlink(missing_ok=True)
            jobs = [j for j in ordered if j.id not in pruned]
            self.jobs = {j.id: j for j in jobs}
            tmp = JOBS_PATH.with_suffix(".tmp")
            tmp.write_text(json.dumps([asdict(j) for j in jobs], indent=1), encoding="utf-8")
            tmp.replace(JOBS_PATH)

    # public API
    def submit(self, job: Job, password: str | None = None) -> Job:
        with self.lock:
            if self.restarting:
                raise OptionError("the panel is restarting — queue this again in a few seconds")
            if job.account_email:
                self.passwords[job.id] = password or ""
            self.jobs[job.id] = job
            self.queue.append(job.id)
            self._save()
            self.wake.notify_all()
        return job

    def cancel(self, job_id: str) -> bool:
        with self.lock:
            job = self.jobs.get(job_id)
            if not job or job.status not in ("queued", "running"):
                return False
            if job.status == "queued":
                self.queue.remove(job_id)
                job.status, job.finished_at = "cancelled", _now()
                for step in job.steps:
                    step.status = "cancelled"
                self.passwords.pop(job_id, None)
                self._save()
                return True
            self.cancel_requested.add(job_id)
            proc = self.proc
        if proc and proc.poll() is None:
            threading.Thread(target=_terminate, args=(proc,), daemon=True).start()
        return True

    def skip_wait(self, job_id: str) -> bool:
        with self.lock:
            job = self.jobs.get(job_id)
            if not job or job.status != "running" or job.current_step is None:
                return False
            if job.steps[job.current_step].argv is not None:
                return False
            self.skip_wait_requested.add(job_id)
            return True

    def busy(self) -> bool:
        with self.lock:
            return bool(self.queue) or any(j.status == "running" for j in self.jobs.values())

    def begin_restart(self) -> bool:
        """Only when idle — restarting mid-job would kill it. Once begun, submit() refuses new jobs."""
        with self.lock:
            if self.restarting or self.busy():
                return False
            self.restarting = True
            return True

    def snapshot(self) -> list[dict]:
        with self.lock:
            return [j.to_dict() for j in sorted(self.jobs.values(), key=lambda j: j.created_at, reverse=True)]

    def get(self, job_id: str) -> Job | None:
        with self.lock:
            return self.jobs.get(job_id)

    # worker
    def _worker(self) -> None:
        while True:
            with self.lock:
                while not self.queue:
                    self.wake.wait()
                job = self.jobs.get(self.queue.popleft())
                if job is None:
                    continue
                job.status, job.started_at = "running", _now()
                self._save()
            try:
                status = self._run(job)
            except Exception as e:  # never let one job kill the runner thread
                status = "failed"
                with contextlib.suppress(OSError), job.log_path.open("a", encoding="utf-8") as log:
                    log.write(f"\n[control panel] internal error: {e!r}\n")
                with self.lock:
                    for step in job.steps:
                        if step.status == "running":
                            step.status, step.finished_at = "failed", _now()
                        elif step.status == "pending":
                            step.status = "skipped"
            # the job stops counting as busy() only here, after its final save — a restart can't slip in earlier
            with self.lock:
                job.status = status
                job.finished_at, job.current_step = _now(), None
                self.cancel_requested.discard(job.id)
                self.skip_wait_requested.discard(job.id)
                self.passwords.pop(job.id, None)
                self._save()

    def _run(self, job: Job) -> str:
        """Runs the job's steps and returns its final status (the worker records it)."""
        env = {**os.environ, "ENV": job.env, "PYTHONPATH": str(ROOT_DIR), "PYTHONUNBUFFERED": "1"}
        env.pop("TEST_USER_EMAIL_OVERRIDE", None)
        env.pop("TEST_USER_PASSWORD_OVERRIDE", None)
        if job.account_email:
            with self.lock:
                env["TEST_USER_EMAIL_OVERRIDE"] = job.account_email
                env["TEST_USER_PASSWORD_OVERRIDE"] = self.passwords.get(job.id, "")
        any_failed = False
        with job.log_path.open("a", buffering=1, encoding="utf-8") as log:
            account = job.account_email or "the env file's account"
            log.write(f"[control panel] {job.title} on {job.env} as {account} — job {job.id}\n")
            for index, step in enumerate(job.steps):
                with self.lock:
                    if job.id in self.cancel_requested:
                        step.status = "cancelled"
                        self._save()
                        continue
                    job.current_step = index
                    step.status, step.started_at = "running", _now()
                    self._save()
                log.write(f"\n===== Step {index + 1}/{len(job.steps)}: {step.label} =====\n")

                exit_code = None
                if step.argv is None:
                    outcome = self._wait(job, step, log)
                else:
                    shown_env = "".join(f"{k}={v} " for k, v in step.env.items())
                    log.write("$ " + shown_env + " ".join(_display_arg(a) for a in step.argv) + "\n\n")
                    with self.lock:
                        # start under the lock: cancel() either flagged the job first (so it never starts) or
                        # finds this process in self.proc and terminates it
                        proc = None
                        if job.id not in self.cancel_requested:
                            proc = subprocess.Popen(
                                step.argv,
                                cwd=ROOT_DIR,
                                env={**env, **step.env},
                                stdout=log,
                                stderr=subprocess.STDOUT,
                                stdin=subprocess.DEVNULL,
                                start_new_session=True,
                            )
                            self.proc = proc
                    if proc is None:
                        outcome = "cancelled"
                    else:
                        exit_code = proc.wait()
                        with self.lock:
                            self.proc = None
                            cancelled = job.id in self.cancel_requested
                        outcome = "cancelled" if cancelled else ("passed" if exit_code == 0 else "failed")
                        log.write(f"\n[control panel] exit code {exit_code}\n")

                with self.lock:
                    step.status, step.exit_code, step.finished_at = outcome, exit_code, _now()
                    self._save()
                if outcome == "failed":
                    any_failed = True
                    if not step.continue_on_failure:
                        log.write("[control panel] stopping: this step must succeed for the next ones\n")
                        with self.lock:
                            for later in job.steps[index + 1 :]:
                                later.status = "skipped"
                            self._save()
                        break

            # "cancelled" only if a step actually was — a cancel that lands after the last step changes nothing
            if any(step.status == "cancelled" for step in job.steps):
                status = "cancelled"
                log.write("\n[control panel] cancelled\n")
            else:
                status = "failed" if any_failed else "passed"
                log.write(f"\n[control panel] finished: {status}\n")
        return status

    def _wait(self, job: Job, step: Step, log) -> str:
        start = time.time()
        if step.wait_from_step is not None and job.steps[step.wait_from_step].finished_at:
            start = datetime.fromisoformat(job.steps[step.wait_from_step].finished_at).timestamp()
        step.wait_until = start + step.wait_seconds
        remaining = step.wait_until - time.time()
        log.write(f"waiting {max(0, round(remaining / 60))} more minute(s) — use 'Skip wait' to continue now\n")
        while time.time() < step.wait_until:
            if job.id in self.cancel_requested:
                return "cancelled"
            if job.id in self.skip_wait_requested:
                log.write("[control panel] wait skipped\n")
                break
            time.sleep(1)
        return "passed"


def _display_arg(arg: str) -> str:
    arg = os.path.relpath(arg, ROOT_DIR) if arg == PYTHON else arg
    return f"'{arg}'" if re.search(r"[\s\[\]]", arg) else arg


def _terminate(proc: subprocess.Popen) -> None:
    try:
        os.killpg(proc.pid, signal.SIGTERM)
        proc.wait(timeout=KILL_GRACE_SECONDS)
    except subprocess.TimeoutExpired:
        with contextlib.suppress(ProcessLookupError):  # the group may exit between the timeout and the kill
            os.killpg(proc.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass


# ------------------------------------------------------------------------------------------- reads


def list_reports() -> list[dict]:
    reports = []
    for path in ROOT_DIR.glob("test-overview-*.html"):
        match = REPORT_NAME.match(path.name)
        if not match:
            continue
        stat = path.stat()
        reports.append(
            {
                "name": path.name,
                "date": match.group(1),
                "env": match.group(2),
                "modified_at": datetime.fromtimestamp(stat.st_mtime, UTC).isoformat(timespec="seconds"),
                "size": stat.st_size,
            }
        )
    return sorted(reports, key=lambda r: r["modified_at"], reverse=True)


def pending_manifest_path(env: str) -> Path:
    return ROOT_DIR / f"deliverable-manifest-{env}.json"


def _archive_dir(env: str) -> Path:
    return ROOT_DIR / f".deliverable-manifest-archive-{env}"


def archived_manifest_path(env: str, name: str) -> Path | None:
    if not isinstance(name, str) or not ARCHIVED_MANIFEST_NAME.match(name):
        return None
    path = _archive_dir(env) / name
    return path if path.is_file() else None


def _read_manifest_file(path: Path) -> dict | None:
    """None if the file is gone (the collector moves the pending manifest as it reads it) or isn't a manifest."""
    try:
        data = json.loads(path.read_text())
    except (json.JSONDecodeError, OSError):
        return None
    return data if isinstance(data, dict) and isinstance(data.get("cases", []), list) else None


_summary_cache: dict[tuple[Path, float], dict] = {}


def _manifest_summary(name: str, source: str, path: Path) -> dict:
    try:
        key = (path, path.stat().st_mtime)
    except OSError:
        key = None
    if key in _summary_cache:
        return _summary_cache[key]
    data = _read_manifest_file(path) or {}
    cases = data.get("cases", [])
    summary = {
        "name": name,
        "source": source,
        "file": path.name,
        "generated_at": data.get("generated_at"),
        "cases": len(cases),
        "started": sum(1 for c in cases if c.get("status") == "started"),
        "types": [c.get("type_label") for c in cases],
    }
    if key is not None:
        _summary_cache[key] = summary
    return summary


def list_manifests(env: str) -> list[dict]:
    """The pending manifest first (if any), then archived ones newest first. Archived manifests are the
    collector's untouched input copies, so their cases are still "started" and can be collected again."""
    manifests = []
    if pending_manifest_path(env).is_file():
        manifests.append(_manifest_summary(PENDING_MANIFEST, "pending", pending_manifest_path(env)))
    for path in sorted(_archive_dir(env).glob("*.json"), reverse=True):
        if ARCHIVED_MANIFEST_NAME.match(path.name):
            manifests.append(_manifest_summary(path.name, "archived", path))
    return manifests


def read_manifest(env: str, name: str | None = None) -> dict:
    if name is None:
        # default view: the pending manifest, else the last one the collector took (names sort by time)
        if pending_manifest_path(env).is_file():
            name = PENDING_MANIFEST
        else:
            archived = sorted(p.name for p in _archive_dir(env).glob("*.json") if ARCHIVED_MANIFEST_NAME.match(p.name))
            if not archived:
                return {"source": None, "cases": []}
            name = archived[-1]
    path = pending_manifest_path(env) if name == PENDING_MANIFEST else archived_manifest_path(env, name)
    if path is None or not path.is_file():
        return {"source": None, "name": name, "cases": [], "error": "no such manifest"}
    source = "pending" if name == PENDING_MANIFEST else "archived"
    data = _read_manifest_file(path)
    if data is None:
        return {"source": source, "name": name, "file": path.name, "cases": [], "error": "unreadable manifest"}
    return {
        "source": source,
        "name": name,
        "file": path.name,
        "generated_at": data.get("generated_at"),
        "cases": data.get("cases", []),
    }


def check_manifest_status(env: str, name: str | None = None) -> dict:
    """Ask the API whether the manifest's deliverables have finished generating (scripts/check_deliverable_status.py).
    Run as a subprocess: utils.config reads the env when it's imported, so one panel process can't switch it. It
    uses the env file's account, so deliverables a job made under another account show as "unknown"."""
    manifest = read_manifest(env, name)
    if not manifest.get("source"):
        return {"error": manifest.get("error") or f"no manifest for {env}", "results": []}
    name = manifest["name"]
    path = pending_manifest_path(env) if name == PENDING_MANIFEST else archived_manifest_path(env, name)
    if path is None:
        return {"error": "no such manifest", "results": []}
    try:
        proc = subprocess.run(
            [PYTHON, STATUS_CHECKER, "--manifest", str(path), "--json"],
            cwd=ROOT_DIR,
            env={**os.environ, "ENV": env, "PYTHONPATH": str(ROOT_DIR)},
            capture_output=True,
            text=True,
            timeout=STATUS_CHECK_TIMEOUT_SECONDS,
        )
    except subprocess.TimeoutExpired:
        return {"error": f"status check took over {STATUS_CHECK_TIMEOUT_SECONDS}s", "results": []}
    try:
        data = json.loads(proc.stdout.strip().splitlines()[-1])
    except (IndexError, json.JSONDecodeError):
        tail = (proc.stderr or proc.stdout).strip().splitlines()[-1:] or ["no output"]
        return {"error": f"status check failed: {tail[0][:300]}", "results": []}
    return {"name": name, "checked_at": _now(), "results": data["results"]}


def panel_config() -> dict:
    return {
        "envs": [{"name": e, "available": _env_available(e)} for e in ENVS],
        "deliverable_types": [
            {"slug": t.slug, "label": t.label, "requires_document": t.requires_document}
            for t in DELIVERABLE_TYPES.values()
        ],
        "custom_workflow_cases": [{"key": k, "label": label} for k, label in CUSTOM_WORKFLOW_CASES],
        "chat_tests": [{"name": t, "label": t.removeprefix("test_").replace("_", " ")} for t in _chat_tests()],
        "checks": [{"key": k, "label": label, "default": k not in OPT_IN_CHECKS} for k, label in COLLECTOR_CHECKS],
        "cleanup_targets": [{"key": k, "label": k.replace("_", " ")} for k in CLEANUP_SCRIPTS],
    }


# -------------------------------------------------------------------------------------------- http


class Handler(BaseHTTPRequestHandler):
    runner: JobRunner
    port: int
    server_version = "CignoQAControlPanel/1"

    def log_message(self, fmt, *args):  # keep the terminal quiet — the panel polls every couple of seconds
        pass

    def _host_ok(self) -> bool:
        host = (self.headers.get("Host") or "").lower()
        return host in {f"127.0.0.1:{self.port}", f"localhost:{self.port}"}

    def _send_json(self, payload, status: HTTPStatus = HTTPStatus.OK) -> None:
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _send_file(self, path: Path, content_type: str) -> None:
        body = path.read_bytes()
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _error(self, status: HTTPStatus, message: str) -> None:
        self._send_json({"error": message}, status)

    def _env_param(self, query: dict) -> str | None:
        env = (query.get("env") or ["dev"])[0]
        return env if env in ENVS else None

    def do_GET(self):
        if not self._host_ok():
            return self._error(HTTPStatus.FORBIDDEN, "bad host")
        url = urlparse(self.path)
        query = parse_qs(url.query)
        path = url.path

        if path == "/":
            return self._send_file(PAGE_PATH, "text/html; charset=utf-8")
        if path == "/api/config":
            return self._send_json(panel_config())
        if path == "/api/jobs":
            return self._send_json(
                {
                    "jobs": self.runner.snapshot(),
                    "panel": {
                        "changed": changed_server_code(),
                        "page_version": PAGE_PATH.stat().st_mtime,
                        "busy": self.runner.busy(),
                    },
                }
            )
        if match := re.fullmatch(r"/api/jobs/([\w-]+)/log", path):
            job = self.runner.get(match.group(1))
            if not job:
                return self._error(HTTPStatus.NOT_FOUND, "no such job")
            raw_offset = (query.get("offset") or ["0"])[0]
            if not raw_offset.isdigit():
                return self._error(HTTPStatus.BAD_REQUEST, "bad offset")
            offset, chunk, size = int(raw_offset), b"", 0
            if job.log_path.is_file():
                with job.log_path.open("rb") as f:
                    size = f.seek(0, os.SEEK_END)
                    offset = min(offset, size)
                    f.seek(offset)
                    chunk = _whole_utf8(f.read(MAX_LOG_CHUNK))
            # advance by the bytes actually consumed — not by the re-encoded text, which drifts on any
            # replacement character
            text = chunk.decode("utf-8", errors="replace")
            return self._send_json({"text": text, "offset": offset + len(chunk), "size": size, "status": job.status})
        if path == "/api/reports":
            return self._send_json(
                {"reports": list_reports(), "allure": (ROOT_DIR / "allure-report" / "index.html").is_file()}
            )
        if path == "/api/manifest":
            if not (env := self._env_param(query)):
                return self._error(HTTPStatus.BAD_REQUEST, "bad env")
            return self._send_json(read_manifest(env, (query.get("name") or [None])[0]))
        if path == "/api/manifest/status":
            if not (env := self._env_param(query)):
                return self._error(HTTPStatus.BAD_REQUEST, "bad env")
            return self._send_json(check_manifest_status(env, (query.get("name") or [None])[0]))
        if path == "/api/manifests":
            if not (env := self._env_param(query)):
                return self._error(HTTPStatus.BAD_REQUEST, "bad env")
            return self._send_json({"manifests": list_manifests(env)})
        if match := re.fullmatch(r"/reports/([\w.-]+)", path):
            name = match.group(1)
            report = ROOT_DIR / name
            if not REPORT_NAME.match(name) or not report.is_file():
                return self._error(HTTPStatus.NOT_FOUND, "no such report")
            return self._send_file(report, "text/html; charset=utf-8")
        if path == "/allure":
            allure = ROOT_DIR / "allure-report" / "index.html"
            if not allure.is_file():
                return self._error(HTTPStatus.NOT_FOUND, "no allure report yet")
            return self._send_file(allure, "text/html; charset=utf-8")
        return self._error(HTTPStatus.NOT_FOUND, "not found")

    def do_POST(self):
        if not self._host_ok():
            return self._error(HTTPStatus.FORBIDDEN, "bad host")
        if self.headers.get("X-Control-Panel") != "1":
            return self._error(HTTPStatus.FORBIDDEN, "missing panel header")
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return self._error(HTTPStatus.BAD_REQUEST, "bad Content-Length")
        if not 0 <= length <= MAX_BODY_BYTES:
            return self._error(HTTPStatus.BAD_REQUEST, "body too large")
        try:
            body = json.loads(self.rfile.read(length) or b"{}") if length else {}
        except (json.JSONDecodeError, UnicodeDecodeError):
            return self._error(HTTPStatus.BAD_REQUEST, "invalid JSON")
        if not isinstance(body, dict):
            return self._error(HTTPStatus.BAD_REQUEST, "expected a JSON object")

        path = urlparse(self.path).path
        if path == "/api/jobs":
            try:
                account = parse_account(body.get("account"))
                email, password = account or (None, None)
                job = build_job(body.get("kind"), body.get("env"), body.get("options") or {}, email)
            except (OptionError, ValueError, TypeError) as e:
                return self._error(HTTPStatus.BAD_REQUEST, str(e))
            try:
                return self._send_json(self.runner.submit(job, password).to_dict(), HTTPStatus.CREATED)
            except OptionError as e:
                return self._error(HTTPStatus.CONFLICT, str(e))
        if path == "/api/restart":
            if not self.runner.begin_restart():
                return self._error(HTTPStatus.CONFLICT, "a job is running or queued — restart once it finishes")
            self._send_json({"ok": True})
            threading.Thread(target=_restart, args=(self.server,), daemon=True).start()
            return None
        if match := re.fullmatch(r"/api/jobs/([\w-]+)/(cancel|skip-wait)", path):
            job_id, action = match.groups()
            ok = self.runner.cancel(job_id) if action == "cancel" else self.runner.skip_wait(job_id)
            return self._send_json({"ok": ok}, HTTPStatus.OK if ok else HTTPStatus.CONFLICT)
        return self._error(HTTPStatus.NOT_FOUND, "not found")


_restart_requested = threading.Event()


def _restart(server: ThreadingHTTPServer) -> None:
    """Stop serving so main() can re-exec the panel (see there)."""
    time.sleep(0.3)  # let the response reach the browser
    _restart_requested.set()
    server.shutdown()


def _whole_utf8(chunk: bytes) -> bytes:
    """Drop a trailing, incomplete multi-byte UTF-8 sequence — it's read again, whole, with the next chunk."""
    for back in range(1, min(4, len(chunk)) + 1):
        byte = chunk[-back]
        if byte & 0xC0 != 0x80:  # found the sequence's lead byte (or plain ASCII)
            length = 1 if byte < 0x80 else 2 if byte >> 5 == 0b110 else 3 if byte >> 4 == 0b1110 else 4
            return chunk if back >= length else chunk[:-back]
    return chunk


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()

    Handler.runner = JobRunner()
    Handler.port = args.port
    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    print(
        f"Cigno QA control panel on http://127.0.0.1:{args.port} — Ctrl+C to stop (a running job is stopped too)",
        flush=True,
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        proc = Handler.runner.proc
        if proc and proc.poll() is None:
            _terminate(proc)
        server.server_close()
    if _restart_requested.is_set():
        # re-exec in place (same interpreter, port and arguments) so code edits take effect; the listening socket
        # is closed above and isn't inheritable, so the new process binds the port again
        print("Restarting the control panel to pick up code changes…", flush=True)
        try:
            os.execv(sys.executable, [sys.executable, str(Path(__file__).resolve()), *sys.argv[1:]])
        except OSError as e:
            print(f"Restart failed ({e}) — start the panel again by hand.", file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
