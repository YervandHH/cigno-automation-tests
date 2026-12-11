import allure
from playwright.sync_api import Page, expect

from pages.base_page import BasePage


class LoginPage(BasePage):
    FILL_ATTEMPTS = 3
    REFILL_PAUSE_MS = 500

    def __init__(self, page: Page):
        super().__init__(page)
        self.auth0_button = page.get_by_role("button", name="Sign In with Auth0")
        self.email_input = page.get_by_role("textbox", name="Email address", exact=True)
        self.password_input = page.get_by_role("textbox", name="Password", exact=True)
        self.continue_button = page.get_by_role("button", name="Continue", exact=True)
        # Auth0 shows a rejected login either as a field error or (wrong credentials, a blocked account) as the
        # #prompt-alert banner above the form — the per-field #error-element-* nodes can be screen-reader-only
        self.error_banner = page.locator("#prompt-alert").or_(page.locator("#error-element-password")).first

    def load(self) -> "LoginPage":
        self.goto("/")
        # some environments (e.g. dev) land on an app-branded pre-auth screen instead of redirecting straight to
        # Auth0's hosted login page — wait for whichever shows, rather than guessing from the URL mid-redirect
        expect(self.auth0_button.or_(self.email_input)).to_be_visible()
        if self.auth0_button.is_visible():
            self.auth0_button.click()
        expect(self.email_input).to_be_visible()
        return self

    def log_in_to_app(self, email: str, password: str) -> None:
        """Open the login form, sign in and wait until the app has loaded — the full browser login."""
        from pages.dashboard_page import DashboardPage

        self.load().login(email, password)
        DashboardPage(self.page).expect_loaded()

    def login(self, email: str, password: str) -> None:
        # not @allure.step: the decorator records every argument as a step parameter, password included
        with allure.step(f"Log in as {email!r}"):
            # Auth0's late autofocus can pull focus back to the email box mid-fill, typing the password onto the
            # email ("…@x.com<password>", password empty) — seen with two browsers logging in at once. Refill until
            # both fields hold what was typed; compared in Python so a failure never prints the password.
            for _ in range(self.FILL_ATTEMPTS):
                self.email_input.fill(email)
                self.password_input.fill(password)
                if self.email_input.input_value() == email and self.password_input.input_value() == password:
                    break
                self.page.wait_for_timeout(self.REFILL_PAUSE_MS)
            else:
                raise AssertionError(
                    f"Auth0 login form did not keep the typed email/password after {self.FILL_ATTEMPTS} attempts"
                )
            self.continue_button.click()

    @allure.step("Expect login error")
    def expect_error(self, text: str | None = None) -> None:
        expect(self.error_banner).to_be_visible()
        if text:
            expect(self.error_banner).to_contain_text(text)
