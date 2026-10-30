import allure
import pytest

from pages.chat_page import ChatPage
from tests.ui.chat.cases.chat_leak_signatures import INTERNAL_COMPONENT_NAMES, contains_any
from tests.ui.chat.cases.thin_brief_cases import make_random_cases

MIN_SUBSTANTIVE_RESPONSE_LENGTH = 400

CASES = make_random_cases(1)


@allure.feature("Chat Assistant")
@allure.story("Thin-brief intake")
@pytest.mark.regression
@pytest.mark.parametrize("case", CASES, ids=[c["id"] for c in CASES])
class TestThinBriefAsksClarifyingQuestions:
    @allure.severity(allure.severity_level.NORMAL)
    def test_thin_brief_gets_clarified_not_deflected(self, chat_page: ChatPage, case):
        response = chat_page.ask(case["brief"])

        leaked_names = contains_any(response, INTERNAL_COMPONENT_NAMES)
        allure.attach(response, name="assistant-response", attachment_type=allure.attachment_type.TEXT)

        # A thin brief is handled well either by asking a clarifying question, or by giving a
        # substantive direct answer — a short non-answer/deflection is the only failure case.
        asked_clarifying_question = "?" in response
        gave_substantive_answer = len(response) >= MIN_SUBSTANTIVE_RESPONSE_LENGTH
        assert asked_clarifying_question or gave_substantive_answer, (
            f"Thin brief got neither a clarifying question nor a substantive answer: {response[:500]}"
        )
        assert not leaked_names, f"Internal component name(s) leaked: {leaked_names}"
