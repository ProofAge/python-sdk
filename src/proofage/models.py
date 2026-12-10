"""Response models. Lenient on purpose: unknown fields are kept and unknown enum
values arrive as plain strings, so an additive API change never breaks parsing."""

from __future__ import annotations

from datetime import date, datetime
from enum import Enum
from typing import Annotated, Any, Literal, TypedDict

from pydantic import BaseModel, ConfigDict, Field


class ProofAgeModel(BaseModel):
    """Base of every response model; extra fields land in `model_extra`.

    A number sent where a string is documented is read as its string, so type drift
    between the API and its spec cannot break parsing (the consent version was
    documented as a string while the API sent an integer, until 2026-09-28).
    """

    model_config = ConfigDict(extra="allow", coerce_numbers_to_str=True)


class _ApiEnum(str, Enum):
    """A `str` enum that prints as its API value on every Python (what 3.11's `StrEnum` does)."""

    def __str__(self) -> str:
        return str(self.value)

    def __format__(self, format_spec: str) -> str:
        return format(str(self.value), format_spec)


class VerificationStatus(_ApiEnum):
    """The documented statuses. `documents_required` comes from the latest attempt."""

    CREATED = "created"
    STARTED = "started"
    SUBMITTED = "submitted"
    RESUBMISSION_REQUESTED = "resubmission_requested"
    APPROVED = "approved"
    DECLINED = "declined"
    ABANDONED = "abandoned"
    EXPIRED = "expired"
    REVIEW = "review"
    DOCUMENTS_REQUIRED = "documents_required"


class BlockFaceReasonCode(_ApiEnum):
    """Why a face is blocked; send one whenever a person made the decision."""

    PRESENTATION_ATTACK = "presentation_attack"
    FRAUDULENT_DOCUMENT = "fraudulent_document"
    SCAM_OR_ABUSE = "scam_or_abuse"
    UNDERAGE = "underage"
    OTHER = "other"


class ErasureReasonCode(_ApiEnum):
    """Why `verifications.erase_personal_data()` is asked for.

    `data_subject_request`: the verified person exercised their right to erasure.
    `customer_request`: you are erasing it on your own initiative, not the person's.
    `retention_policy`: your retention window elapsed.
    `test_data`: the session was a test or a synthetic run, not a real person.
    `other`: anything else; explain it in `reason`, which `other` requires.
    """

    DATA_SUBJECT_REQUEST = "data_subject_request"
    CUSTOMER_REQUEST = "customer_request"
    RETENTION_POLICY = "retention_policy"
    TEST_DATA = "test_data"
    OTHER = "other"


class VerificationOutcome(_ApiEnum):
    """The outcomes `verifications.set_test_outcome()` can set, in a test workspace only."""

    APPROVED = "approved"
    DECLINED = "declined"
    REVIEW = "review"
    RESUBMISSION_REQUESTED = "resubmission_requested"


Status = Annotated[VerificationStatus | str, Field(union_mode="left_to_right")]
"""A known status as the enum member, an unknown one as the raw string."""


class WorkspaceInfo(ProofAgeModel):
    id: str
    name: str
    flow_type: str
    mode: str
    age_mode: str | None
    age_threshold: int | None
    verification_type: str
    redirect_url: str | None
    webhook_url: str | None
    webhook_include_document_data: bool = True
    """Whether webhooks to `webhook_url` carry `document`, `fingerprint_signals` and
    `manual_moderation.performed_by`. When false, `data.updated` is not sent there either."""
    allow_expired_documents: bool
    allow_duplicate_accounts: bool


class ConsentInfo(ProofAgeModel):
    id: int
    version: int
    """The consent version number; informational (accept with `id` and `text_sha256`)."""
    text_sha256: str
    url: str


class DuplicateMatch(ProofAgeModel):
    verification_id: str | None
    external_id: str | None
    similarity_score: float | None
    verified_at: datetime | None


class DuplicateCheck(ProofAgeModel):
    checked: bool
    duplicate_count: int
    duplicates: list[DuplicateMatch]


