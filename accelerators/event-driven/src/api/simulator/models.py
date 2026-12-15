"""Request models for the simulated system of record and operator console."""

from typing import Annotated, Literal

from pydantic import AliasChoices, BaseModel, ConfigDict, Field

from rules import DEFAULT_CONFIG, WIRE

# Records with no line of business fall in the pack's first mode bucket.
DEFAULT_LOB = next(iter(DEFAULT_CONFIG["modes"]))
# Identifier-shaped values that the console renders; keeps agent-written markup out of the record.
Kind = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{0,63}$")]


class PolicyIn(BaseModel):
    """Reference entity: policy, service-catalog entry, loan product, provider contract, and so on."""

    model_config = ConfigDict(extra="allow")
    id: str
    holder: str
    lob: str = DEFAULT_LOB
    effective: str
    expires: str
    status: str = "active"
    lapsed_on: str | None = None


class EvidenceDocIn(BaseModel):
    """A document for a pack's EVIDENCE manifest: metadata and extracted fields, not the file itself (Phase 1)."""

    doc_type: Kind
    doc_id: str | None = Field(default=None, pattern=r"^DOC-[A-Z0-9-]{1,40}$")
    content_type: str | None = Field(default=None, pattern=r"^[a-z]+/[a-z0-9.+-]{1,60}$")
    pages: int | None = Field(default=None, ge=1, le=10000)
    analyzer: str | None = Field(default=None, pattern=r"^[a-z0-9][a-z0-9._-]{0,63}$")
    ref: str | None = Field(default=None, max_length=512)
    sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    fields: dict = {}


class ClaimIn(BaseModel):
    lob: str = DEFAULT_LOB
    policy_id: str = Field(validation_alias=AliasChoices("policy_id", WIRE["reference_id_field"]))
    claimant: dict = Field(validation_alias=AliasChoices("claimant", WIRE["submitter_field"]))
    loss: dict = Field(validation_alias=AliasChoices("loss", WIRE["details_field"]))
    evidence: list[EvidenceDocIn] = []
    scenario: str | None = None
    history_only: bool = False
    synthetic: bool = False
    demo_batch_id: str | None = Field(default=None, pattern=r"^[0-9a-f]{32}$")


class RouteIn(BaseModel):
    route: str
    rationale: list[str] = []
    confidence: float | None = None
    approval_id: str | None = None


class TicketIn(BaseModel):
    route: str
    priority: Literal["P1", "P2", "P3", "P4"] = "P3"
    brief: dict


class ApprovalReqIn(BaseModel):
    kind: Kind
    proposed_route: str
    rationale: list[str] = []
    brief: dict | None = None


class ResolveIn(BaseModel):
    rationale: list[str] = []


class DecisionIn(BaseModel):
    record: dict


class ModelThrottleIn(BaseModel):
    retry_after_seconds: float | None = Field(default=None, ge=0)


class AgentEventIn(BaseModel):
    kind: Kind
    detail: dict = {}


class ApprovalDecisionIn(BaseModel):
    decision: str
    route: str | None = None
    note: str | None = None
    simulated: bool = False


class FeedbackIn(BaseModel):
    rating: str
    final_route: str | None = None
    note: str | None = None


class QaIn(BaseModel):
    verdict: str
    note: str | None = None
    simulated: bool = False


class CloseIn(BaseModel):
    outcome: str = Field("closed", min_length=1, max_length=64)
    amount: float | None = None
    note: str | None = Field(None, max_length=2000)


class FollowUpIn(BaseModel):
    round: int
    minutes: int
    missing: list[str] = []
    message: str
    max_requests: int | None = None
    reminder: dict = {}


class DocumentsIn(BaseModel):
    """Submitter-supplied items. Legacy detail fields need a record waiting on more information; `documents`
    (packs with an EVIDENCE manifest) can arrive while the record is open."""

    loss_date: str | None = None
    description: str | None = None
    photos: int | None = None
    estimate_amount: float | None = None
    documents: list[EvidenceDocIn] = []


class SpansIn(BaseModel):
    spans: list[dict]
