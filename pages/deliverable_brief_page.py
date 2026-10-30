import contextlib
import time
from datetime import UTC, datetime
from typing import ClassVar

import allure
from playwright.sync_api import Error, Locator, Page, expect

from pages.base_page import BasePage


class DeliverableBriefPage(BasePage):
    FRAMING_TIMEOUT_MS = 120_000
    STEP_ADVANCE_TIMEOUT_S = 10
    UPLOAD_TIMEOUT_S = 30

    def __init__(self, page: Page):
        super().__init__(page)
        self.build_a_deliverable_button = page.get_by_role("button", name="Build a deliverable")
        self.standard_project_button = page.get_by_test_id("build-start-standard")
        self.catalog_panel = page.get_by_test_id("deliverable-catalog-panel")
        self.brief_textarea = page.get_by_label("Deliverable brief")
        self.generate_deliverable_button = page.get_by_role("button", name="Generate deliverable")
        self.fasttrack_switch = page.get_by_role("switch", name="Fasttrack")
        self.looks_right_button = page.get_by_role("button", name="Looks right")
        self.recommended_option = page.locator('button:has-text("Recommended")')
        self.something_else_option = page.get_by_text("Something else", exact=False)
        self._type_label: str | None = None

    @allure.step("Open Build a deliverable")
    def click_build_a_deliverable(self) -> None:
        if self.standard_project_button.is_visible():
            return  # already in build mode — no "Build a deliverable" step on this env
        self.build_a_deliverable_button.click()

    @allure.step("Choose Standard project")
    def click_standard_project(self) -> None:
        self.standard_project_button.click()
        expect(self.catalog_panel).to_be_visible(timeout=10_000)

    @allure.step("Select deliverable type: {type_label}")
    def select_type(self, type_label: str) -> None:
        self._type_label = type_label
        self.page.get_by_text(type_label, exact=True).click()
        self.catalog_panel.locator("button").first.click()
        expect(self.catalog_panel).to_be_hidden(timeout=10_000)

    @allure.step("Paste brief: {text}")
    def set_brief(self, text: str) -> None:
        self.brief_textarea.fill(text)

    @allure.step("Send brief")
    def send_brief(self) -> None:
        self.generate_deliverable_button.click()
        expect(self.fasttrack_switch).to_be_visible(timeout=self.FRAMING_TIMEOUT_MS)

    @allure.step("Enable Fasttrack")
    def enable_fasttrack(self) -> None:
        self.fasttrack_switch.click()

    AMBITION_FIELD_TITLES: ClassVar[set[str]] = {"project objectives and context", "goals & context", "goals"}

    def _current_textarea(self) -> Locator:
        return self._card().locator("textarea:visible").last

    def _card(self) -> Locator:
        return self.generate_deliverable_button.locator("xpath=ancestor::div[4]")

    def _current_field_title(self, timeout_ms: float | None = None) -> str:
        title = self._card().locator("p").last.inner_text(timeout=timeout_ms)
        return title.rstrip("*").strip()

    def _step_title_or_none(self) -> str | None:
        with contextlib.suppress(Error):
            return self._current_field_title(timeout_ms=1_000)
        return None  # the card is re-rendering

    def _wait_for_next_step(self, previous_title: str, timeout_s: float = STEP_ADVANCE_TIMEOUT_S) -> None:
        """After answering a fast-track step: wait until the card shows a different field with its controls
        rendered, or Generate unlocks. Falls through on timeout — the caller's loop re-reads the card either way
        (and a field repeating the previous title just costs the timeout)."""
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            if self.generate_deliverable_button.is_enabled():
                return
            title = self._step_title_or_none()
            if title is not None and title != previous_title:
                controls = self.recommended_option.or_(self._card().locator("textarea:visible")).or_(
                    self._card().locator('input[type="file"]')
                )
                with contextlib.suppress(AssertionError):
                    expect(controls.first).to_be_attached(timeout=5_000)
                return
            self.page.wait_for_timeout(200)

    def _wait_for_upload(self, timeout_s: float = UPLOAD_TIMEOUT_S) -> None:
        """Until the uploaded file is accepted (Looks right enabled) or the card moves on by itself."""
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            if self.generate_deliverable_button.is_enabled() or (
                self.looks_right_button.count() > 0 and self.looks_right_button.first.is_enabled()
            ):
                return
            self.page.wait_for_timeout(250)

    def _value_for_field(self, title: str, field_values: dict[str, str]) -> str:
        if title.lower() == "deliverable name":
            type_label = self._type_label or "Deliverable"
            return f"{type_label} {datetime.now(UTC):%Y-%m-%d}"
        for label, value in field_values.items():
            if label.lower() == title.lower():
                return value
        return title

    @allure.step("Confirm fast-track steps")
    def confirm_fasttrack_steps(
        self,
        field_values: dict[str, str] | None = None,
        prompt_override: str | None = None,
        document_path: str | None = None,
        max_steps: int = 20,
    ) -> None:
        field_values = field_values or {}
        for _ in range(max_steps):
            if self.generate_deliverable_button.is_enabled():
                return

            title = self._current_field_title()

            if prompt_override and title.lower() in self.AMBITION_FIELD_TITLES:
                self.something_else_option.first.click()
                self._current_textarea().fill(prompt_override)
                self.looks_right_button.click()
                self._wait_for_next_step(title)
                continue

            if self.recommended_option.count() > 0:
                self.recommended_option.first.click()
                self._wait_for_next_step(title)
                continue

            file_input = self._card().locator('input[type="file"]')
            if document_path and file_input.count() > 0:
                file_input.first.set_input_files(document_path)
                self._wait_for_upload()
                if self.looks_right_button.count() > 0 and self.looks_right_button.first.is_enabled():
                    self.looks_right_button.first.click()
                self._wait_for_next_step(title)
                continue

            value = self._value_for_field(title, field_values)
            self._current_textarea().fill(value)
            expect(self.looks_right_button).to_be_enabled(timeout=5_000)
            self.looks_right_button.click()
            self._wait_for_next_step(title)

        raise AssertionError(f"Generate deliverable still disabled after {max_steps} fast-track steps")

    GENERATE_START_MAX_ATTEMPTS = 3

    @allure.step("Generate deliverable")
    def generate(self) -> None:
        cancel_generation_button = self.page.get_by_role("button", name="Cancel generation")
        for attempt in range(1, self.GENERATE_START_MAX_ATTEMPTS + 1):
            # only click if the button is still there — once the UI moves past this step
            # (even without "Cancel generation" ever showing), the button disappears and
            # clicking a vanished element raises instead of retrying
            if self.generate_deliverable_button.is_visible():
                self.generate_deliverable_button.click()
            try:
                expect(cancel_generation_button).to_be_visible(timeout=30_000)
                return
            except AssertionError:
                if attempt == self.GENERATE_START_MAX_ATTEMPTS:
                    raise
                with contextlib.suppress(Exception):
                    allure.attach(
                        self.page.screenshot(),
                        name=f"generation-didnt-start-attempt-{attempt}",
                        attachment_type=allure.attachment_type.PNG,
                    )
