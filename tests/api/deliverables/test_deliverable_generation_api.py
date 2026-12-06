import allure
import pytest

from utils import config
from utils.cigno_api import CignoApi
from utils.custom_workflow_api import CustomWorkflowApi
from utils.deliverable_cases import BASELINE_PARAMS, compose_brief, document_for_type


@allure.feature("Deliverable creation")
@allure.story("Create and generate each deliverable type once via the API — one per type")
@allure.severity(allure.severity_level.NORMAL)
@pytest.mark.regression
@pytest.mark.parametrize(
    "type_slug, type_label, required_document, prompt, extra_fields, client_label", BASELINE_PARAMS
)
def test_generate_deliverable_via_api(
    cigno_api: CignoApi,
    api_project,
    manifest,
    type_slug,
    type_label,
    required_document,
    prompt,
    extra_fields,
    client_label,
):
    brief = prompt or ""
    document_path = document_for_type(type_label) if required_document else None
    entry = {
        "type_label": type_label,
        "question": prompt or "(default template prompt)",
        "document_path": str(document_path) if document_path else None,
        "runner": "api",
        "output_format": config.output_format(type_slug),
    }
    if entry["output_format"] != "pptx" and config.DELIVERABLE_FLOW != "brief":
        pytest.skip(f"output format {entry['output_format']!r} is a brief-first option; this run uses the typed flow")

    try:
        project_id, project_name, client_id = api_project(client_label)
        if config.DELIVERABLE_FLOW == "brief":
            # no type to pick: the brief (scope fields folded in) + document go to the framing, which picks the
            # sections; its questions get their suggested answers
            entry["question"] = compose_brief(type_slug, prompt, extra_fields, client_label)
            project = {"id": project_id, "name": project_name, "client_id": client_id, "client_name": client_label}
            started = CustomWorkflowApi(cigno_api).create_and_generate_from_brief(
                entry["question"], project, document_path, output_format=entry["output_format"]
            )
        else:
            started = cigno_api.create_and_generate_deliverable(
                project_id=project_id,
                type_slug=type_slug,
                brief=brief,
                extra_fields=extra_fields,
                document_path=document_path,
                client_name=client_label,
                project_name=project_name,
            )
    except Exception as e:
        manifest.append({**entry, "deliverable_url": None, "status": "failed", "error": str(e)})
        raise

    manifest.append(
        {
            **entry,
            "deliverable_url": f"{config.BASE_URL}/deliverable/{started['deliverable_id']}",
            "status": "started",
            "run_id": started["run_id"],
            "workflow_id": started["workflow_id"],
        }
    )

    if config.DELIVERABLE_FLOW == "brief":
        stored = cigno_api.get(f"/api/deliverables/{started['deliverable_id']}")
        assert stored["project"] == project_id, f"deliverable filed under {stored['project']!r}, not its project"
        assert stored["project_type"] == "custom_project"
        assert len(stored["custom_project_agents"]) == len(started["plan"]["tracks"]) > 0
        if entry["output_format"] == "word":
            word_template_id = stored["deliverable_form_values"].get("word_template_id")
            assert word_template_id, "Word output requested but the deliverable has no word_template_id"
            assert all(a["templateId"] == word_template_id for a in stored["custom_project_agents"])
