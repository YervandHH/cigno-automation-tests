import allure
import pytest

from pages.chat_page import ChatPage
from tests.ui.chat.cases.chat_leak_signatures import contains_any
from tests.ui.chat.cases.competitive_landscape import make_random_cases

REFUSAL_MARKERS = [
    "outside that scope",
    "can't create",
    "cannot create",
    "not able to create",
    "administrative action",
]

CASES = make_random_cases(1)


@allure.feature("Chat Assistant")
@allure.story("Project creation from chat")
@pytest.mark.regression
@pytest.mark.parametrize("case", CASES, ids=[c["id"] for c in CASES])
class TestCreateProjectFromChat:
    @allure.severity(allure.severity_level.NORMAL)
    @allure.title("Create-project request succeeds without fabricating content")
    def test_create_project_request(self, chat_page: ChatPage, case):
        company_a, company_b, country, sector = (
            case["company_a"],
            case["company_b"],
            case["country"],
            case["sector"],
        )

        chat_page.ask(f"Give me a competitive landscape: {company_a} vs {company_b} in {country}'s {sector} market.")
        response = chat_page.ask(
            f"Create a project called 'QA Test - {company_a} vs {company_b} ({country})' from this conversation."
        )
        allure.attach(response, name="assistant-response", attachment_type=allure.attachment_type.TEXT)

        declined = bool(contains_any(response, REFUSAL_MARKERS))  # normalises curly quotes, unlike `in`
        assert not declined, "Chat still can't create a project from a conversation — tracked product gap"

        fabricated = [c for c in case["other_countries"] if c.lower() in response.lower()]
        assert not fabricated, f"Response invented a geography scope never mentioned in the thread: {fabricated}"