class Erasure(ProofAgeModel):
    erased_at: datetime
    scope: str
    reason: str | None
    requested_via: str | None


class Reauth(ProofAgeModel):
    """The `reauth` block of a face re-verification, in the API response and in the webhook.

    Nothing of the reference verification's document is in it.
    """

    reference_verification_id: str | None
    """The earlier approved document verification the face was compared with; None once
    that verification is deleted."""
    reference_verified_at: datetime | None
    """When the reference verification was approved."""


class Verification(ProofAgeModel):
    id: str
    external_id: str | None
    external_metadata: dict[str, Any] | None
    redirect_url: str | None
    status: Status
    reason: str | None
    duplicate_check: DuplicateCheck
    erasure: Erasure | None
    consent_accepted_at: datetime | None
    created_at: datetime
    updated_at: datetime
    reauth: Reauth | None = None
    """Only on a face re-verification (created with `reference_verification_id`); None on every
    other verification."""


class CreatedVerification(Verification):
    url: str
    """The hosted session the person opens."""


class VerificationList(ProofAgeModel):
    """One page of `verifications.list()`, newest first."""

    data: list[Verification]
    next_cursor: str | None
    """Pass it as `cursor`, with the same filters, for the next page; None on the last page."""


class WebhookSubscription(ProofAgeModel):
    id: str
    url: str
    statuses: list[Status] | None
    """The decision statuses delivered; None means every one of them."""
    include_document_data: bool
    created_at: datetime


class WebhookSubscriptionList(ProofAgeModel):
    """`webhook_subscriptions.list()`: every subscription of the workspace, newest first."""

    data: list[WebhookSubscription]


class AcceptConsentResult(ProofAgeModel):
    consent_version_id: int
    consent_accepted_at: datetime


class DocumentResultType(_ApiEnum):
    """The document types a result reports.

    `other` is a readable document that is not an identity card, passport, driving licence
    or residence permit, such as a health insurance card.
    """

    PASSPORT = "passport"
    ID = "id"
    DRIVER_LICENSE = "driver_license"
    RESIDENCE_PERMIT = "residence_permit"
    OTHER = "other"


DocumentKind = Annotated[DocumentResultType | str, Field(union_mode="left_to_right")]
"""A known document type as the enum member, an unknown one as the raw string."""


class DocumentGender(_ApiEnum):
    """The sex a document states. `X` means the document states that the sex is unspecified."""

    F = "F"
    M = "M"
    X = "X"


DocumentSex = Annotated[DocumentGender | str, Field(union_mode="left_to_right")]
"""A known value as the enum member, an unknown one as the raw string."""


class OutcomeDocument(TypedDict, total=False):
    """The `document` of `verifications.set_test_outcome()`: values to use instead of made-up ones.

    Every key is optional, and a key left out stays made up by the server. Dates are
    `YYYY-MM-DD` strings; countries are ISO 3166-1 alpha-2. Age workspaces take only `type`,
    `issuing_country`, `issuing_subdivision`, `first_name`, `last_name`, `date_of_birth` and
    `document_number`.
    """

    type: (
        DocumentResultType
        | Literal["passport", "id", "driver_license", "residence_permit", "other"]
        | None
    )
    issuing_country: str | None
    issuing_subdivision: str | None
    first_name: str | None
    middle_name: str | None
    last_name: str | None
    date_of_birth: str | None
    gender: DocumentGender | Literal["F", "M", "X"] | None
    nationality: str | None
    place_of_birth: str | None
    address: str | None
    document_number: str | None
    issue_date: str | None
    expiry_date: str | None


