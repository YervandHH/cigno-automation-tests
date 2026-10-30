import contextlib
import json
import os
import random
import shutil
import subprocess
import warnings
from datetime import UTC, datetime
from pathlib import Path

import allure
import pytest
from playwright.sync_api import Browser, Error, Page

from pages.login_page import LoginPage
from utils import config
from utils.api_client import ApiClient

MANIFEST_PATH = config.ROOT_DIR / f"deliverable-manifest-{config.ENV}.json"

# Each chat case module picks its random case at import time, from its own *_CASE_SEED env var (random when
# unset). Pin every unset one here — conftest loads before the test modules — and report them, so a run's
# test ids can be reproduced: export the printed values and rerun.
CHAT_CASE_SEED_VARS = (
    "COMPETITIVE_CASE_SEED",
    "FRENCH_CASE_SEED",
    "MULTITURN_CASE_SEED",
    "OUT_OF_SCOPE_CASE_SEED",
    "REGULATORY_CASE_SEED",
    "THIN_BRIEF_CASE_SEED",
    "WORKFLOW_ROUTING_CASE_SEED",
)
for _var in CHAT_CASE_SEED_VARS:
    os.environ.setdefault(_var, str(random.randrange(10**9)))


def _chat_case_seeds() -> str:
    return " ".join(f"{var}={os.environ[var]}" for var in CHAT_CASE_SEED_VARS)


def pytest_report_header(config) -> str:
    return f"chat case seeds (export to reproduce these test ids): {_chat_case_seeds()}"


@pytest.fixture(scope="session")
def browser_type_launch_args(browser_type_launch_args: dict) -> dict:
    # Headless by default (pytest-playwright's own default); pass --headed for a visible browser.
    args = [*browser_type_launch_args.get("args", []), "--no-first-run", "--no-default-browser-check"]
    return {**browser_type_launch_args, "args": args}


@pytest.fixture(scope="session")
def base_url() -> str:
    return config.BASE_URL


@pytest.fixture(scope="session", autouse=True)
def allure_environment(base_url: str) -> None:
    results_dir = Path("allure-results")
    results_dir.mkdir(exist_ok=True)
    seeds = "\n".join(f"{var}={os.environ[var]}" for var in CHAT_CASE_SEED_VARS)
    (results_dir / "environment.properties").write_text(f"BASE_URL={base_url}\n{seeds}\n")


@pytest.fixture(scope="session")
def credentials() -> tuple[str, str]:
    if not config.TEST_USER_EMAIL or not config.TEST_USER_PASSWORD:
        pytest.skip(f"TEST_USER_EMAIL / TEST_USER_PASSWORD not set in .env.{config.ENV}")
    return config.TEST_USER_EMAIL, config.TEST_USER_PASSWORD


@pytest.fixture
def login_page(page: Page) -> LoginPage:
    return LoginPage(page).load()


@pytest.fixture
def logged_in_page(page: Page, credentials: tuple[str, str]) -> Page:
    LoginPage(page).log_in_to_app(*credentials)
    return page


@pytest.fixture
def api_client(base_url: str) -> ApiClient:
    return ApiClient(base_url)


# Shared by the UI and API deliverable-generation runs: both append to the manifest the results collector reads.
@pytest.fixture(scope="session")
def manifest():
    cases = []
    yield cases

    # Merge with whatever is already on disk, keyed by type_label, instead of overwriting it
    # wholesale. Without this, re-running a subset of deliverable types (e.g. retrying one
    # flaky case) would wipe out every other type's results from a prior full run.
    merged = {}
    if MANIFEST_PATH.is_file():
        try:
            existing_cases = json.loads(MANIFEST_PATH.read_text())["cases"]
        except (json.JSONDecodeError, KeyError):
            existing_cases = []
        for case in existing_cases:
            merged[case["type_label"]] = case
    for case in cases:
        merged[case["type_label"]] = case

    MANIFEST_PATH.write_text(
        json.dumps({"generated_at": datetime.now(UTC).isoformat(), "cases": list(merged.values())}, indent=2)
    )


@pytest.fixture(scope="session")
def logged_in_context(browser: Browser, base_url: str, credentials: tuple[str, str]):
    context = browser.new_context(base_url=base_url)
    login_page = context.new_page()
    LoginPage(login_page).log_in_to_app(*credentials)
    login_page.close()

    yield context

    context.close()


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    outcome = yield
    report = outcome.get_result()
    # setup too: a failing login fixture is exactly when the page state is worth seeing
    if report.when in ("setup", "call") and report.failed:
        page = item.funcargs.get("page")
        if page is not None:
            # a crashed/closed page must not replace the real failure with an error raised here
            with contextlib.suppress(Error):
                allure.attach(
                    page.screenshot(),
                    name="failure-screenshot",
                    attachment_type=allure.attachment_type.PNG,
                )
            with contextlib.suppress(Error):
                allure.attach(
                    page.content(),
                    name="page-source",
                    attachment_type=allure.attachment_type.HTML,
                )

        diagnostics = item.funcargs.get("diagnostics")
        if diagnostics is not None:
            allure.attach(
                "\n".join(diagnostics.console_errors) or "(none)",
                name="console-errors",
                attachment_type=allure.attachment_type.TEXT,
            )
            allure.attach(
                "\n".join(diagnostics.network_errors) or "(none)",
                name="network-errors",
                attachment_type=allure.attachment_type.TEXT,
            )


def pytest_sessionfinish(session, exitstatus):
    if session.config.option.collectonly or session.testscollected == 0:
        return  # nothing ran — keep the last report
    if shutil.which("allure") is None:
        warnings.warn(
            "allure command not found — skipping report generation (install with `brew install allure`).",
            stacklevel=2,
        )
        return
    result = subprocess.run(
        ["allure", "generate", "allure-results", "-o", "allure-report", "--clean", "--single-file"],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        warnings.warn(f"allure generate failed:\n{result.stdout}\n{result.stderr}", stacklevel=2)
