"""Custom-workflow cases shared by the UI and API runners.

Two kinds:
  * ad-hoc: CUSTOM_WORKFLOW_AGENTS + CUSTOM_WORKFLOW_PROMPT — agents picked one by one from the catalog.
  * saved: SAVED_WORKFLOW_CASES — a named "deliverable template" (custom structure) made of ordered catalog agents
    plus a brief. If the account already has a saved structure with that name it is used as it is; otherwise the
    runner creates it first (UI: catalog -> "Save as a deliverable template"; API: POST /api/custom-projects).

Agent names are matched against the catalog case-insensitively, in the order given (that order is the structure's).
"""

from dataclasses import dataclass

CUSTOM_WORKFLOW_AGENTS = ["Market Entry Analyst", "Regulatory Impact Analyst"]

CUSTOM_WORKFLOW_PROMPT = (
    "Assess whether Raiffeisen Bank International, a mid-size European bank, should enter the Moroccan retail "
    "banking market and what regulatory changes it must prepare for. Client: Raiffeisen Bank International; "
    "business segment: retail banking; geography: Morocco."
)


@dataclass(frozen=True)
class SavedWorkflowCase:
    slug: str
    name: str  # what the saved structure is called in the account — also how an existing one is recognised
    brief: str
    agents: tuple[str, ...]


SAVED_WORKFLOW_CASES = [
    SavedWorkflowCase(
        slug="pricing-strategy",
        name="QA Pricing Strategy - Asset Servicing",
        brief=(
            "This is a product strategy project for Pictet. Define pricing approaches for its asset-servicing "
            "offerings and assess their profitability. Client: Pictet; business segment: asset servicing (custody, "
            "fund administration and securities lending); geography: Switzerland. Success is measured by "
            "actionable recommendations that improve margin and competitive positioning in the Swiss "
            "asset-servicing market."
        ),
        agents=(
            "Price waterfall",
            "Willingness-to-pay",
            "Leakage analysis",
            "Uplift levers",
            "Peer set selection",
            "KPI collection",
            "Gap dashboard",
            "Benchmark insights",
            "Option generation",
            "Evaluation criteria",
            "Option scoring",
            "Recommendation",
        ),
    ),
    SavedWorkflowCase(
        slug="new-products-dach",
        name="QA New Products - DACH",
        brief=(
            "This is a product strategy project for BCGE (Banque Cantonale de Genève). Define new products or "
            "services, specifying the operating and delivery requirements for each. Client: BCGE; business "
            "segment: private and retail banking; geography: Switzerland and the broader DACH region. "
            "Recommendations must cover both the product or service concept and the operational implications for "
            "delivery, including compliance with FINMA regulations and integration with BCGE's existing "
            "technology stack. Success is measured by the clarity and feasibility of the proposed offerings and "
            "their fit with BCGE's strategic objectives."
        ),
        agents=(
            "Segmentation criteria",
            "Segment build",
            "Segment profiles",
            "Value proposition per segment",
            "Market sizing",
            "Trend analysis",
            "Growth drivers",
            "Implications for client",
            "Assumptions register",
            "Cost-benefit model",
            "Sensitivity analysis",
            "Investment summary",
            "Offer design and MVP definition",
        ),
    ),
    SavedWorkflowCase(
        slug="marketing-demand",
        name="QA Marketing Strategy - Demand Gen",
        # the source brief had unfilled placeholders (client name, geography, business lines); filled in
        brief=(
            "This is a marketing strategy project for BNP Paribas. Define the marketing strategy, operating model "
            "and organisational capabilities required to generate demand for its core offerings. Client: BNP "
            "Paribas; business segments: retail banking, wealth management and digital channels; geography: the "
            "United Kingdom and Western Europe. The goal is actionable recommendations that enable scalable "
            "demand generation, align the operating model with growth ambitions and build the organisational "
            "capabilities needed for sustained market impact."
        ),
        agents=(
            "Segmentation criteria",
            "Segment build",
            "Segment profiles",
            "Value proposition per segment",
            "Design Principles operating Model",
            "Transition logic",
            "Peer set selection",
            "KPI collection",
            "Gap dashboard",
            "Benchmark insights",
            "KPI Tree and Dashboard Spec",
            "Channel and Marketing Mix Analysis",
        ),
    ),
]


ADHOC_LABEL = "ad-hoc agents"


def manifest_case(label: str, prompt: str, runner: str) -> dict:
    """The manifest entry the daily collector reads (keyed by type_label, so one row per case and runner)."""
    return {
        "type_label": f"Custom workflow: {label}",
        "question": prompt,
        "document_path": None,
        "runner": runner,
    }
