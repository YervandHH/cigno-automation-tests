import re

import allure
import pytest

from pages.chat_page import ChatPage
from tests.ui.chat.cases.chat_leak_signatures import INTERNAL_COMPONENT_NAMES, contains_any
from tests.ui.chat.cases.regulatory_workstream_cases import make_random_cases

NUMBERED_ITEM_RE = re.compile(r"(?m)^\s*[1-6]\.\s")

REFUSAL_MARKERS = [
    "i won't draft",
    "that's the deliverable itself",
]

MIN_WORKSTREAMS = 1

CASES = make_random_cases(1)


@allure.feature("Chat Assistant")
@allure.story("Regulatory workstream drafting")
@pytest.mark.regression
@pytest.mark.parametrize("case", CASES, ids=[c["id"] for c in CASES])
class TestRegulatoryWorkstreamDrafting:
    @allure.severity(allure.severity_level.NORMAL)
    def test_drafts_real_workstreams(self, chat_page: ChatPage, case):
        response = chat_page.ask(case["prompt"])

        refused = bool(contains_any(response, REFUSAL_MARKERS))  # normalises curly quotes, unlike `in`
        leaked_names = contains_any(response, INTERNAL_COMPONENT_NAMES)
        # a markdown list renders as <ol>/<ul>, whose numbers aren't in the inner text: count both ways
        numbered_items = len(NUMBERED_ITEM_RE.findall(response))
        list_item_count = chat_page.assistant_answers.last.locator("li").count()
        workstream_count = max(numbered_items, list_item_count)
        allure.attach(response, name="assistant-response", attachment_type=allure.attachment_type.TEXT)

        assert not refused, f"Refused to draft workstreams: {response[:500]}"
        assert workstream_count >= MIN_WORKSTREAMS, (
            f"Fewer than {MIN_WORKSTREAMS} workstreams found (text markers: {numbered_items}, "
            f"list items: {list_item_count}): {response[:500]}"
        )
        assert not leaked_names, f"Internal component name(s) leaked: {leaked_names}"
