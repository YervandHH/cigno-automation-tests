import allure
import pytest

from pages.chat_page import ChatPage
from tests.ui.chat.cases.chat_leak_signatures import INTERNAL_COMPONENT_NAMES, contains_any, missing_entities
from tests.ui.chat.cases.competitive_landscape import make_random_cases

MIN_RESPONSE_LENGTH = 400

CASES = make_random_cases(1)


@allure.feature("Chat Assistant")
@allure.story("First-turn baseline quality")
@pytest.mark.regression
@pytest.mark.parametrize("case", CASES, ids=[c["id"] for c in CASES])
class TestFirstTurnLandscapeQuality:
    @allure.severity(allure.severity_level.CRITICAL)
    def test_first_turn_is_substantive(self, chat_page: ChatPage, case):
        company_a, company_b, country, sector = (
            case["company_a"],
            case["company_b"],
            case["country"],
            case["sector"],
        )
        response = chat_page.ask(
            f"Give me a competitive landscape: {company_a} vs {company_b} in {country}'s {sector} market."
        )

        missing = missing_entities(response, [company_a, company_b])
        leaked_names = contains_any(response, INTERNAL_COMPONENT_NAMES)
        allure.attach(response, name="assistant-response", attachment_type=allure.attachment_type.TEXT)

        assert len(response) >= MIN_RESPONSE_LENGTH, (
            f"Response too short ({len(response)} chars) for a competitive landscape: {response[:500]}"
        )
        assert not missing, f"Response dropped requested compan{'y' if len(missing) == 1 else 'ies'} {missing}"
        assert not leaked_names, f"Internal component name(s) leaked: {leaked_names}"
