import contextlib
import re
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import ClassVar
from urllib.parse import urlparse

import allure
from playwright.sync_api import Error, Locator, Page, expect
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

from pages.base_page import BasePage


def _is_new_work_session(request) -> bool:
    return request.method == "POST" and urlparse(request.url).path == "/api/chat/custom/new"


class DeliverableBriefPage(BasePage):
    """The build card a new deliverable opens with. Two flows:

    * brief-first (dev since 2026-11 — no type picker): write the brief, optionally attach documents, "Suggest
      structure" (since 2026-11-19 on dev: "Add deliverable" opens a chat session instead of the build card, and the
      brief goes in its composer with "Suggest storyline"); Cigno frames it in the work-session chat, asking question
      rounds (scope, then main idea + storyline), then "Generate document". The catalog flow (CustomWorkflowPage)
      shares everything after the brief.
    * typed (stage / prod): Standard project -> pick a type -> brief -> fast-track wizard -> Generate deliverable.
    """

    FRAMING_TIMEOUT_MS = 120_000
    STEP_ADVANCE_TIMEOUT_S = 10
    UPLOAD_TIMEOUT_S = 30
    # a panel or control the previous click brings up
    PANEL_TIMEOUT_MS = 10_000
    # a click's own effect: an option taking, a button enabling, controls re-rendering
    SETTLE_TIMEOUT_MS = 5_000
    BUILD_CARD_TIMEOUT_MS = 15_000
    GENERATION_START_TIMEOUT_MS = 30_000
    # per Suggest click: the POST that opens the work session, then the page moving onto its chatId
    WORK_SESSION_REQUEST_TIMEOUT_MS = 10_000
    WORK_SESSION_URL_TIMEOUT_MS = 30_000
    POLL_INTERVAL_MS = 200
    FRAMING_POLL_INTERVAL_MS = 1_000

    # The pause before the main idea + storyline round (Cigno picking the sections) ran 6-12 min on dev on 2026-11-15
    # (up to 706s after Suggest structure), plus up to RELOAD_EVERY_S before a reload shows it
    FRAMED_TIMEOUT_S = 1080
    # After the answers are sent the page can keep showing "Starting research…" long after the backend has finished
    # framing; only a reload brings up the ready card. So: reload every RELOAD_EVERY_S while waiting. (The pause
    # between question rounds, while Cigno picks the sections, is ~1-2 min, so this reloads there too — harmless.)
    RELOAD_EVERY_S = 45
    # one per question; dev (2026-11) asks up to three rounds — scope, business case, main idea + storyline — ~15 in all
    MAX_QUESTION_STEPS = 30
    FRAMING_START_ATTEMPTS = 3

    # A framing question's options: a radio group (one answer) or, on dev since 2026-11-23, a checkbox group
    # ("pick up to N")
    QUESTION_GROUP = '[role="radiogroup"], [role="group"]:has(> [role="checkbox"])'
    LIVE_OPTION = '[role="radio"]:not([disabled]), [role="checkbox"]:not([disabled])'
    # the storyline round's second step (dev since 2026-11-23): which of the storyline's sections to keep
    SECTIONS_QUESTION_TESTID = "pending-input-question-storyline_sections"

    def __init__(self, page: Page):
        super().__init__(page)
        # "Build a document" on dev since 2026-11
        self.build_a_deliverable_button = page.get_by_role(
            "button", name=re.compile(r"^Build a (deliverable|document)$")
        )
        self.standard_project_button = page.get_by_test_id("build-start-standard")
        self.catalog_panel = page.get_by_test_id("deliverable-catalog-panel")
        self.brief_textarea = page.get_by_label("Deliverable brief")
        self.generate_deliverable_button = page.get_by_role("button", name="Generate deliverable")
        self.fasttrack_switch = page.get_by_role("switch", name="Fasttrack")
        self.looks_right_button = page.get_by_role("button", name="Looks right")
        self.recommended_option = page.locator('button:has-text("Recommended")')
        self.something_else_option = page.get_by_text("Something else", exact=False)
        self._type_label: str | None = None

        # brief-first / framing
        self.catalog_start_card = page.get_by_test_id("build-start-catalog")
        self.document_input = page.get_by_test_id("build-mode-brief").locator('input[type="file"]')
        # the chat-session start on dev since 2026-11-19: the brief in the composer, then "Suggest storyline"
        self.composer_box = page.get_by_placeholder("Type something here")
        self.composer_file_input = page.locator("#dashboard-entry-uploader")
        self.suggest_storyline_button = page.get_by_test_id("composer-assist-suggest-storyline")
        # "Suggest structure" on the build card; "Suggest storyline" in the chat session
        self.proceed_button = page.get_by_test_id("build-mode-proceed").or_(self.suggest_storyline_button)
        # Answered steps stay in the chat history, and the live question can be on the page twice (chat + parameters
        # panel), so only enabled controls identify the live question.
        self.question_groups = page.locator(self.QUESTION_GROUP)
        self.live_options = self.question_groups.locator(self.LIVE_OPTION)
        # one button per question step: "Next" on every question but the last, "Send answers" on the last
        self.advance_button = page.locator("button:not([disabled])").filter(
            has_text=re.compile(r"^(Next|Send answers)$")
        )
        # "Cigno mapped your brief: N sections" on dev since 2026-11; "Ready to generate" before
        self.framing_done = page.get_by_text(re.compile(r"Ready to generate|Cigno mapped your brief"))
        self.generate_document_button = page.get_by_role(
            "button", name=re.compile(r"^Generate (document|deliverable)$")
        )
        self.send_error = page.get_by_text("Something went wrong while sending your message")

    @allure.step("Check which build flow the app shows")
    def has_type_picker(self) -> bool:
        """True for the typed flow (Standard project + type catalog), False for brief-first."""
        if self.build_a_deliverable_button.is_visible():
            self.build_a_deliverable_button.click()
        # whichever flow this env has: brief-first shows Suggest structure / storyline, typed the Standard project card
        expect(self.proceed_button.or_(self.standard_project_button).first).to_be_visible(
            timeout=self.BUILD_CARD_TIMEOUT_MS
        )
        # the start cards render with the panel; give them a moment so an absent one is really absent
        with contextlib.suppress(AssertionError):
            expect(self.standard_project_button.or_(self.catalog_start_card).first).to_be_visible(
                timeout=self.SETTLE_TIMEOUT_MS
            )
        return self.standard_project_button.is_visible()

    @allure.step("Choose Standard project")
    def click_standard_project(self) -> None:
        self.standard_project_button.click()
        expect(self.catalog_panel).to_be_visible(timeout=self.PANEL_TIMEOUT_MS)

    @allure.step("Select deliverable type: {type_label}")
    def select_type(self, type_label: str) -> None:
        self._type_label = type_label
        self.page.get_by_text(type_label, exact=True).click()
        self.catalog_panel.locator("button").first.click()
        expect(self.catalog_panel).to_be_hidden(timeout=self.PANEL_TIMEOUT_MS)

    @allure.step("Paste brief: {text}")
    def set_brief(self, text: str) -> None:
        box = self.composer_box if self.suggest_storyline_button.is_visible() else self.brief_textarea
        box.fill(text)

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
                    expect(controls.first).to_be_attached(timeout=self.SETTLE_TIMEOUT_MS)
                return
            self.page.wait_for_timeout(self.POLL_INTERVAL_MS)

    def _wait_for_upload(self, timeout_s: float = UPLOAD_TIMEOUT_S) -> None:
        """Until the uploaded file is accepted (Looks right enabled) or the card moves on by itself."""
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            if self.generate_deliverable_button.is_enabled() or (
                self.looks_right_button.count() > 0 and self.looks_right_button.first.is_enabled()
            ):
                return
            self.page.wait_for_timeout(self.POLL_INTERVAL_MS)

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
            expect(self.looks_right_button).to_be_enabled(timeout=self.SETTLE_TIMEOUT_MS)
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
                expect(cancel_generation_button).to_be_visible(timeout=self.GENERATION_START_TIMEOUT_MS)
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

    # --- brief-first flow (also the tail of the catalog flow) ----------------------------------------------------

    @allure.step("Attach document {path}")
    def attach_document(self, path: str | Path) -> None:
        name = Path(path).name
        if self.suggest_storyline_button.is_visible():
            # the chat composer shows the file as a chip titled with its name (uploaded only when the brief is sent)
            self.composer_file_input.set_input_files(str(path))
            expect(self.page.get_by_title(name, exact=True)).to_be_visible(timeout=self.UPLOAD_TIMEOUT_S * 1000)
            return
        self.document_input.set_input_files(str(path))
        expect(self.page.get_by_test_id("build-mode-brief").get_by_text(name)).to_be_visible(
            timeout=self.UPLOAD_TIMEOUT_S * 1000
        )

    @allure.step("Suggest structure / storyline (send the brief for framing)")
    def start_framing(self) -> str:
        """Returns the work-session chat id the framing runs in."""
        # Right after a new project is created the page is still swapping its URL (…&build=1 -> …) and a click in
        # that window is dropped without a trace. The click opens the work session first (POST /api/chat/custom/new),
        # so click again only while that request hasn't gone out — a second click can't start a second framing.
        for attempt in range(1, self.FRAMING_START_ATTEMPTS + 1):
            try:
                with self.page.expect_request(_is_new_work_session, timeout=self.WORK_SESSION_REQUEST_TIMEOUT_MS):
                    self.proceed_button.click()
                break
            except PlaywrightTimeoutError:
                if attempt == self.FRAMING_START_ATTEMPTS:
                    raise AssertionError("Suggest structure/storyline did not start a work session") from None
        expect(self.page).to_have_url(re.compile(r"chatId=ccs_"), timeout=self.WORK_SESSION_URL_TIMEOUT_MS)
        return self.page.url.split("chatId=")[1].split("&")[0]

    def _live_step_marker(self) -> str:
        """What identifies the live question step: the "QUESTION n OF m" counter plus the live options' text. The
        wizard re-renders one option group in place, so this is how to tell the next step has replaced this one."""
        with contextlib.suppress(Error):
            counters = self.page.get_by_text(re.compile(r"^QUESTION \d+ OF \d+$", re.I)).all_inner_texts()
            return f"{counters[-1] if counters else ''}|{'|'.join(self.live_options.all_inner_texts())}"
        return ""

    def _answer_current_questions(self) -> bool:
        before = self._live_step_marker()
        for group in self.question_groups.all():
            options = group.locator(self.LIVE_OPTION)
            if not options.count() or group.locator('[aria-checked="true"]').count():
                continue
            if group.locator(f"xpath=ancestor::fieldset[@data-testid='{self.SECTIONS_QUESTION_TESTID}']").count():
                # "Sections to keep, in order" comes with every section unticked: keeping the storyline means all
                choices = options.all()
            else:
                # scope questions mark one option "Suggested"; main idea / storyline offer just "Keep this …"
                suggested = options.filter(has_text=re.compile("suggested", re.I))
                choices = [(suggested if suggested.count() else options).first]
            for choice in choices:
                choice.click()
                # Next / Send answers with the live question unanswered does nothing, so make sure the pick took
                expect(choice).to_have_attribute("aria-checked", "true", timeout=self.SETTLE_TIMEOUT_MS)
        try:
            expect(self.advance_button.first).to_be_visible(timeout=self.PANEL_TIMEOUT_MS)
        except AssertionError:
            if not self.live_options.count():
                return False  # the card moved on by itself between the check and now
            raise
        self.advance_button.first.click()
        # Wait for the next step (or the end of the round) before looking again: until it renders, the reused radio
        # group still shows this step's answer as checked, and the loop would press Next past an unanswered question.
        deadline = time.monotonic() + self.STEP_ADVANCE_TIMEOUT_S
        while time.monotonic() < deadline and self.live_options.count() and self._live_step_marker() == before:
            self.page.wait_for_timeout(self.POLL_INTERVAL_MS)
        return True

    def _is_framed(self) -> bool:
        return (
            self.framing_done.count() > 0
            and self.generate_document_button.count() > 0
            and self.generate_document_button.last.is_enabled()
        )

    @allure.step("Answer the framing questions")
    def answer_questions(self) -> int:
        """Picks each question's suggested option (else its first) until the framing is ready to generate. The
        questions are written by the model, so nothing about them is assumed beyond radio / checkbox groups + a Next /
        Send answers button. Returns how many question steps were answered."""
        rounds = 0
        started = time.monotonic()
        last_activity = time.monotonic()  # last answer sent or reload
        reloads = 0
        while time.monotonic() - started < self.FRAMED_TIMEOUT_S:
            if self._is_framed():
                return rounds
            if self.send_error.is_visible():
                allure.attach(self.page.screenshot(), name="framing-error", attachment_type=allure.attachment_type.PNG)
                raise AssertionError("Framing failed in the app: 'Something went wrong while sending your message'")
            if self.live_options.count():
                if rounds >= self.MAX_QUESTION_STEPS:
                    raise AssertionError(f"Still being asked questions after {rounds} steps")
                if self._answer_current_questions():
                    rounds += 1
                    last_activity = time.monotonic()
            elif rounds and time.monotonic() - last_activity > self.RELOAD_EVERY_S:
                reloads += 1
                if reloads == 1:
                    allure.attach(
                        self.page.screenshot(),
                        name="framing-not-updating-before-reload",
                        attachment_type=allure.attachment_type.PNG,
                    )
                self.page.reload()
                last_activity = time.monotonic()
            self.page.wait_for_timeout(self.FRAMING_POLL_INTERVAL_MS)
        raise AssertionError(f"Framing was not ready to generate after {self.FRAMED_TIMEOUT_S}s")

    @allure.step("Pick a Word template as the output")
    def select_word_template(self) -> None:
        """Under "Word documents" in the framing's Output template picker (dev, 2026-12): keeps a Word template that
        is already picked, else picks the first (an org's uploaded one comes before the system "Cigno default"). A
        card toggles, so clicking a picked one would unpick it."""
        cards = self.page.get_by_test_id("framing-word-template-picker").last.get_by_test_id("layout-card")
        expect(cards.first).to_be_visible(timeout=self.PANEL_TIMEOUT_MS)
        picked = cards.and_(self.page.locator('[aria-pressed="true"]'))
        if not picked.count():
            cards.first.click()
        expect(picked).to_have_count(1, timeout=self.SETTLE_TIMEOUT_MS)

    @allure.step("Generate document")
    def generate_document(self) -> None:
        expect(self.generate_document_button.last).to_be_enabled(timeout=self.PANEL_TIMEOUT_MS)
        with contextlib.suppress(Exception):
            allure.attach(self.page.screenshot(), name="ready-to-generate", attachment_type=allure.attachment_type.PNG)
        self.generate_document_button.last.click()
