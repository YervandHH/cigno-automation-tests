"""Paths, limits and the fixed menu of repo commands the control panel can run."""

import os
import re
import sys
import uuid
from datetime import UTC, datetime
from pathlib import Path

from utils.custom_workflow_cases import SAVED_WORKFLOW_CASES

ROOT_DIR = Path(__file__).resolve().parents[2]
PYTHON = sys.executable
ENVS = ["dev", "stage", "prod"]

PAGE_PATH = ROOT_DIR / "scripts" / "control_panel.html"
ALLURE_INDEX = ROOT_DIR / "allure-report" / "index.html"
STATE_DIR = ROOT_DIR / "logs" / "control-panel"
JOBS_PATH = STATE_DIR / "jobs.json"

MAX_JOBS_KEPT = 100
MAX_LOG_CHUNK = 256 * 1024
MAX_BODY_BYTES = 1024 * 1024
KILL_GRACE_SECONDS = 10
STATUS_CHECK_TIMEOUT_SECONDS = 180
MAX_DELIVERABLE_URLS = 20
MAX_WAIT_MINUTES = 180
MAX_CLEANUP_DAYS = 365

# ------------------------------------------------------------------------------------- commands
UI_GENERATION_TEST = "tests/ui/deliverables/test_deliverable_generation.py::test_generate_deliverable"
API_GENERATION_TEST = "tests/api/deliverables/test_deliverable_generation_api.py::test_generate_deliverable_via_api"
UI_CUSTOM_WORKFLOW_TEST = "tests/ui/deliverables/test_custom_workflow_generation.py"
API_CUSTOM_WORKFLOW_TEST = "tests/api/deliverables/test_custom_workflow_api.py"
CHAT_TESTS_DIR = "tests/ui/chat"
COLLECTOR = "scripts/collect_deliverable_results_and_notify.py"
CHAT_COLLECTOR = "scripts/collect_chat_results.py"
STATUS_CHECKER = "scripts/check_deliverable_status.py"
COMMIT_HISTORY = "scripts/commit_qa_history.py"
CLEANUP_SCRIPTS = {
    "projects": "scripts/cleanup_old_projects.py",
    "chats": "scripts/cleanup_old_chats.py",
    "work_sessions": "scripts/cleanup_old_work_sessions.py",
}

# ------------------------------------------------------------------------------------- options
RUNNERS = ("ui", "api")
DELIVERABLE_FLOWS = ("auto", "brief", "typed")
OUTPUT_FORMATS = ("pptx", "word")  # mirrors utils/config.py OUTPUT_FORMATS
# (key, label) of every custom-workflow case: the ad-hoc one plus each saved structure (see utils/custom_workflow_cases)
CUSTOM_WORKFLOW_CASES = [("adhoc", "Ad-hoc agents (Market Entry + Regulatory Impact)")] + [
    (case.slug, f"Saved: {case.name}") for case in SAVED_WORKFLOW_CASES
]
# Keys the collector's --only-checks accepts, in report order: a copy of CHECK_ORDER in utils/deliverable_qa/common.py
# (importing it would import utils.config, which loads one env's file at import time).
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
# Unchecked unless picked — the collector leaves these out when it isn't given --only-checks (common.OPT_IN_CHECKS).
OPT_IN_CHECKS = {"layout_geometry", "slide_design"}

# ------------------------------------------------------------------------------------- file names
PENDING_MANIFEST = "pending"
# what the collector's load_manifest() names its archive copies: %Y-%m-%dT%H-%M-%S.json
ARCHIVED_MANIFEST_NAME = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}-\d{2}-\d{2}\.json$")
# what the app links a deliverable as: <origin>/deliverable/<24-hex id>
DELIVERABLE_URL = re.compile(r"^https://[\w.-]+(?::\d+)?/deliverable/([0-9a-f]{24})/?$")
REPORT_NAME = re.compile(r"^test-overview-(\d{4}-\d{2}-\d{2})-([a-z]+)(?:-[\w-]+)?\.html$")


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def timestamped_id() -> str:
    """Job ids and URL-manifest names: sortable by creation time, unique within a second."""
    return f"{datetime.now():%Y%m%d-%H%M%S}-{uuid.uuid4().hex[:6]}"


def chat_tests() -> list[str]:
    return sorted(p.stem for p in (ROOT_DIR / CHAT_TESTS_DIR).glob("test_*.py"))


def env_available(env: str) -> bool:
    return (ROOT_DIR / f".env.{env}").is_file() or (
        (ROOT_DIR / f".env.{env}.enc").is_file() and bool(os.environ.get("ENV_SECRET_KEY"))
    )
