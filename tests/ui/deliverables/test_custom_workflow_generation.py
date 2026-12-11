import allure
import pytest

from pages.custom_workflow_page import CustomWorkflowPage
from utils.custom_workflow_cases import (
    ADHOC_LABEL,
    CUSTOM_WORKFLOW_AGENTS,
    CUSTOM_WORKFLOW_PROMPT,
    manifest_case,
)


@allure.feature("Custom workflow")
@allure.story("Pick agents from the catalog, write a prompt, answer the questions and generate")
@allure.severity(allure.severity_level.CRITICAL)
@pytest.mark.regression
def test_create_custom_workflow_deliverable(logged_in_session_page, start_generation, manifest):
    entry = manifest_case(ADHOC_LABEL, CUSTOM_WORKFLOW_PROMPT, "ui")
    flow = CustomWorkflowPage(logged_in_session_page)
    try:
        flow.open_catalog()
        flow.select_agents(CUSTOM_WORKFLOW_AGENTS)
        flow.set_prompt(CUSTOM_WORKFLOW_PROMPT)
        chat_id = flow.start_framing()
        allure.attach(chat_id, name="work session chat id", attachment_type=allure.attachment_type.TEXT)
        flow.answer_questions()
        start_generation(flow.generate_document)
    except Exception as e:
        # recorded before re-raising: the daily report then lists the case as "Failed to start" (replacing its row
        # from an earlier run) instead of leaving it out
        manifest.failed(entry, e)
        raise
    manifest.started(entry, logged_in_session_page.url)
