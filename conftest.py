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
from utils.deliverable_cases import Manifest

MANIFEST_PATH = config.MANIFEST_PATH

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


# What a bare `pytest` (no path, no -m) leaves out: real deliverable generations (billable, minutes each), the chat
# regression (LLM calls) and tests/setup (creates real workspaces and users). Name a path or a marker to run them.
LIVE_ONLY_DIRS = ("tests/ui/deliverables", "tests/api/deliverables", "tests/ui/chat", "tests/setup")


def pytest_collection_modifyitems(config, items) -> None:
    if config.args_source != pytest.Config.ArgsSource.TESTPATHS or config.option.markexpr:
        return
    root = Path(config.rootpath)
    live_only = [root / d for d in LIVE_ONLY_DIRS]
    keep, skipped = [], []
    for item in items:
        (skipped if any(item.path.is_relative_to(d) for d in live_only) else keep).append(item)
    if skipped:
        config.hook.pytest_deselected(items=skipped)
        items[:] = keep
        config.get_terminal_writer().line(
            f"bare `pytest`: deselected {len(skipped)} live test(s) under {', '.join(LIVE_ONLY_DIRS)} — "
            "pass a path (or -m) to run them"
        )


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
    cases = Manifest()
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


# Session-scoped so the whole run logs in through Auth0 once; each deliverable test opens its own tab in this context
# (tests/ui/deliverables/conftest.py overrides `page` for that).
@pytest.fixture(scope="session")
def logged_in_context(browser: Browser, base_url: str, credentials: tuple[str, str]):
    context = browser.new_context(base_url=base_url)
    login_page = context.new_page()
    LoginPage(login_page).log_in_to_app(*credentials)
    login_page.close()

    yield context

    context.close()


# ---- throwaway workspaces and users (utils/test_accounts.py) -------------------------------------------------------
# Everything below is created on demand and deleted again: a test's own data when the test ends, the run's shared
# workspace when the session ends. What isn't deleted (or a crashed run) stays in .test-data/<run>.json for
# scripts/cleanup_test_accounts.py.

RUN_SCOPE = "run"


@pytest.fixture(scope="session")
def test_accounts(playwright, browser: Browser):
    from utils.admin_api import AdminApi
    from utils.test_accounts import TestAccounts, TestDataRegistry, new_run_id

    accounts = TestAccounts(playwright, browser, AdminApi.login(playwright), TestDataRegistry(new_run_id()))
    yield accounts

    failures = accounts.cleanup()
    if failures:
        warnings.warn(
            f"Test data not deleted (still in {accounts.registry.path.name}; run scripts/cleanup_test_accounts.py):\n"
            + "\n".join(failures),
            stacklevel=2,
        )


class TestData:
    """One test's view of test_accounts: what it creates is deleted when it ends."""

    __test__ = False  # named Test*, but not a test class: keeps pytest from collecting it

    def __init__(self, accounts, scope: str):
        self.accounts = accounts
        self.scope = scope

    def workspace(self):
        return self.accounts.create_workspace(self.scope)

    def user(self, workspace, role: str, **access):
        return self.accounts.add_user(workspace, role, self.scope, **access)

    def client(self, workspace, name: str | None = None) -> str:
        return self.accounts.create_client(workspace, self.scope, name)

    def project(self, workspace, client_id: str, name: str | None = None) -> str:
        return self.accounts.create_project(workspace, client_id, self.scope, name)

    def invite_to_deliverable(self, workspace, deliverable_id: str, account, role: str = "viewer") -> None:
        self.accounts.invite_to_deliverable(workspace, deliverable_id, account, role, self.scope)

    def share_deliverable(self, workspace, deliverable_id: str, account, version_major: int | None = None) -> None:
        self.accounts.share_deliverable(workspace, deliverable_id, account, self.scope, version_major)

    def share_externally(self, workspace, deliverable_id: str) -> str:
        return self.accounts.share_externally(workspace, deliverable_id, self.scope)

    def public_link(self, workspace, deliverable_id: str) -> str:
        return self.accounts.public_link(workspace, deliverable_id, self.scope)


@pytest.fixture(scope="session")
def qa_workspace(test_accounts):
    """One workspace shared by the whole run (its Owner included) — deleted when the session ends. Tests that
    change workspace-wide state (members count, organization settings) should use fresh_workspace instead."""
    return test_accounts.create_workspace(RUN_SCOPE)


@pytest.fixture
def test_data(test_accounts, request):
    data = TestData(test_accounts, request.node.nodeid)
    yield data
    failures = test_accounts.cleanup(data.scope)
    if failures:
        warnings.warn(f"{request.node.nodeid}: test data not deleted:\n" + "\n".join(failures), stacklevel=2)


@pytest.fixture(scope="session")
def env_workspace(playwright, test_accounts, credentials):
    """The .env account's own workspace — it has generated deliverables, which fresh workspaces don't. Users,
    clients and shares a test adds to it are still deleted; the workspace itself is left alone."""
    from utils.api_auth import api_login
    from utils.cigno_api import CignoApi

    return test_accounts.attach_workspace(CignoApi(api_login(playwright, config.BASE_URL, *credentials)))


@pytest.fixture(scope="session")
def generated_deliverable(env_workspace) -> str:
    """Id of a deliverable in env_workspace whose generation finished (karapp says so — the deliverable record
    itself stays "draft" either way). Newest first."""
    from utils.deliverable_status import FINISHED, check_case

    api = env_workspace.owner_api
    found = []

    def walk(node):
        if node.get("type") == "deliverable":
            found.append(node.get("id"))
        for child in node.get("children") or []:
            walk(child)

    for item in api.menu()["rootItems"]:
        walk(item)
    for deliverable_id in sorted(filter(None, found), reverse=True):  # ObjectIds sort by creation time
        url = f"{config.BASE_URL}/deliverable/{deliverable_id}"
        if check_case(api, {"deliverable_url": url})["state"] == FINISHED:
            return deliverable_id
    pytest.skip("No finished deliverable in the .env account's workspace")


@pytest.fixture
def fresh_workspace(test_data):
    """A workspace of the test's own, deleted (with all its users) when the test ends."""
    return test_data.workspace()


@pytest.fixture
def login_as(playwright, browser: Browser, base_url: str):
    """login_as(account) -> a Page signed in as that account (API login, session cookies handed to a new context)."""
    from utils.api_auth import api_login

    contexts = []

    def open_page(account) -> Page:
        api = api_login(playwright, base_url, account.email, account.password)
        try:
            context = browser.new_context(base_url=base_url, storage_state=api.storage_state())
        finally:
            api.dispose()
        contexts.append(context)
        page = context.new_page()
        page.goto("/dashboard")
        return page

    yield open_page
    for context in contexts:
        with contextlib.suppress(Error):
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
