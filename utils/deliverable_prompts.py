import re
from dataclasses import dataclass, field


@dataclass(frozen=True)
class DatasetBrief:
    type_slug: str
    client: str
    brief: str
    extra_fields: dict[str, str | list[str]] = field(default_factory=dict)


DATASET_BRIEFS: list[DatasetBrief] = [
    DatasetBrief(
        "ai_strategy",
        "UBS",
        "Define an AI strategy for UBS, including assessment of key competitors' AI "
        "initiatives, prioritised use cases, and suggested implementation roadmap.",
    ),
    DatasetBrief(
        "merger_acquisition",
        "Google",
        "Build a long list of acquisition targets for Google in Europe, apply strategic "
        "screening criteria, and produce a justified short list with rationale per target.",
    ),
    DatasetBrief(
        "product_strategy",
        "UBS",
        "Define a comprehensive pension strategy for the Swiss market, addressing both corporate and "
        "retail client segments and covering all major pension product types, including Pillar 2, Pillar "
        "3a, and supplementary pensions. The brief should include market sizing by product type, a "
        "competitive landscape analysis of leading Swiss pension providers, an internal assessment of "
        "current pension product capabilities, a gap analysis versus top competitors, and the development "
        "of strategic options such as new product launches, partnerships, or buy-vs-build decisions. "
        "Expected outputs are prioritized strategic recommendations and a high-level implementation "
        "roadmap tailored to the Swiss pension market.",
        extra_fields={
            "product_or_service_scope": ["Pension products (Pillar 2, Pillar 3a, supplementary pensions)"],
            "geographical_scope": ["Switzerland"],
        },
    ),
    DatasetBrief(
        "market_entry_strategy",
        "Euronext",
        "This is a Market Entry Strategy project. Euronext is evaluating entry into a selected Latin "
        "American country, seeking a comprehensive assessment of market attractiveness, regulatory "
        "environment, and competitive landscape for its core exchange and post-trade services. The "
        "analysis should cover all major Latin American markets where Euronext does not currently "
        "operate, with a focus on identifying the most viable country for entry, key barriers, and "
        "potential partnership or acquisition opportunities. Out of scope are countries where Euronext "
        "already has a direct presence, as well as non-core financial services unrelated to exchange "
        "operations. The expected output is a prioritised shortlist of target countries, a detailed "
        "market entry assessment for the top candidate, and high-level recommendations on entry models "
        "and next steps.",
        extra_fields={
            "target_market": ["Latin America"],
            "product_or_service": ["Exchange and post-trade services"],
        },
    ),
    DatasetBrief(
        "vendor_selection",
        "BCGE",
        "Define a vendor selection strategy for Banque Cantonale de Geneve to evaluate and select the most "
        "suitable PMS platform, including business scope definition, IT constraints assessment, vendor "
        "long-listing and shortlisting, RFI preparation, and final scoring and negotiation support.",
        extra_fields={"business_scope": ["PMS platform"], "target_market": ["Switzerland"]},
    ),
    DatasetBrief(
        "regulatory_change_management",
        "Pictet",
        "Analyse the impact on Pictet Group in Switzerland of the revised Swiss Anti-Money Laundering Act "
        "(AMLA), including implications on the Target Operating Model (TOM), governance and controls, and "
        "the definition of a remediation and implementation roadmap.",
        extra_fields={
            "geographical_scope": ["Switzerland"],
            "regulation": "Revised Swiss Anti-Money Laundering Act (AMLA)",
        },
    ),
    DatasetBrief(
        "data_maturity_assessment",
        "BNP Paribas",
        "BNP Paribas wants to evaluate its enterprise-wide data maturity, remediate legacy data governance "
        "and data quality issues, and prepare for major regulatory-driven data programs such as BCBS 239, "
        "ESG reporting, and risk data aggregation across Retail, Corporate and Investment Banking.",
    ),
    DatasetBrief(
        "business_unit_strategy",
        "UBS",
        "Review the strategy of the Wealth Management business unit of UBS to increase focus on the "
        "Ultra-High-Net-Worth (UHNW) client segment globally while supporting the bank's corporate "
        "ambition to grow fee-based revenues and reinforce its leadership in global wealth management.",
        extra_fields={"business_unit": "Wealth Management", "geographical_scope": ["Global"]},
    ),
]


# Used when a brief's client doesn't exist yet in the test account's org and has to be created.
CLIENT_WEBSITES = {
    "UBS": "ubs.com",
    "BNP Paribas": "bnpparibas.com",
    "Google": "google.com",
    "Euronext": "euronext.com",
    "Pictet": "pictet.com",
    "BCGE": "bcge.ch",
}


def brief_for_question(question: str | None) -> DatasetBrief | None:
    """The dataset brief a manifest case was generated from — the manifest records the brief's text, not the brief."""
    if not question:
        return None
    squash = lambda text: re.sub(r"\s+", " ", text).strip()  # noqa: E731
    question = squash(question)
    return next((b for b in DATASET_BRIEFS if squash(b.brief) == question), None)


def briefs_for(type_slug: str) -> list[DatasetBrief]:
    return [b for b in DATASET_BRIEFS if b.type_slug == type_slug]
