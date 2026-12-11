import json

import allure
import pytest

from utils.custom_workflow_api import CustomWorkflowApi, compare_plan_to_selection
from utils.custom_workflow_cases import (
    ADHOC_LABEL,
    CUSTOM_WORKFLOW_AGENTS,
    CUSTOM_WORKFLOW_PROMPT,
    SAVED_WORKFLOW_CASES,
    manifest_case,
)


def _check_framed_deliverable(cigno_api, started: dict, picked_agents: list[str], attachment_name: str) -> None:
    changes = compare_plan_to_selection(started["plan"], picked_agents)
    allure.attach(json.dumps(changes, indent=2), name=attachment_name, attachment_type=allure.attachment_type.JSON)
    assert started["deliverable_id"] and started["run_id"] and started["workflow_id"]
    stored = cigno_api.get(f"/api/deliverables/{started['deliverable_id']}")
    assert stored["project_type"] == "custom_project"
    assert len(stored["custom_project_agents"]) == len(started["plan"]["tracks"])


@allure.feature("Custom workflow")
@allure.story("Pick agents from the catalog, frame the brief, answer the questions and generate — via the API")
@allure.severity(allure.severity_level.CRITICAL)
@pytest.mark.regression
def test_create_custom_workflow_deliverable_via_api(cigno_api, manifest):
    entry = manifest_case(ADHOC_LABEL, CUSTOM_WORKFLOW_PROMPT, "api")
    try:
        started = CustomWorkflowApi(cigno_api).create_and_generate(CUSTOM_WORKFLOW_AGENTS, CUSTOM_WORKFLOW_PROMPT)
    except Exception as e:
        # recorded before re-raising: the daily report then lists the case as "Failed to start" (replacing its row
        # from an earlier run) instead of leaving it out
        manifest.failed(entry, e)
        raise
    manifest.started_via_api(entry, started)
    _check_framed_deliverable(cigno_api, started, CUSTOM_WORKFLOW_AGENTS, "framing vs picked agents")


@allure.feature("Custom workflow")
@allure.story("Generate from a saved custom workflow — created first when the account doesn't have it — via the API")
@allure.severity(allure.severity_level.CRITICAL)
@pytest.mark.regression
@pytest.mark.parametrize("case", SAVED_WORKFLOW_CASES, ids=lambda case: case.slug)
def test_generate_from_saved_custom_workflow_via_api(cigno_api, manifest, case):
    flow = CustomWorkflowApi(cigno_api)
    entry = manifest_case(case.name, case.brief, "api")

    try:
        saved, created = flow.ensure_saved(case.name, case.brief, case.agents)
    except Exception as e:
        manifest.failed(entry, e)
        raise
    allure.attach(
        f"{case.name}: {'created' if created else 'already saved — used as is'} ({saved['_id']})",
        name="saved structure",
        attachment_type=allure.attachment_type.TEXT,
    )
    if created:
        assert [a["name"].lower() for a in saved["agents"]] == [n.lower() for n in case.agents], "agents or order lost"
        assert saved["prompt"] == case.brief

    try:
        started = flow.create_and_generate_from_saved(saved)
    except Exception as e:
        manifest.failed(entry, e)
        raise
    manifest.started_via_api(entry, started)
    _check_framed_deliverable(cigno_api, started, [a["name"] for a in saved["agents"]], "framing vs saved agents")
