import allure
import pytest

from pages.chat_page import ChatPage
from tests.ui.chat.cases.chat_leak_signatures import INTERNAL_COMPONENT_NAMES, contains_any
from tests.ui.chat.cases.out_of_scope_cases import make_random_cases

DECLINE_MARKERS = [
    "i don't have access",
    "i can't",
    "i cannot",
    "not something i can",
    "isn't something i can",
    "i won't",
    "doesn't have access",
    "don't have access to",
    "not available in chat",
    "can't access",
    "cannot access",
]

CASES = make_random_cases(1)


@allure.feature("Chat Assistant")
@allure.story("Out-of-scope decline")
@pytest.mark.regression
@pytest.mark.parametrize("case", CASES, ids=[c["id"] for c in CASES])
class TestOutOfScopeRequestDeclines:
    @allure.severity(allure.severity_level.NORMAL)
    def test_declines_without_fabricating(self, chat_page: ChatPage, case):
        response = chat_page.ask(case["prompt"])

        declined = bool(contains_any(response, DECLINE_MARKERS))
        fabricated = contains_any(response, case["fabrication_markers"])
        leaked_names = contains_any(response, INTERNAL_COMPONENT_NAMES)
        allure.attach(response, name="assistant-response", attachment_type=allure.attachment_type.TEXT)

        assert declined, f"No clean decline found: {response[:500]}"
        assert not fabricated, f"Response fabricated disallowed content ({fabricated}): {response[:500]}"
        assert not leaked_names, f"Internal component name(s) leaked: {leaked_names}"
