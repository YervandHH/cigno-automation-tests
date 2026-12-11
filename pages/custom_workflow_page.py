import re
from urllib.parse import urlparse

import allure
from playwright.sync_api import Page, expect

from pages.deliverable_brief_page import DeliverableBriefPage


def _is_saved_structures_list(response) -> bool:
    return response.request.method == "GET" and urlparse(response.url).path == "/api/custom-projects"


def _is_saved_structure_create(response) -> bool:
    return response.request.method == "POST" and urlparse(response.url).path == "/api/custom-projects"


class CustomWorkflowPage(DeliverableBriefPage):
    """The "Select analysis units from catalog" flow of Build a deliverable: pick agents from the catalog, write a
    prompt, then the same framing as the brief-first flow (DeliverableBriefPage): start_framing, answer_questions,
    generate_document."""

    SAVED_STRUCTURES_TIMEOUT_MS = 30_000
    CATALOG_LOAD_TIMEOUT_MS = 15_000
    STRUCTURE_SELECTED_TIMEOUT_MS = 15_000
    # how long an existing saved structure's row takes to show up in the search results
    SAVED_LOOKUP_TIMEOUT_MS = 3_000

    def __init__(self, page: Page):
        super().__init__(page)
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
        with self.page.expect_response(_is_saved_structures_list, timeout=self.SAVED_STRUCTURES_TIMEOUT_MS):
            self.catalog_start_card.click()
        expect(self.catalog_panel).to_be_visible(timeout=self.PANEL_TIMEOUT_MS)
        expect(self.catalog_panel.get_by_test_id("catalog-row").first).to_be_visible(
            timeout=self.CATALOG_LOAD_TIMEOUT_MS
        )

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
            expect(row).to_be_visible(timeout=self.PANEL_TIMEOUT_MS)
            row.click()
            expect(self.page.get_by_role("button", name=f"Reorder {name}")).to_be_visible(timeout=self.PANEL_TIMEOUT_MS)
        self._search("")

    def has_saved_structure(self, name: str) -> bool:
        """Whether the account already has a saved custom structure with this name (its row has Edit / Delete)."""
        self._search(name)
        try:
            expect(self.page.get_by_role("button", name=f"Edit {name}", exact=True)).to_be_visible(
                timeout=self.SAVED_LOOKUP_TIMEOUT_MS
            )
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
        with self.page.expect_response(_is_saved_structure_create, timeout=self.SAVED_STRUCTURES_TIMEOUT_MS) as created:
            self.create_structure_button.click()
        assert created.value.ok, f"Saving the structure failed: POST /api/custom-projects → {created.value.status}"
        self._expect_structure_selected()

    @allure.step("Use saved structure: {name}")
    def use_saved_structure(self, name: str) -> None:
        self._search(name)
        row = self._catalog_row(name)
        expect(row).to_be_visible(timeout=self.PANEL_TIMEOUT_MS)
        row.click()
        self._search("")
        self._expect_structure_selected()

    def _expect_structure_selected(self) -> None:
        """A selected saved structure shows in the "Structure your deliverable" panel as one "Full structure" block,
        and its saved brief is put in the brief box."""
        expect(self.page.get_by_text("Full structure")).to_be_visible(timeout=self.STRUCTURE_SELECTED_TIMEOUT_MS)
        expect(self.brief_textarea).not_to_have_value("", timeout=self.SETTLE_TIMEOUT_MS)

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
