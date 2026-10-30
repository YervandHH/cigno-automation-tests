import allure
import pytest

from utils.api_client import ApiClient


@allure.feature("Platform")
@allure.story("Availability")
class TestHealth:
    @pytest.mark.smoke
    @allure.severity(allure.severity_level.CRITICAL)
    @allure.title("Base URL responds without a server error")
    def test_base_url_is_reachable(self, api_client: ApiClient):
        response = api_client.get("/")
        assert response.status_code < 500
