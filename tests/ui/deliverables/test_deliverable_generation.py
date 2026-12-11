import allure
import pytest

from pages.left_nav_page import LeftNavPage
from utils import config
from utils.deliverable_cases import BASELINE_PARAMS, compose_brief, document_for_type, scope_field_values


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
    start_generation,
    manifest,
    type_slug,
    type_label,
    required_document,
    prompt,
    extra_fields,
    client_label,
):
    left_nav = LeftNavPage(logged_in_session_page)
    document_path = str(document_for_type(type_label)) if required_document else None
    output_format = config.output_format(type_slug)
    entry = {
        "type_label": type_label,
        "question": prompt or "(default template prompt)",
        "document_path": document_path,
        "output_format": output_format,
    }

    try:
        _, project_name = client_and_project(client_label)
        brief = left_nav.start_deliverable(project_name)
        if brief.has_type_picker():
            if output_format != "pptx":
                pytest.skip(f"output format {output_format!r} is a brief-first option; this env has the typed flow")
            brief.click_standard_project()
            brief.select_type(type_label)
            if prompt:
                brief.set_brief(prompt)
            brief.send_brief()
            brief.enable_fasttrack()
            brief.confirm_fasttrack_steps(
                scope_field_values(type_slug, extra_fields), prompt_override=prompt, document_path=document_path
            )
            start_generation(brief.generate)
        else:
            # brief-first: no type to pick — the brief (scope fields folded in) is all Cigno gets; it frames it,
            # asks its questions (suggested answers taken) and picks the sections itself
            entry["question"] = compose_brief(type_slug, prompt, extra_fields, client_label)
            if document_path:
                brief.attach_document(document_path)
            brief.set_brief(entry["question"])
            chat_id = brief.start_framing()
            allure.attach(chat_id, name="work session chat id", attachment_type=allure.attachment_type.TEXT)
            brief.answer_questions()
            if output_format == "word":
                brief.select_word_template()
            start_generation(brief.generate_document)
    except Exception as e:
        # recorded before re-raising: the daily report then lists the case as "Failed to start" (replacing its row
        # from an earlier run) instead of leaving it out
        manifest.failed(entry, e)
        raise
    manifest.started(entry, logged_in_session_page.url)
