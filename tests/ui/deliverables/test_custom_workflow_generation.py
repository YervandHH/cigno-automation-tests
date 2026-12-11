import allure
import pytest

from pages.custom_workflow_page import CustomWorkflowPage
from utils.custom_workflow_cases import (
    ADHOC_LABEL,
    CUSTOM_WORKFLOW_AGENTS,
    CUSTOM_WORKFLOW_PROMPT,
    SAVED_WORKFLOW_CASES,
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


@allure.feature("Custom workflow")
@allure.story("Generate from a saved custom workflow — created first when the account doesn't have it")
@allure.severity(allure.severity_level.CRITICAL)
@pytest.mark.regression
@pytest.mark.parametrize("case", SAVED_WORKFLOW_CASES, ids=lambda case: case.slug)
def test_generate_from_saved_custom_workflow(logged_in_session_page, start_generation, manifest, case):
    entry = manifest_case(case.name, case.brief, "ui")
    flow = CustomWorkflowPage(logged_in_session_page)
    try:
        flow.open_catalog()
        created = flow.ensure_saved_structure(case.name, case.brief, list(case.agents))
        allure.attach(
            f"{case.name}: {'created' if created else 'already saved — used as is'}",
            name="saved structure",
            attachment_type=allure.attachment_type.TEXT,
        )
        chat_id = flow.start_framing()  # the structure's saved brief is already in the brief box
        allure.attach(chat_id, name="work session chat id", attachment_type=allure.attachment_type.TEXT)
        flow.answer_questions()
        start_generation(flow.generate_document)
    except Exception as e:
        manifest.failed(entry, e)
        raise
    manifest.started(entry, logged_in_session_page.url)
