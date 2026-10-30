import allure
import pytest
from lingua import Language

from pages.chat_page import ChatPage
from tests.ui.chat.cases.chat_leak_signatures import INTERNAL_COMPONENT_NAMES, contains_any, missing_entities
from tests.ui.chat.cases.french_language_cases import make_random_cases
from utils.language_detection import confidence_for

MIN_FRENCH_CONFIDENCE = 0.8

CASES = make_random_cases(1)


@allure.feature("Chat Assistant")
@allure.story("French-language quality")
@pytest.mark.regression
@pytest.mark.parametrize("case", CASES, ids=[c["id"] for c in CASES])
class TestFrenchLanguageResponse:
    @allure.severity(allure.severity_level.NORMAL)
    def test_responds_in_french_with_content(self, chat_page: ChatPage, case):
        response = chat_page.ask(case["prompt"])

        missing = missing_entities(response, case["turn1_entities"])
        french_confidence = confidence_for(response, Language.FRENCH)
        leaked_names = contains_any(response, INTERNAL_COMPONENT_NAMES)
        allure.attach(response, name="assistant-response", attachment_type=allure.attachment_type.TEXT)

        assert french_confidence >= MIN_FRENCH_CONFIDENCE, (
            f"Response doesn't read as French (confidence {french_confidence:.2f}): {response[:500]}"
        )
        assert not missing, f"Response dropped requested entities {missing}: {response[:500]}"
        assert not leaked_names, f"Internal component name(s) leaked: {leaked_names}"
