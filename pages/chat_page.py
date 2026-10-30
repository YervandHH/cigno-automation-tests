import contextlib

import allure
from playwright.sync_api import Page, expect

from pages.base_page import BasePage


class ChatPage(BasePage):
    RESPONSE_TIMEOUT_MS = 240_000
    ANSWER_DONE_TIMEOUT_MS = 30_000

    def __init__(self, page: Page):
        super().__init__(page)
        self.message_input = page.get_by_placeholder("Type something here")
        self.send_button = page.get_by_test_id("testid-dashboard-entry-send")
        self.assistant_answers = page.locator(".prose")
        self.answer_done_markers = page.get_by_role("button", name="Copy response")

    def load(self) -> "ChatPage":
        self.goto("/dashboard")
        expect(self.message_input).to_be_visible()
        return self

    @allure.step("Start a new session")
    def new_session(self) -> "ChatPage":
        self.page.get_by_role("button", name="Launch a new session").click()
        expect(self.message_input).to_be_visible()
        return self

    @allure.step("Send: {text}")
    def send(self, text: str) -> None:
        self.message_input.fill(text)
        self.send_button.click()

    @allure.step("Wait for assistant response")
    def wait_for_response(self, prior_count: int, prior_done: int) -> str:
        """prior_*: counted before sending — counted after, a fast reply could already be included."""
        expect(self.assistant_answers).to_have_count(prior_count + 1, timeout=self.RESPONSE_TIMEOUT_MS)
        # each finished answer gets its Copy response button (live check 2026-10-22: it shows up together with
        # the full text); not every answer kind is known to have one, so its absence isn't a failure
        with contextlib.suppress(AssertionError):
            expect(self.answer_done_markers).to_have_count(prior_done + 1, timeout=self.ANSWER_DONE_TIMEOUT_MS)
        return self.assistant_answers.nth(prior_count).inner_text()

    @allure.step("Ask and wait for reply: {text}")
    def ask(self, text: str) -> str:
        prior_count, prior_done = self.assistant_answers.count(), self.answer_done_markers.count()
        self.send(text)
        return self.wait_for_response(prior_count, prior_done)
