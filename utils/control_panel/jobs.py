"""Jobs and the runner that executes them, one at a time, persisted to logs/control-panel/jobs.json.

One at a time because every pytest run wipes allure-results/ (--clean-alluredir), which the chat collector reads,
and the deliverable collector consumes the manifest the generation run writes.
"""

import contextlib
import json
import os
import re
import signal
import subprocess
import threading
import time
from collections import deque
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import TextIO

from utils.control_panel.settings import JOBS_PATH, KILL_GRACE_SECONDS, MAX_JOBS_KEPT, PYTHON, ROOT_DIR, STATE_DIR, now

ACTIVE_STATUSES = ("queued", "running")


class OptionError(ValueError):
    """A request the panel refuses — the message is shown to the user."""


@dataclass
class Step:
    label: str
    argv: list[str] | None = None  # None: a wait step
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
    created_at: str = field(default_factory=now)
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
        return cls(**{**data, "steps": [Step(**step) for step in data["steps"]]})


class JobRunner:
    """Queue + single worker thread. Every state change is saved to jobs.json under the lock, so the page's
    polling never sees a half-updated job."""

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

    # ------------------------------------------------------------------------------ persistence
    def _load(self) -> None:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        if not JOBS_PATH.is_file():
            return
        try:
            for data in json.loads(JOBS_PATH.read_text()):
                job = Job.from_dict(data)
                if job.status in ACTIVE_STATUSES:
                    job.status = "interrupted"  # the panel was stopped while this was pending
                    job.finished_at = job.finished_at or now()
                    for step in job.steps:
                        if step.status in ("pending", "running"):
                            step.status = "cancelled"
                self.jobs[job.id] = job
        except (json.JSONDecodeError, TypeError, KeyError):
            pass

    def _save(self) -> None:
        with self.lock:
            ordered = sorted(self.jobs.values(), key=lambda j: j.created_at)
            finished = [j for j in ordered if j.status not in ACTIVE_STATUSES]
            pruned = {j.id for j in finished[: max(0, len(ordered) - MAX_JOBS_KEPT)]}  # oldest finished only
            for job_id in pruned:
                self.jobs[job_id].log_path.unlink(missing_ok=True)
            jobs = [j for j in ordered if j.id not in pruned]
            self.jobs = {j.id: j for j in jobs}
            tmp = JOBS_PATH.with_suffix(".tmp")
            tmp.write_text(json.dumps([j.to_dict() for j in jobs], indent=1), encoding="utf-8")
            tmp.replace(JOBS_PATH)

    # ------------------------------------------------------------------------------ public API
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
            if not job or job.status not in ACTIVE_STATUSES:
                return False
            if job.status == "queued":
                self.queue.remove(job_id)
                job.status, job.finished_at = "cancelled", now()
                for step in job.steps:
                    step.status = "cancelled"
                self.passwords.pop(job_id, None)
                self._save()
                return True
            self.cancel_requested.add(job_id)
            proc = self.proc
        if proc and proc.poll() is None:
            threading.Thread(target=terminate, args=(proc,), daemon=True).start()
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

    def stop_running_process(self) -> None:
        """On shutdown: a job's process runs in its own session, so it would outlive the panel otherwise."""
        proc = self.proc
        if proc and proc.poll() is None:
            terminate(proc)

    # ------------------------------------------------------------------------------ worker
    def _worker(self) -> None:
        while True:
            with self.lock:
                while not self.queue:
                    self.wake.wait()
                job = self.jobs.get(self.queue.popleft())
                if job is None:
                    continue
                job.status, job.started_at = "running", now()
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
                            step.status, step.finished_at = "failed", now()
                        elif step.status == "pending":
                            step.status = "skipped"
            # the job stops counting as busy() only here, after its final save — a restart can't slip in earlier
            with self.lock:
                job.status = status
                job.finished_at, job.current_step = now(), None
                self.cancel_requested.discard(job.id)
                self.skip_wait_requested.discard(job.id)
                self.passwords.pop(job.id, None)
                self._save()

    def _job_env(self, job: Job) -> dict[str, str]:
        env = {**os.environ, "ENV": job.env, "PYTHONPATH": str(ROOT_DIR), "PYTHONUNBUFFERED": "1"}
        # never inherit an account override the panel itself was started with
        env.pop("TEST_USER_EMAIL_OVERRIDE", None)
        env.pop("TEST_USER_PASSWORD_OVERRIDE", None)
        if job.account_email:  # read by utils/config.py
            with self.lock:
                env["TEST_USER_EMAIL_OVERRIDE"] = job.account_email
                env["TEST_USER_PASSWORD_OVERRIDE"] = self.passwords.get(job.id, "")
        return env

    def _run(self, job: Job) -> str:
        """Runs the job's steps and returns its final status (the worker records it)."""
        env = self._job_env(job)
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
                    step.status, step.started_at = "running", now()
                    self._save()
                log.write(f"\n===== Step {index + 1}/{len(job.steps)}: {step.label} =====\n")

                if step.argv is None:
                    outcome, exit_code = self._wait(job, step, log), None
                else:
                    outcome, exit_code = self._run_command(job, step, env, log)

                with self.lock:
                    step.status, step.exit_code, step.finished_at = outcome, exit_code, now()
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

    def _run_command(self, job: Job, step: Step, env: dict[str, str], log: TextIO) -> tuple[str, int | None]:
        shown_env = "".join(f"{k}={v} " for k, v in step.env.items())
        log.write("$ " + shown_env + " ".join(_display_arg(a) for a in step.argv) + "\n\n")
        with self.lock:
            # start under the lock: cancel() either flagged the job first (so it never starts) or finds this
            # process in self.proc and terminates it
            if job.id in self.cancel_requested:
                return "cancelled", None
            proc = subprocess.Popen(
                step.argv,
                cwd=ROOT_DIR,
                env={**env, **step.env},
                stdout=log,
                stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
                start_new_session=True,  # its own process group, so cancel can stop pytest's children too
            )
            self.proc = proc
        exit_code = proc.wait()
        with self.lock:
            self.proc = None
            cancelled = job.id in self.cancel_requested
        log.write(f"\n[control panel] exit code {exit_code}\n")
        return ("cancelled" if cancelled else "passed" if exit_code == 0 else "failed"), exit_code

    def _wait(self, job: Job, step: Step, log: TextIO) -> str:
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
    """The log's copy of the command line: the interpreter repo-relative, args with spaces/brackets quoted."""
    arg = os.path.relpath(arg, ROOT_DIR) if arg == PYTHON else arg
    return f"'{arg}'" if re.search(r"[\s\[\]]", arg) else arg


def terminate(proc: subprocess.Popen) -> None:
    """SIGTERM the step's process group, SIGKILL it if it hasn't exited after KILL_GRACE_SECONDS."""
    try:
        os.killpg(proc.pid, signal.SIGTERM)
        proc.wait(timeout=KILL_GRACE_SECONDS)
    except subprocess.TimeoutExpired:
        with contextlib.suppress(ProcessLookupError):  # the group may exit between the timeout and the kill
            os.killpg(proc.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
