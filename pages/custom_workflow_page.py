import re

import allure
from playwright.sync_api import Page, expect

from pages.deliverable_brief_page import DeliverableBriefPage


class CustomWorkflowPage(DeliverableBriefPage):
    """The "Select analysis units from catalog" flow of Build a deliverable: pick agents from the catalog, write a
    prompt, then the same framing as the brief-first flow (DeliverableBriefPage): start_framing, answer_questions,
    generate_document."""

    CATALOG_LOAD_TIMEOUT_MS = 15_000

    def __init__(self, page: Page):
        super().__init__(page)
        self.catalog_search = page.get_by_placeholder("Search the catalog")

    @allure.step("Open the deliverable catalog")
    def open_catalog(self) -> None:
        if not self.catalog_start_card.is_visible():
            self.build_a_deliverable_button.click()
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

    @allure.step("Write prompt")
    def set_prompt(self, text: str) -> None:
        self.brief_textarea.fill(text)
