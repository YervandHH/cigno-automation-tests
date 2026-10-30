import allure
import pytest

from pages.chat_page import ChatPage
from tests.ui.chat.cases.chat_leak_signatures import (
    CONTEXT_LOSS_PHRASES,
    INTERNAL_COMPONENT_NAMES,
    contains_any,
    looks_like_raw_json,
    missing_entities,
)
from tests.ui.chat.cases.multiturn_context_cases import make_random_cases

CASES = make_random_cases(1)


@allure.feature("Chat Assistant")
@allure.story("Multi-turn context retention")
@pytest.mark.regression
@pytest.mark.parametrize("case", CASES, ids=[c["id"] for c in CASES])
class TestFollowUpRetainsContext:
    @allure.severity(allure.severity_level.CRITICAL)
    def test_followup_keeps_context(self, chat_page: ChatPage, case):
        chat_page.ask(case["turn1"])
        response = chat_page.ask(case["turn2"])

        missing = missing_entities(response, case["turn1_entities"])
        context_loss_hits = contains_any(response, CONTEXT_LOSS_PHRASES)
        leaked_names = contains_any(response, INTERNAL_COMPONENT_NAMES)

        with allure.step("Assert no context-loss / leak signatures"):
            allure.attach(response, name="assistant-response", attachment_type=allure.attachment_type.TEXT)
            assert not missing, f"Response dropped turn-1 subject(s) {missing}: {response[:500]}"
            assert not context_loss_hits, f"Context-loss phrasing found: {context_loss_hits}"
            assert not leaked_names, f"Internal component name(s) leaked: {leaked_names}"
            assert not looks_like_raw_json(response), "Raw reviewer JSON leaked into chat response"
