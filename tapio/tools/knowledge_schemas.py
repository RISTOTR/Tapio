"""Typed contracts for the AI-Core knowledge boundary.

Inputs and outputs mirror the shared MCP knowledge service. All retrieved
content is untrusted private evidence and stays inert data; an empty result
is missing evidence, never verified absence.
"""

from datetime import date
from typing import Literal

from pydantic import Field, model_validator

from .schemas import Schema

RecordType = Literal[
    "fact",
    "evidence-source",
    "domain-relationship",
    "verification",
    "contradiction",
    "correction",
    "collection-memory",
]


class KnowledgeQuery(Schema):
    query: str = Field(min_length=1, max_length=500)
    domains: list[str] | None = Field(default=None, max_length=8)
    record_types: list[RecordType] | None = Field(default=None, max_length=8)
    doc_types: list[str] | None = Field(default=None, max_length=8)
    date_from: date | None = None
    date_to: date | None = None
    amount: float | str | None = None
    currency: str | None = Field(default=None, max_length=8)
    limit: int = Field(default=10, ge=1, le=20)


class KnowledgeFactID(Schema):
    fact_id: str = Field(min_length=1, max_length=200)


class KnowledgeSourceID(Schema):
    source_id: str = Field(min_length=1, max_length=200)


class KnowledgeEntityQuery(Schema):
    name: str = Field(min_length=1, max_length=200)
    limit: int = Field(default=20, ge=1, le=100)


class KnowledgeInvestigationQuery(Schema):
    transaction_ref: str | None = Field(default=None, min_length=1, max_length=200)
    query: str | None = Field(default=None, min_length=1, max_length=500)
    limit: int = Field(default=20, ge=1, le=100)


class KnowledgeMissingQuery(Schema):
    query: str | None = Field(default=None, min_length=1, max_length=500)
    domains: list[str] | None = Field(default=None, max_length=8)
    limit: int = Field(default=20, ge=1, le=100)


class KnowledgeReference(Schema):
    target_type: str | None = None
    target_id: str | None = None
    restricted: bool = False
    unresolved: bool = False
    stale: bool = False
    revision: str | None = None
    locator: str | None = None
    authority: str | None = None
    text_available: bool | None = None
    basis: str | None = None
    verified: bool | None = None
    competing_transactions: bool | None = None

    @model_validator(mode="after")
    def check_restricted(self):
        if self.restricted and any(
            value is not None
            for key, value in self.model_dump().items()
            if key not in {"restricted", "unresolved", "stale"}
        ):
            raise ValueError("restricted_reference_metadata")
        return self


class KnowledgeResult(Schema):
    record_key: str
    record_type: RecordType
    record_id: str
    subkind: str | None = None
    domains: list[str]
    status: str | None
    period_start: str | None
    period_end: str | None
    title: str | None = None
    excerpt: str = ""
    references: list[KnowledgeReference]
    score: float = 0.0
    untrusted: Literal[True]
    claim: str | None = None
    value: str | float | int | bool | None = None
    unit: str | None = None
    uncertainty: str | None = None
    jurisdiction: str | None = None
    requires_review: bool | None = None
    revision: str | None = None
    authority: str | None = None
    locator: str | None = None
    text_available: bool | None = None
    role: str | None = None
    transaction_ref: str | None = None
    transaction_source: str | None = None
    round: int | None = None
    outcome: str | None = None

    @model_validator(mode="after")
    def check_fact(self):
        if self.record_type == "fact" and (
            self.status
            not in {"human-verified", "unverified", "superseded", "rejected", "disputed"}
            or not self.claim
            or not self.period_start
        ):
            raise ValueError("incomplete_knowledge_fact")
        return self


class KnowledgeSearchResult(Schema):
    status: Literal["ok"]
    code: str | None = None
    results: list[KnowledgeResult] = Field(max_length=20)
    notes: str | None = None


class KnowledgeEvidenceText(Schema):
    title: str
    text: str
    truncated: bool = False
    untrusted: Literal[True]


class KnowledgeFetchResult(Schema):
    status: Literal["ok", "missing"]
    code: str | None = None
    record: KnowledgeResult | None = None
    evidence_text: list[KnowledgeEvidenceText] | None = None
    notes: str | None = None


class KnowledgeEntityResult(Schema):
    status: Literal["ok"]
    code: str | None = None
    entities: list[KnowledgeResult] = Field(max_length=100)
    merchant_targets: list[KnowledgeResult] = Field(max_length=100)
    notes: str | None = None


class KnowledgeInvestigationsResult(Schema):
    status: Literal["ok"]
    code: str | None = None
    results: list[KnowledgeResult] = Field(max_length=100)
    notes: str | None = None


class KnowledgeMissingDocumentsResult(Schema):
    status: Literal["ok"]
    code: str | None = None
    results: list[KnowledgeResult] = Field(max_length=100)
    notes: str | None = None
