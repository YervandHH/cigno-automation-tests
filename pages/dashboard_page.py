import re

import allure
from playwright.sync_api import Page, expect

from pages.base_page import BasePage
from utils import config

# back on the app, past the Auth0 round trip (/u/login on Auth0, /api/auth/* callbacks on the app)
_APP_URL = re.compile(rf"^{re.escape(config.BASE_URL.rstrip('/'))}/(?!api/auth|u/login)")


class DashboardPage(BasePage):
    LOAD_TIMEOUT_MS = 30_000

    def __init__(self, page: Page):
        super().__init__(page)

    @allure.step("Expect dashboard to be loaded")
    def expect_loaded(self) -> None:
        # a positive check: not_to_have_url("**/u/login**") treated the glob as an exact URL and always passed
        expect(self.page).to_have_url(_APP_URL, timeout=self.LOAD_TIMEOUT_MS)
