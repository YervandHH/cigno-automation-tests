from urllib.parse import urlparse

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

# same hand-off as the standard flow: the deliverable page starts the karapp run, then writes the research record
# that links the deliverable to it (POST /api/research)
RESEARCH_LINK_TIMEOUT_MS = 120_000


def _is_research_link(response) -> bool:
    return response.request.method == "POST" and urlparse(response.url).path == "/api/research"


def _record(manifest, entry, page, error=None):
    if error is None:
        manifest.append({**entry, "deliverable_url": page.url, "status": "started"})
    else:
        manifest.append({**entry, "deliverable_url": None, "status": "failed", "error": str(error)})


def _generate_and_check(page, flow):
    with page.expect_response(_is_research_link, timeout=RESEARCH_LINK_TIMEOUT_MS) as link:
        flow.generate_document()
    assert link.value.ok, f"Linking the deliverable to its run failed: POST /api/research → {link.value.status}"
    assert "/deliverable/" in page.url, f"Not on a deliverable page: {page.url}"


@allure.feature("Custom workflow")
@allure.story("Pick agents from the catalog, write a prompt, answer the questions and generate")
@allure.severity(allure.severity_level.CRITICAL)
@pytest.mark.regression
def test_create_custom_workflow_deliverable(logged_in_session_page, manifest):
    entry = manifest_case(ADHOC_LABEL, CUSTOM_WORKFLOW_PROMPT, "ui")
    flow = CustomWorkflowPage(logged_in_session_page)
    try:
        flow.open_catalog()
        flow.select_agents(CUSTOM_WORKFLOW_AGENTS)
        flow.set_prompt(CUSTOM_WORKFLOW_PROMPT)
        chat_id = flow.start_framing()
        allure.attach(chat_id, name="work session chat id", attachment_type=allure.attachment_type.TEXT)
        flow.answer_questions()
        _generate_and_check(logged_in_session_page, flow)
    except Exception as e:
        _record(manifest, entry, logged_in_session_page, e)
        raise
    _record(manifest, entry, logged_in_session_page)


@allure.feature("Custom workflow")
@allure.story("Generate from a saved custom workflow — created first when the account doesn't have it")
@allure.severity(allure.severity_level.CRITICAL)
@pytest.mark.regression
@pytest.mark.parametrize("case", SAVED_WORKFLOW_CASES, ids=lambda case: case.slug)
def test_generate_from_saved_custom_workflow(logged_in_session_page, manifest, case):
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
        _generate_and_check(logged_in_session_page, flow)
    except Exception as e:
        _record(manifest, entry, logged_in_session_page, e)
        raise
    _record(manifest, entry, logged_in_session_page)
