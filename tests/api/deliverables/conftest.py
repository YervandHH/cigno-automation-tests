import time

import allure
import pytest

from utils import config
from utils.api_auth import api_login
from utils.cigno_api import CignoApi
from utils.deliverable_prompts import CLIENT_WEBSITES


@pytest.fixture(scope="session")
def api_session(playwright, base_url: str):
    """Logged in over HTTP (utils/api_auth.py) — no browser anywhere in the API run."""
    if not config.TEST_USER_EMAIL or not config.TEST_USER_PASSWORD:
        pytest.skip(f"TEST_USER_EMAIL / TEST_USER_PASSWORD not set in .env.{config.ENV}")
    context = api_login(playwright, base_url, config.TEST_USER_EMAIL, config.TEST_USER_PASSWORD)
    yield context
    context.dispose()


@pytest.fixture(scope="session")
def cigno_api(api_session) -> CignoApi:
    return CignoApi(api_session)


@pytest.fixture
def api_project(cigno_api: CignoApi):
    def make(client_label: str) -> tuple[str, str, str]:
        """Returns (project_id, project_name, client_id)."""
        suffix = str(int(time.time() * 1000))
        project_name = f"{client_label} QA Automation Project {suffix}"

        with allure.step(f"Set up project for this deliverable case under client {client_label}"):
            client_id = cigno_api.client_id(client_label)
            if client_id is None:
                client_id = cigno_api.create_client(client_label, CLIENT_WEBSITES.get(client_label, ""))
            return cigno_api.create_project(client_id, project_name), project_name, client_id

    return make
