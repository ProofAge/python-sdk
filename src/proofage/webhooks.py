"""Verifying the webhooks ProofAge sends to your `callback_url` / workspace webhook URL."""

from __future__ import annotations

import hmac
import json
import math
import os
import time
from collections.abc import Mapping
from typing import Any

from pydantic import ValidationError as PydanticValidationError

from ._signing import webhook_signature
from ._transport import describe_validation_error
from .errors import WebhookVerificationError
from .models import WebhookEvent

DEFAULT_TOLERANCE = 300
DEFAULT_MAX_BODY_BYTES = 1024 * 1024
"""`verify_webhook` and the framework integrations refuse a larger body before any hashing."""
CANONICAL_FALLBACK_MAX_BYTES = 128 * 1024
"""A larger body is checked against its raw bytes only: the re-encoding fallback decodes input
that is not authenticated yet."""


def _fail(code: str, message: str, status: int = 401) -> WebhookVerificationError:
    return WebhookVerificationError(code, message, status)


def payload_too_large() -> WebhookVerificationError:
    """The error for a body over the limit: `PAYLOAD_TOO_LARGE`, answered with 413."""
    return _fail("PAYLOAD_TOO_LARGE", "The webhook body is too large", 413)


def _same(a: str, b: str) -> bool:
    try:
        return hmac.compare_digest(a.encode("utf-8"), b.encode("utf-8"))
    except UnicodeEncodeError:
        return False


def _resolve_tolerance(tolerance: float | None) -> float:
    """Seconds either side of now. `None` reads `PROOFAGE_WEBHOOK_TOLERANCE`, then 300. A value
    that is not a finite non-negative number (NaN, negative, a bool) falls back to 300, so a bad
    setting can never switch the timestamp check off; only an explicit `inf` argument means no limit
    (an `inf` in the environment is ignored)."""
    if tolerance is None:
        raw = os.environ.get("PROOFAGE_WEBHOOK_TOLERANCE")
        if not raw:
            return DEFAULT_TOLERANCE
        try:
            tolerance = float(raw)
        except ValueError:
            raise _fail(
                "CONFIGURATION_ERROR",
                f"PROOFAGE_WEBHOOK_TOLERANCE must be a number of seconds, got {raw!r}",
                500,
            ) from None
        if math.isinf(tolerance):
            # "No limit" is only ever an explicit argument, never an environment typo.
            return DEFAULT_TOLERANCE
    elif not isinstance(tolerance, (int, float)):
        raise _fail("CONFIGURATION_ERROR", "tolerance must be a number of seconds", 500)
    if isinstance(tolerance, bool) or math.isnan(tolerance) or tolerance < 0:
        return DEFAULT_TOLERANCE
    return tolerance


