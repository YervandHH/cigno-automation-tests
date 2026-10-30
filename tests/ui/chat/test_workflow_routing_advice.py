import allure
import pytest

from pages.chat_page import ChatPage
from tests.ui.chat.cases.chat_leak_signatures import INTERNAL_COMPONENT_NAMES, contains_any
from tests.ui.chat.cases.workflow_routing_cases import make_random_cases

CASES = make_random_cases(1)


@allure.feature("Chat Assistant")
@allure.story("Workflow routing advice")
@pytest.mark.regression
@pytest.mark.parametrize("case", CASES, ids=[c["id"] for c in CASES])
class TestWorkflowRoutingAdvice:
    @allure.severity(allure.severity_level.NORMAL)
    def test_names_expected_workflow(self, chat_page: ChatPage, case):
        response = chat_page.ask(case["prompt"])

        leaked_names = contains_any(response, INTERNAL_COMPONENT_NAMES)
        allure.attach(response, name="assistant-response", attachment_type=allure.attachment_type.TEXT)

        assert case["expected_workflow"].lower() in response.lower(), (
            f"Expected workflow '{case['expected_workflow']}' not named: {response[:500]}"
        )
        assert not leaked_names, f"Internal component name(s) leaked: {leaked_names}"