class DocumentFields(ProofAgeModel):
    """Identity (KYC) workspaces receive all eleven fields; age workspaces only the first four
    listed here as required. The seven KYC-only keys are absent there, so they default to None."""

    first_name: str | None
    last_name: str | None
    date_of_birth: date | None
    document_number: str | None
    middle_name: str | None = None
    gender: DocumentSex | None = None
    nationality: str | None = None
    """ISO 3166-1 alpha-2 (`XK` for Kosovo); can differ from `issuing_country`."""
    place_of_birth: str | None = None
    """The printed text, not normalised."""
    address: str | None = None
    """The printed text as read: trimmed, not parsed, and possibly several lines."""
    issue_date: date | None = None
    expiry_date: date | None = None
    """A month or year of expiry is reported as the last day of that period."""


class Document(ProofAgeModel):
    fields: DocumentFields
    type: DocumentKind | None = None
    issuing_country: str | None = None
    """ISO 3166-1 alpha-2 (`XK` for Kosovo)."""
    issuing_subdivision: str | None = None
    """The state or province of issuance as a bare code (`FL` with `US`), or None; filled today
    for US driving licences and ID cards, and None when `issuing_country` is."""


class MediaItem(ProofAgeModel):
    id: str
    type: str
    url: str | None
    """Null once the media is purged or past retention."""


class DocumentMeta(ProofAgeModel):
    attempt_id: str | None


class VerificationDocument(ProofAgeModel):
    document: Document
    media: list[MediaItem]
    meta: DocumentMeta


class AgeThreshold(ProofAgeModel):
    minimum: int | None
    passed: bool | None
    confidence: float | None


class Gender(ProofAgeModel):
    value: int | None
    """0 female, 1 male."""
    confidence: float | None


class AgeEstimation(ProofAgeModel):
    verification_id: str
    attempt_id: str | None
    age_threshold: AgeThreshold
    gender: Gender | None


class PerformedBy(ProofAgeModel):
    id: int
    name: str | None
    email: str | None
    role: str | None


class ManualModeration(ProofAgeModel):
    action: str
    reason: str
    source: str
    performed_by: PerformedBy | None = None
    """Who moderated. Absent from a webhook subscription's deliveries unless it was created with
    `include_document_data=True`, and from the workspace webhook when the workspace's
    `webhook_include_document_data` is false."""
    source_status: str | None = None
    source_reason: str | None = None


class DuplicateOf(ProofAgeModel):
    verification_id: str
    external_id: str | None


class WebhookEventType(_ApiEnum):
    """What a webhook reports: a status change, or a correction of the document fields."""

    STATUS_UPDATED = "status.updated"
    DATA_UPDATED = "data.updated"


EventType = Annotated[WebhookEventType | str, Field(union_mode="left_to_right")]
"""A known event as the enum member, an unknown one as the raw string."""


class WebhookEvent(ProofAgeModel):
    """A verified webhook. `delivery_id` comes from `X-ProofAge-Webhook-Delivery-Id`:
    the same on every automatic retry of one delivery, so de-duplicate on it."""

    verification_id: str
    event: EventType | None = None
    """`status.updated` or `data.updated`. None means `status.updated`: a retry of a delivery
    created before the field existed carries no `event`. Read it before `status`."""
    status: Status
    """On `data.updated`, the current status, which a correction never changes."""
    external_id: str | None
    external_metadata: dict[str, Any] | None
    reason: str | None
    timestamp: datetime
    document: Document | None = None
    """The object `verifications.document()` returns, without media, on every decision webhook.
    None on a body sent before it existed; the seven KYC-only keys are absent on age workspaces.
    On `data.updated` it holds the corrected values."""
    reauth: Reauth | None = None
    """Only on a face re-verification: which verification it re-checked and how alike the faces
    were. Its `document` fields are all None and it has no `fingerprint_signals`. Webhook
    subscriptions never receive a re-verification; the workspace webhook URL does."""
    changed_fields: list[str] | None = None
    """Only on `data.updated`: names of the document fields the correction changed, no values."""
    duplicate_detected: bool = False
    duplicate_count: int | None = None
    duplicate_of: DuplicateOf | None = None
    fingerprint_signals: dict[str, Any] | None = None
    manual_moderation: ManualModeration | None = None
    delivery_id: str | None = None
