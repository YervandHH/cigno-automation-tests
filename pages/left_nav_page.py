import allure
from playwright.sync_api import expect

from pages.base_page import BasePage


class LeftNavPage(BasePage):
    CLICK_ATTEMPT_TIMEOUT_MS = 5_000
    SIDEBAR_TREE_TIMEOUT_MS = 10_000
    NEW_CLIENT_FORM_TIMEOUT_MS = 15_000
    # a new client / project appearing in the sidebar once saved
    CREATE_TIMEOUT_MS = 45_000

    def _click_until_visible(
        self, trigger, expected, attempts: int = 3, per_attempt_timeout: int = CLICK_ATTEMPT_TIMEOUT_MS
    ) -> None:
        for attempt in range(attempts):
            trigger.click()
            try:
                expect(expected).to_be_visible(timeout=per_attempt_timeout)
                return
            except AssertionError:
                if attempt == attempts - 1:
                    raise

    def has_client(self, name: str) -> bool:
        add_project_button = self.page.get_by_role("button", name=f"Add project to {name}", exact=True)
        # the sidebar tree renders after the dashboard shell, so give it a moment before deciding it's absent
        try:
            expect(add_project_button.first).to_be_visible(timeout=self.SIDEBAR_TREE_TIMEOUT_MS)
        except AssertionError:
            return False
        return True

    @allure.step("Create client: {name}")
    def add_client(self, name: str, website: str) -> None:
        self.page.get_by_role("button", name="Add item to My organization's resources").click()
        name_box = self.page.get_by_placeholder("Enter client name...")
        # "Add item" creates a "New client" right away; filling before its form loads gets reset
        expect(name_box).to_have_value("New client", timeout=self.NEW_CLIENT_FORM_TIMEOUT_MS)
        self.page.get_by_placeholder("example.com").fill(website)
        name_box.fill(name)
        expect(name_box).to_have_value(name)
        self.page.get_by_role("button", name="Save changes", exact=True).click()
        expect(self.page.get_by_role("button", name=f"Add project to {name}", exact=True)).to_be_visible(
            timeout=self.CREATE_TIMEOUT_MS
        )

    @allure.step("Create project: {project_name} (client: {client_name})")
    def add_project(self, client_name: str, project_name: str) -> None:
        self.page.get_by_role("button", name=f"Add project to {client_name}", exact=True).click()
        self.page.get_by_role("textbox", name="Project name").fill(project_name)
        self.page.get_by_role("button", name="Create project").click()
        expect(self.page.get_by_role("button", name=f"Add deliverable to {project_name}")).to_be_visible(
            timeout=self.CREATE_TIMEOUT_MS
        )

    @allure.step("Start new deliverable under project: {project_name}")
    def start_deliverable(self, project_name: str):
        from pages.deliverable_brief_page import DeliverableBriefPage

        add_button = self.page.get_by_role("button", name=f"Add deliverable to {project_name}")
        brief = DeliverableBriefPage(self.page)
        # prod (2026-10-13) skips the "Build a deliverable" step and opens build mode directly; dev (2026-11) opens
        # straight onto the brief-first card, with no Standard project start, and since 2026-11-19 onto a chat
        # session whose composer has "Suggest storyline" (proceed_button covers both)
        self._click_until_visible(
            add_button,
            brief.build_a_deliverable_button.or_(brief.standard_project_button).or_(brief.proceed_button).first,
        )
        return brief
