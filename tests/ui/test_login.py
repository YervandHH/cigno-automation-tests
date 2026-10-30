import allure
import pytest

from pages.dashboard_page import DashboardPage
from pages.login_page import LoginPage


@allure.feature("Authentication")
@allure.story("Login")
class TestLogin:
    @pytest.mark.smoke
    @allure.severity(allure.severity_level.CRITICAL)
    @allure.title("Login page renders email and password fields")
    def test_login_page_loads(self, login_page: LoginPage):
        assert login_page.email_input.is_visible()
        assert login_page.password_input.is_visible()

    @pytest.mark.smoke
    @allure.severity(allure.severity_level.NORMAL)
    @allure.title("Invalid credentials show an error banner")
    def test_login_with_invalid_credentials_shows_error(self, login_page: LoginPage):
        login_page.login("not-a-real-user@example.com", "wrong-password")
        login_page.expect_error()

    @pytest.mark.smoke
    @allure.severity(allure.severity_level.BLOCKER)
    @allure.title("Valid credentials reach the app dashboard")
    def test_login_with_valid_credentials_reaches_app(self, logged_in_page):
        DashboardPage(logged_in_page).expect_loaded()
