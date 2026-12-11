from collections.abc import Callable
from urllib.parse import urlparse

import allure
import pytest
from playwright.sync_api import Page

from pages.dashboard_page import DashboardPage
from pages.left_nav_page import LeftNavPage
from utils.deliverable_cases import qa_project_name
from utils.deliverable_prompts import CLIENT_WEBSITES

# After Generate, the deliverable page starts the karapp run and only then writes the research record that links
# the deliverable to it (POST /api/research). Moving on before that leaves the deliverable empty for good, so the
# tests wait for that call.
RESEARCH_LINK_TIMEOUT_MS = 120_000


def _is_research_link(response) -> bool:
    return response.request.method == "POST" and urlparse(response.url).path == "/api/research"


@pytest.fixture
def page(logged_in_context) -> Page:
    """Overrides pytest-playwright's `page` for these tests: the logged-in tab they drive is then also the one
    the diagnostics listeners and the failure hook (both read `page`) see, instead of an unused blank page."""
    session_page = logged_in_context.new_page()
    DashboardPage(session_page).goto("/dashboard")
    DashboardPage(session_page).expect_loaded()

    yield session_page

    session_page.close()


@pytest.fixture
def logged_in_session_page(page: Page) -> Page:
    return page


@pytest.fixture
def client_and_project(logged_in_session_page: Page):
    left_nav = LeftNavPage(logged_in_session_page)

    def make(client_label: str) -> tuple[str, str]:
        project_name = qa_project_name(client_label)

        with allure.step(f"Set up project for this deliverable case under client {client_label}"):
            if not left_nav.has_client(client_label):
                left_nav.add_client(client_label, CLIENT_WEBSITES.get(client_label, ""))
            left_nav.add_project(client_label, project_name)

        return client_label, project_name

    yield make


@pytest.fixture
def start_generation(logged_in_session_page: Page):
    """start_generation(generate) clicks Generate (the given page action) and waits until the deliverable is linked
    to its run and the page is on the deliverable."""
    page = logged_in_session_page

    def run(generate: Callable[[], None]) -> None:
        with page.expect_response(_is_research_link, timeout=RESEARCH_LINK_TIMEOUT_MS) as link:
            generate()
        assert link.value.ok, f"Linking the deliverable to its run failed: POST /api/research → {link.value.status}"
        assert "/deliverable/" in page.url, f"Not on a deliverable page: {page.url}"

    return run
