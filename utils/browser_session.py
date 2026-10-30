import sys
from contextlib import contextmanager

from playwright.sync_api import sync_playwright

from pages.login_page import LoginPage
from utils import config


@contextmanager
def authenticated_page(headless: bool = True, **context_options):
    """Log in to config.BASE_URL as the configured test user and yield the page.

    Use page.request.get/post/delete(...) for authenticated API calls — the
    APIRequestContext shares cookies with the browser context that logged in.
    """
    if not config.TEST_USER_EMAIL or not config.TEST_USER_PASSWORD:
        sys.exit(f"TEST_USER_EMAIL / TEST_USER_PASSWORD not set in .env.{config.ENV}")

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=headless, args=["--no-first-run", "--no-default-browser-check"])
        context = browser.new_context(base_url=config.BASE_URL, **context_options)
        page = context.new_page()
        try:
            LoginPage(page).log_in_to_app(config.TEST_USER_EMAIL, config.TEST_USER_PASSWORD)
            yield page
        finally:
            context.close()
            browser.close()
