"""Python client for the ProofAge age and identity verification API."""

from __future__ import annotations

from ._async_client import AsyncProofAge
from ._client import ProofAge
from ._facts import (
    FILTERABLE_STATUSES,
    SUBSCRIBABLE_STATUSES,
    Reason,
    ReasonOutcome,
    ReasonScope,
    VerificationStatus,
    is_approved,
    is_final,
    needs_resubmission,
)
from ._version import __version__
from .errors import (
    AuthenticationError,
    BadRequestError,
    ConfigurationError,
    ConflictError,
    NotFoundError,
    PaymentRequiredError,
    PermissionDeniedError,
    ProofAgeError,
    RateLimitError,
    ServerError,
    TransportError,
    ValidationError,
    WebhookVerificationError,
)
from .models import (
    BlockFaceReasonCode,
    DocumentGender,
    DocumentResultType,
    ErasureReasonCode,
    OutcomeDocument,
    VerificationOutcome,
    WebhookEvent,
    WebhookEventType,
)
from .webhooks import verify_webhook, verify_webhook_signature

__all__ = [
    "FILTERABLE_STATUSES",
    "SUBSCRIBABLE_STATUSES",
    "AsyncProofAge",
    "AuthenticationError",
    "BadRequestError",
    "BlockFaceReasonCode",
    "ConfigurationError",
    "ConflictError",
    "DocumentGender",
    "DocumentResultType",
    "ErasureReasonCode",
    "NotFoundError",
    "OutcomeDocument",
    "PaymentRequiredError",
    "PermissionDeniedError",
    "ProofAge",
    "ProofAgeError",
    "RateLimitError",
    "Reason",
    "ReasonOutcome",
    "ReasonScope",
    "ServerError",
    "TransportError",
    "ValidationError",
    "VerificationOutcome",
    "VerificationStatus",
    "WebhookEvent",
    "WebhookEventType",
    "WebhookVerificationError",
    "__version__",
    "is_approved",
    "is_final",
    "needs_resubmission",
    "verify_webhook",
    "verify_webhook_signature",
]
