import time

import allure
import pytest
from playwright.sync_api import Page

from pages.dashboard_page import DashboardPage
from pages.left_nav_page import LeftNavPage
from utils.deliverable_prompts import CLIENT_WEBSITES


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
        suffix = str(int(time.time() * 1000))
        project_name = f"{client_label} QA Automation Project {suffix}"

        with allure.step(f"Set up project for this deliverable case under client {client_label}"):
            if not left_nav.has_client(client_label):
                left_nav.add_client(client_label, CLIENT_WEBSITES.get(client_label, ""))
            left_nav.add_project(client_label, project_name)

        return client_label, project_name

    yield make
