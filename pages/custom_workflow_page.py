import contextlib
import re
import time
from urllib.parse import urlparse

import allure
from playwright.sync_api import Page, expect

from pages.base_page import BasePage


def _is_saved_structures_list(response) -> bool:
    return response.request.method == "GET" and urlparse(response.url).path == "/api/custom-projects"


def _is_saved_structure_create(response) -> bool:
    return response.request.method == "POST" and urlparse(response.url).path == "/api/custom-projects"


class CustomWorkflowPage(BasePage):
    """The "Select analysis units from catalog" flow of Build a deliverable: pick agents from the catalog, write a
    prompt, let Cigno frame the brief, answer its questions, then generate."""

    FRAMING_TIMEOUT_S = 420
    # After the answers are sent the page can keep showing "Starting research…" long after the backend has finished
    # framing; only a reload brings up the "Ready to generate" card. So: reload every RELOAD_EVERY_S while waiting.
    RELOAD_EVERY_S = 45
    MAX_QUESTION_STEPS = 12

    def __init__(self, page: Page):
        super().__init__(page)
        self.build_a_deliverable_button = page.get_by_role("button", name="Build a deliverable")
        self.catalog_start_card = page.get_by_test_id("build-start-catalog")
        self.catalog_panel = page.get_by_test_id("deliverable-catalog-panel")
        self.brief_textarea = page.get_by_label("Deliverable brief")
        self.proceed_button = page.get_by_test_id("build-mode-proceed")
        # one button per question step: "Next" on every question but the last, "Send answers" on the last
        # Answered steps stay in the chat history, and the live question can be on the page twice (chat + parameters
        # panel), so only enabled controls identify the live question.
        self.live_options = page.locator('[role="radiogroup"] [role="radio"]:not([disabled])')
        self.advance_button = page.locator("button:not([disabled])").filter(
            has_text=re.compile(r"^(Next|Send answers)$")
        )
        self.ready_to_generate = page.get_by_text("Ready to generate")
        self.generate_button = page.get_by_role("button", name="Generate deliverable")
        self.send_error = page.get_by_text("Something went wrong while sending your message")
        self.catalog_search = page.get_by_placeholder("Search the catalog")
        self.save_as_template_button = page.get_by_role("button", name="Save as a deliverable template")
        self.structure_name_input = page.get_by_placeholder("e.g. ESG Due Diligence")
        self.structure_brief_input = page.get_by_placeholder("Describe what this structure should produce.")
        self.dialog_continue_button = page.get_by_role("button", name="Continue", exact=True)
        self.create_structure_button = page.get_by_role("button", name=re.compile(r"^Create structure"))

    @allure.step("Open the deliverable catalog")
    def open_catalog(self) -> None:
        if not self.catalog_start_card.is_visible():
            self.build_a_deliverable_button.click()
        # the saved structures come from their own request; deciding "not saved yet" before it lands would
        # make the caller create a duplicate
        with self.page.expect_response(_is_saved_structures_list, timeout=30_000):
            self.catalog_start_card.click()
        expect(self.catalog_panel).to_be_visible(timeout=10_000)
        expect(self.catalog_panel.get_by_test_id("catalog-row").first).to_be_visible(timeout=15_000)

    def _search(self, text: str) -> None:
        self.catalog_search.fill(text)

    def _catalog_row(self, name: str):
        # the name sits in a truncated span; the description under it can repeat another row's name verbatim
        title = self.page.locator("span.truncate").filter(has_text=re.compile(rf"^{re.escape(name)}$", re.I))
        return self.catalog_panel.get_by_test_id("catalog-row").filter(has=title).first

    @allure.step("Select agents: {names}")
    def select_agents(self, names: list[str]) -> None:
        """Picks the agents one by one, in the order given, through the catalog search (the list loads lazily, so
        most of the 200+ agents aren't on the page until searched for)."""
        for name in names:
            self._search(name)
            row = self._catalog_row(name)
            expect(row).to_be_visible(timeout=10_000)
            row.click()
            expect(self.page.get_by_role("button", name=f"Reorder {name}")).to_be_visible(timeout=10_000)
        self._search("")

    def has_saved_structure(self, name: str) -> bool:
        """Whether the account already has a saved custom structure with this name (its row has Edit / Delete)."""
        self._search(name)
        try:
            expect(self.page.get_by_role("button", name=f"Edit {name}", exact=True)).to_be_visible(timeout=3_000)
            return True
        except AssertionError:
            return False
        finally:
            self._search("")

    @allure.step("Save the selected agents as a deliverable template: {name}")
    def save_selection_as_structure(self, name: str, brief: str) -> None:
        """Needs agents selected (select_agents). Afterwards the new structure is selected, with its brief filled in."""
        self.save_as_template_button.click()
        self.structure_name_input.fill(name)
        self.structure_brief_input.fill(brief)
        self.dialog_continue_button.click()
        with self.page.expect_response(_is_saved_structure_create, timeout=30_000) as created:
            self.create_structure_button.click()
        assert created.value.ok, f"Saving the structure failed: POST /api/custom-projects → {created.value.status}"
        self._expect_structure_selected()

    @allure.step("Use saved structure: {name}")
    def use_saved_structure(self, name: str) -> None:
        self._search(name)
        row = self._catalog_row(name)
        expect(row).to_be_visible(timeout=10_000)
        row.click()
        self._search("")
        self._expect_structure_selected()

    def _expect_structure_selected(self) -> None:
        """A selected saved structure shows in the "Structure your deliverable" panel as one "Full structure" block,
        and its saved brief is put in the brief box."""
        expect(self.page.get_by_text("Full structure")).to_be_visible(timeout=15_000)
        expect(self.brief_textarea).not_to_have_value("", timeout=5_000)

    @allure.step("Make sure the saved structure exists: {name}")
    def ensure_saved_structure(self, name: str, brief: str, agents: list[str]) -> bool:
        """Selects the account's saved structure called `name`, creating it first (from `agents` + `brief`) if it
        isn't there. Returns True when it had to be created."""
        if self.has_saved_structure(name):
            self.use_saved_structure(name)
            return False
        self.select_agents(agents)
        self.save_selection_as_structure(name, brief)
        return True

    @allure.step("Write prompt")
    def set_prompt(self, text: str) -> None:
        self.brief_textarea.fill(text)

    @allure.step("Send prompt for framing")
    def start_framing(self) -> str:
        """Returns the work-session chat id the framing runs in."""
        self.proceed_button.click()
        expect(self.page).to_have_url(re.compile(r"chatId=ccs_"), timeout=30_000)
        return self.page.url.split("chatId=")[1].split("&")[0]

    def _answer_current_questions(self) -> bool:
        for group in self.page.get_by_role("radiogroup").all():
            radios = group.locator('[role="radio"]:not([disabled])')
            if not radios.count() or group.get_by_role("radio", checked=True).count():
                continue
            suggested = radios.filter(has_text="Suggested")
            (suggested if suggested.count() else radios).first.click()
        try:
            expect(self.advance_button.first).to_be_visible(timeout=10_000)
        except AssertionError:
            if not self.live_options.count():
                return False  # the card moved on by itself between the check and now
            raise
        self.advance_button.first.click()
        return True

    @allure.step("Answer the framing questions")
    def answer_questions(self) -> int:
        """Picks each question's suggested option until the framing is ready to generate. The questions are
        written by the model, so nothing about them is assumed beyond radio groups + a Next / Send answers
        button. Returns how many question steps were answered."""
        rounds = 0
        started = time.monotonic()
        last_activity = time.monotonic()  # last answer sent or reload
        reloads = 0
        while time.monotonic() - started < self.FRAMING_TIMEOUT_S:
            if self.ready_to_generate.is_visible():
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
            self.page.wait_for_timeout(1_000)
        raise AssertionError(f"Framing was not ready to generate after {self.FRAMING_TIMEOUT_S}s")

    @allure.step("Generate deliverable")
    def generate(self) -> None:
        expect(self.generate_button.last).to_be_enabled(timeout=10_000)
        with contextlib.suppress(Exception):
            allure.attach(self.page.screenshot(), name="ready-to-generate", attachment_type=allure.attachment_type.PNG)
        self.generate_button.last.click()