def verify_webhook_signature(
    raw_body: bytes | str,
    headers: Mapping[str, str],
    *,
    api_key: str | None = None,
    secret_key: str | None = None,
    tolerance: float | None = None,
    now: float | None = None,
) -> None:
    """Check the three headers, the workspace, the timestamp and the HMAC; raise on any failure.

    Pass the body exactly as received. Keys and tolerance fall back to
    `PROOFAGE_API_KEY`, `PROOFAGE_SECRET_KEY` and `PROOFAGE_WEBHOOK_TOLERANCE`.
    """
    lowered: dict[str, Any] = {}
    repeated: set[str] = set()
    for name, value in headers.items():
        folded = str(name).lower()
        if folded in lowered:
            repeated.add(folded)
        lowered[folded] = value
    signature = lowered.get("x-hmac-signature")
    timestamp_raw = lowered.get("x-timestamp")
    auth_client = lowered.get("x-auth-client")

    if signature is None or signature == "":
        raise _fail("MISSING_SIGNATURE", "X-HMAC-Signature header is required")
    if timestamp_raw is None or timestamp_raw == "":
        raise _fail("MISSING_TIMESTAMP", "X-Timestamp header is required")
    if auth_client is None or auth_client == "":
        raise _fail("MISSING_AUTH_CLIENT", "X-Auth-Client header is required")
    if "x-hmac-signature" in repeated or not isinstance(signature, str):
        # Sent twice, or handed over as a list/bytes by a framework: never guess which one counts.
        raise _fail("INVALID_SIGNATURE", "X-HMAC-Signature header must be a single string")
    if "x-timestamp" in repeated or not isinstance(timestamp_raw, str):
        raise _fail("MISSING_TIMESTAMP", "X-Timestamp header is invalid")
    if "x-auth-client" in repeated or not isinstance(auth_client, str):
        raise _fail("INVALID_AUTH_CLIENT", "X-Auth-Client header is invalid")

    key = api_key or os.environ.get("PROOFAGE_API_KEY")
    secret = secret_key or os.environ.get("PROOFAGE_SECRET_KEY")
    if not key or not secret:
        raise _fail(
            "CONFIGURATION_ERROR",
            "Webhook verification needs the api key and secret key "
            "(pass them or set PROOFAGE_API_KEY / PROOFAGE_SECRET_KEY)",
            500,
        )
    if not _same(auth_client, key):
        raise _fail("INVALID_AUTH_CLIENT", "X-Auth-Client header is invalid")

    try:
        timestamp = int(timestamp_raw.strip())
    except ValueError:
        raise _fail("MISSING_TIMESTAMP", "X-Timestamp header is invalid") from None

    tolerance = _resolve_tolerance(tolerance)
    current = time.time() if now is None else now
    if abs(int(current) - timestamp) > tolerance:
        raise _fail("TIMESTAMP_TOO_OLD", "Timestamp is outside allowed tolerance")

    body = raw_body.encode("utf-8") if isinstance(raw_body, str) else raw_body
    if _same(signature, webhook_signature(secret, timestamp, body)):
        return

    canonical: bytes | None = None
    if len(body) <= CANONICAL_FALLBACK_MAX_BYTES:
        try:
            canonical = json.dumps(
                json.loads(body), ensure_ascii=False, separators=(",", ":")
            ).encode("utf-8")
        except (ValueError, RecursionError):
            # Not JSON, or nested deeper than the interpreter recurses: no re-encoding to try.
            canonical = None
    if (
        canonical is not None
        and canonical != body
        and _same(signature, webhook_signature(secret, timestamp, canonical))
    ):
        return

    raise _fail(
        "INVALID_SIGNATURE",
        "HMAC signature is invalid. Pass the raw request body exactly as received, "
        "not a re-serialised copy of its JSON",
    )


def verify_webhook(
    raw_body: bytes | str,
    headers: Mapping[str, str],
    *,
    api_key: str | None = None,
    secret_key: str | None = None,
    tolerance: float | None = None,
    now: float | None = None,
    max_body_bytes: int = DEFAULT_MAX_BODY_BYTES,
) -> WebhookEvent:
    """Verify a webhook and return it as a `WebhookEvent` (see `verify_webhook_signature`).

    A body over `max_body_bytes` (default 1 MiB) is refused first, as `PAYLOAD_TOO_LARGE` (413),
    before any hashing.
    """
    if len(raw_body.encode("utf-8") if isinstance(raw_body, str) else raw_body) > max_body_bytes:
        raise payload_too_large()
    verify_webhook_signature(
        raw_body, headers, api_key=api_key, secret_key=secret_key, tolerance=tolerance, now=now
    )
    try:
        event = WebhookEvent.model_validate_json(raw_body)
    except PydanticValidationError as exc:
        raise _fail(
            "INVALID_PAYLOAD",
            f"Signed body is not a ProofAge webhook event: {describe_validation_error(exc)}",
            400,
        ) from exc
    lowered = {key.lower(): value for key, value in headers.items()}
    delivery_id = lowered.get("x-proofage-webhook-delivery-id")
    return event.model_copy(update={"delivery_id": delivery_id}) if delivery_id else event
