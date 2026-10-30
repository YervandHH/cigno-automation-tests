from dataclasses import dataclass, field


@dataclass(frozen=True)
class ScopeField:
    key: str
    label: str
    element_id: str
    widget: str


@dataclass(frozen=True)
class DeliverableType:
    slug: str
    label: str
    requires_document: bool = False
    scope_fields: tuple[ScopeField, ...] = field(default_factory=tuple)


DELIVERABLE_TYPES: dict[str, DeliverableType] = {
    dt.slug: dt
    for dt in [
        DeliverableType("ai_strategy", "AI Strategy"),
        DeliverableType(
            "business_unit_strategy",
            "Business Unit Strategy",
            scope_fields=(
                ScopeField("business_unit", "Business Unit Name", "root_scope_business_unit", "text"),
                ScopeField("geographical_scope", "Geographical Scope", "root_scope_geographical_scope", "tags"),
            ),
        ),
        DeliverableType("data_maturity_assessment", "Data Maturity Assessment", requires_document=True),
        DeliverableType("merger_acquisition", "M&A Strategy"),
        DeliverableType(
            "market_entry_strategy",
            "Market Entry Strategy",
            scope_fields=(
                ScopeField("target_market", "Target Market", "root_scope_target_market", "tags"),
                ScopeField(
                    "product_or_service", "Product or Service to launch", "root_scope_product_or_service", "tags"
                ),
            ),
        ),
        DeliverableType(
            "product_strategy",
            "Product Strategy",
            scope_fields=(
                ScopeField(
                    "product_or_service_scope",
                    "Product or Service scope",
                    "root_scope_product_or_service_scope",
                    "tags",
                ),
                ScopeField("geographical_scope", "Geographical Scope", "root_scope_geographical_scope", "tags"),
            ),
        ),
        DeliverableType(
            "regulatory_change_management",
            "Regulatory Change Management",
            requires_document=True,
            scope_fields=(
                ScopeField("geographical_scope", "Geographical Scope", "root_scope_geographical_scope", "tags"),
                ScopeField("regulation", "Regulation in scope", "root_scope_regulation", "text"),
            ),
        ),
        DeliverableType(
            "vendor_selection",
            "Vendor Selection",
            scope_fields=(
                ScopeField("business_scope", "Business Scope", "root_scope_business_scope", "tags"),
                ScopeField("target_market", "Target Market", "root_scope_target_market", "tags"),
            ),
        ),
    ]
}
