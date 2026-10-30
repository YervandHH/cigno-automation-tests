from urllib.parse import urlparse

import allure
import pytest

from pages.left_nav_page import LeftNavPage
from utils.deliverable_cases import BASELINE_PARAMS, document_for_type
from utils.deliverable_types import DELIVERABLE_TYPES

# After Generate, the deliverable page starts the karapp run and only then writes the research record that links
# the deliverable to it (POST /api/research). Moving on before that leaves the deliverable empty for good, so the
# test waits for that call.
RESEARCH_LINK_TIMEOUT_MS = 120_000


def _is_research_link(response) -> bool:
    return response.request.method == "POST" and urlparse(response.url).path == "/api/research"


@allure.feature("Deliverable creation")
@allure.story("Create and generate each deliverable type once — one per type")
@allure.severity(allure.severity_level.NORMAL)
@pytest.mark.regression
@pytest.mark.parametrize(
    "type_slug, type_label, required_document, prompt, extra_fields, client_label", BASELINE_PARAMS
)
def test_generate_deliverable(
    logged_in_session_page,
    client_and_project,
    manifest,
    type_slug,
    type_label,
    required_document,
    prompt,
    extra_fields,
    client_label,
):
    question = prompt or "(default template prompt)"
    left_nav = LeftNavPage(logged_in_session_page)

    field_values = {
        scope_field.label: ", ".join(value) if isinstance(value, list) else value
        for scope_field in DELIVERABLE_TYPES[type_slug].scope_fields
        if (value := extra_fields.get(scope_field.key)) is not None
    }
    document_path = str(document_for_type(type_label)) if required_document else None

    try:
        _, project_name = client_and_project(client_label)
        brief = left_nav.start_deliverable(project_name)
        brief.click_build_a_deliverable()
        brief.click_standard_project()
        brief.select_type(type_label)
        if prompt:
            brief.set_brief(prompt)
        brief.send_brief()
        brief.enable_fasttrack()
        brief.confirm_fasttrack_steps(field_values, prompt_override=prompt, document_path=document_path)
        with logged_in_session_page.expect_response(_is_research_link, timeout=RESEARCH_LINK_TIMEOUT_MS) as link:
            brief.generate()
        assert link.value.ok, f"Linking the deliverable to its run failed: POST /api/research → {link.value.status}"
    except Exception as e:
        manifest.append(
            {
                "type_label": type_label,
                "question": question,
                "deliverable_url": None,
                "status": "failed",
                "error": str(e),
                "document_path": document_path,
            }
        )
        raise
    else:
        manifest.append(
            {
                "type_label": type_label,
                "question": question,
                "deliverable_url": logged_in_session_page.url,
                "status": "started",
                "document_path": document_path,
            }
        )
