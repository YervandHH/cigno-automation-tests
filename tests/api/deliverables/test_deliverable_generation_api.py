import allure
import pytest

from utils import config
from utils.cigno_api import CignoApi
from utils.deliverable_cases import BASELINE_PARAMS, document_for_type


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
    }

    try:
        project_id, project_name = api_project(client_label)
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
