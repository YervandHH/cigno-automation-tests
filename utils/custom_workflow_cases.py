"""The custom-workflow case shared by the UI and API runners: CUSTOM_WORKFLOW_AGENTS picked one by one from the
catalog, plus CUSTOM_WORKFLOW_PROMPT. Agent names are matched against the catalog case-insensitively, in this order.
"""

CUSTOM_WORKFLOW_AGENTS = ["Market Entry Analyst", "Regulatory Impact Analyst"]

CUSTOM_WORKFLOW_PROMPT = (
    "Assess whether Raiffeisen Bank International, a mid-size European bank, should enter the Moroccan retail "
    "banking market and what regulatory changes it must prepare for. Client: Raiffeisen Bank International; "
    "business segment: retail banking; geography: Morocco."
)


ADHOC_LABEL = "ad-hoc agents"


def manifest_case(label: str, prompt: str, runner: str) -> dict:
    """The manifest entry the daily collector reads (keyed by type_label, so one row per case and runner)."""
    return {
        "type_label": f"Custom workflow: {label}",
        "question": prompt,
        "document_path": None,
        "runner": runner,
    }
