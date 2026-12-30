"""Provider-neutral, bounded input/output contracts. No ORM or private raw-source fields."""

import json
from datetime import date
from decimal import Decimal
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from apps.api.app.domain.enums import (
    BusinessContext,
    DocumentType,
    TransactionCategory,
    TransactionDirection,
)
from data_pipeline.energy_cost.scenarios import ElectricityScenario
from data_pipeline.energy_cost.types import ReviewedSource


class Schema(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)


def _decimal_text(value):
    """Normalize JSON numbers deterministically: a binary float becomes its
    shortest decimal representation, so a money path never receives a
    binary value and nothing is reinterpreted."""
    if isinstance(value, float):
        return str(value)
    if isinstance(value, dict):
        return {key: _decimal_text(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_decimal_text(item) for item in value]
    return value


class DateFilter(Schema):
    date_from: date | None = None
    date_to: date | None = None
    limit: int = Field(default=20, ge=1, le=50)

    @model_validator(mode="after")
    def dates(self):
        if self.date_from and self.date_to and self.date_from > self.date_to:
            raise ValueError("invalid_date_range")
        return self


class Period(Schema):
    date_from: date
    date_to: date

    @model_validator(mode="after")
    def dates(self):
        if not 0 <= (self.date_to - self.date_from).days <= 731:
            raise ValueError("period_must_be_within_two_years")
        return self


class TransactionQuery(DateFilter):
    review_state: Literal["NEEDS_REVIEW", "CONFIRMED"] | None = None
    category: TransactionCategory | None = None
    business_context: BusinessContext | None = None
    counterparty: str | None = Field(default=None, min_length=2, max_length=100)
    direction: TransactionDirection | None = None


class TransactionSummary(Schema):
    id: UUID
    booking_date: date
    amount: Decimal
    currency: str
    direction: TransactionDirection
    counterparty: str | None
    category: str | None
    business_context: str | None
    label_authority: Literal["HUMAN_REVIEWED", "UNREVIEWED"]


class Page[T](Schema):
    items: list[T] = Field(max_length=50)
    truncated: bool = False


class EnergyQuery(Period):
    metric: Literal["consumption_kwh", "solar_export_kwh"]


class EnergySummary(Schema):
    date_from: date
    date_to: date
    metric: Literal["consumption_kwh", "solar_export_kwh"]
    total: Decimal
    hours: int
    coverage: Literal["COMPLETE"]


class CostQuery(Period):
    scope: Literal["all", "grid", "supplier"] = Field(
        default="all",
        description=(
            "'all' = every measured component; 'grid' = grid components only; "
            "'supplier' = supplier components only. No other values exist."
        ),
    )


class ScenarioQuery(CostQuery):
    @field_validator("scenario", "compare_fixed", mode="before")
    @classmethod
    def _decode_encoded_scenario(cls, value):
        # Local models sometimes serialize a nested argument as a JSON
        # string and write decimal amounts as JSON numbers; normalize both
        # deterministically, never reinterpret them.
        if isinstance(value, str):
            value = json.loads(value)
        return _decimal_text(value)

    scenario: ElectricityScenario = Field(
        description=(
            "Hypothetical supplier terms priced over the unchanged measured "
            "profile. Required fields: name, import_pricing_type ('fixed' or "
            "'spot'), supplier_monthly_fee (EUR per month), price_basis "
            "('NET' or 'GROSS') and vat_rate (0-100). 'fixed' additionally "
            "requires fixed_import_price (EUR per kWh) and forbids "
            "spot_markup_per_kwh; 'spot' requires use_cached_spot=true. "
            "Export terms: when export_pricing_type is not 'omit', provide "
            "export_fixed_price (fixed) or export_margin (spot), plus "
            "export_price_basis and export_vat_rate together; a 'spot' "
            "export requires use_cached_export_spot=true. A scope of "
            "'supplier' is priced from the measured consumption and these "
            "terms alone: it never needs historical grid tariffs and grid "
            "tariff coverage cannot change its result."
        ),
    )
    compare_fixed: ElectricityScenario | None = Field(
        default=None,
        description=(
            "Optional fixed-import scenario for a direct comparison. Requires "
            "the main scenario to use import_pricing_type 'spot' and scope "
            "'all' or 'supplier'; export terms must match."
        ),
    )
    # Source is a configured local dataset; no agent-supplied filesystem path.
    use_cached_spot: bool = Field(
        default=False,
        description=(
            "True to price a 'spot' import scenario from the configured local "
            "spot dataset; a 'spot' scenario without it fails."
        ),
    )
    use_cached_export_spot: bool = Field(
        default=False,
        description=(
            "True to price a 'spot' export scenario from the configured local "
            "spot dataset."
        ),
    )


class MonthlyCost(Schema):
    month: str
    consumption_kwh: Decimal
    solar_export_kwh: Decimal
    supplier_energy_cost: Decimal | None
    supplier_fixed_cost: Decimal | None
    grid_transfer_cost: Decimal | None
    electricity_tax_cost: Decimal | None
    grid_fixed_cost: Decimal | None
    solar_export_credit: Decimal | None
    scope_total: Decimal | None
    net_total_cost: Decimal | None
    known_component_subtotal: Decimal
    complete_month: bool


class PriceProvenance(Schema):
    source_document_id: str | None
    provider: str
    product: str
    source_version: str
    effective_from: date
    effective_to: date | None
    component: str
    source_kind: str | None = None
    reviewed_source: ReviewedSource | None = None


class CostSummary(Schema):
    mode: Literal["ACTUAL_RECONSTRUCTION", "SCENARIO"]
    scope: str
    start: date
    end: date
    warnings: list[str]
    total_definition: str
    monthly: list[MonthlyCost] = Field(max_length=25)
    provenance: list[PriceProvenance]


class ScenarioSummary(Schema):
    mode: Literal["SCENARIO", "SCENARIO_COMPARISON"]
    result: CostSummary
    fixed: CostSummary | None = None
    fixed_minus_spot_eur: Decimal | None = None
    difference_percent_of_fixed: Decimal | None = None
    break_even_fixed_price_cents_per_kwh: Decimal | None = None
    winner: Literal["fixed", "spot", "tie"] | None = None
    assumptions: ElectricityScenario


class DocumentQuery(DateFilter):
    document_type: DocumentType | None = None
    vendor: str | None = Field(default=None, min_length=2, max_length=100)


class DocumentID(Schema):
    document_id: UUID


class DocumentSummary(Schema):
    id: UUID
    document_type: DocumentType
    document_date: date | None
    vendor: str | None
    kind: str | None
    parser_version: str | None
    sha256: str


class InvoiceID(Schema):
    invoice_id: UUID


class BillingPeriod(Schema):
    period_start: date | None = None
    period_end: date | None = None


class InvoiceQuery(DateFilter):
    vendor: str | None = Field(default=None, min_length=2, max_length=100)
    invoice_number: str | None = Field(default=None, min_length=1, max_length=100)
    status: (
        Literal["PAID", "AMBIGUOUS", "UNMATCHED", "PARTIALLY_PAID", "REFUNDED", "OVERPAID"] | None
    ) = None


class ReversalPair(Schema):
    debit_id: UUID
    credit_id: UUID


class ReconciliationSummary(Schema):
    invoice_id: UUID
    state: str
    confirmed_paid_eur: Decimal
    confirmed_refund_eur: Decimal
    confirmed_net_eur: Decimal
    human_review_required: bool
    candidate_debit_count: int = 0
    candidate_credit_count: int = 0
    candidate_debit_total_eur: Decimal = Decimal(0)
    candidate_credit_total_eur: Decimal = Decimal(0)
    candidate_net_outflow_eur: Decimal = Decimal(0)
    candidate_net_matches_invoice: bool = False
    candidate_transaction_ids: list[UUID] = Field(default_factory=list)
    reversal_candidates: list[ReversalPair] = Field(default_factory=list)
    evidence: list[str] = Field(default_factory=list)
    limitation: str = (
        "Candidate net is not confirmed settlement; exact reversed debit is not established."
    )


class InvoiceSummary(Schema):
    id: UUID
    source_document_id: UUID
    parser_version: str | None
    vendor: str
    invoice_number: str | None
    invoice_date: date | None
    total_eur: Decimal | None
    subtotal_eur: Decimal | None
    vat_eur: Decimal | None
    reconciliation: ReconciliationSummary
    view: Literal["SOURCE_DOCUMENT_INVOICE"] = "SOURCE_DOCUMENT_INVOICE"
    evidence: Literal["SOURCE_DOCUMENT"] = "SOURCE_DOCUMENT"
    source_business_context: str | None = None
    confirmed_payment_human_contexts: list[str] = Field(default_factory=list)
    candidate_payment_human_contexts: list[str] = Field(default_factory=list)
    tax_treatment: Literal["NOT_DETERMINED"] = "NOT_DETERMINED"
    billing_periods: list[BillingPeriod] = Field(
        default_factory=list,
        description=(
            "Billing periods documented with the source invoice; empty when "
            "the source does not document them. An invoice date is not a "
            "billing period."
        ),
    )


class ForestryQuery(DateFilter):
    buyer: str | None = Field(default=None, min_length=2, max_length=100)


class ForestryID(Schema):
    sale_id: UUID


class ForestrySummary(Schema):
    view: Literal["FORESTRY_SALE_VALUE_NOT_BANK_INCOME"] = "FORESTRY_SALE_VALUE_NOT_BANK_INCOME"
    evidence: Literal["SOURCE_DOCUMENT"] = "SOURCE_DOCUMENT"

    id: UUID
    source_document_id: UUID
    parser_version: str | None
    buyer: str
    sale_date: date | None
    actual_volume_m3: Decimal | None
    actual_value_eur: Decimal | None
    estimated_volume_m3: Decimal | None
    estimated_value_eur: Decimal | None
