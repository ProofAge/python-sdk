"""Helpers for testing your own webhook handler without ProofAge."""

from __future__ import annotations

import json
import time
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from ._signing import webhook_signature


@dataclass(frozen=True)
class SignedWebhook:
    """A webhook request as ProofAge would send it: the raw `body` and its `headers`."""

    body: bytes
    headers: dict[str, str]


def sign_webhook(
    payload: Mapping[str, Any],
    *,
    api_key: str,
    secret_key: str,
    timestamp: int | None = None,
    delivery_id: str | None = None,
) -> SignedWebhook:
    """Build a signed webhook request from a payload, to feed your handler in a test.

    The body is the payload as compact JSON in UTF-8 (the form the API sends), and the signature
    is over exactly those bytes, so `verify_webhook(signed.body, signed.headers, ...)` accepts it.
    `timestamp` defaults to now (Unix seconds) and `delivery_id` to a new UUID.
    """
    body = json.dumps(dict(payload), ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    signed_at = int(time.time()) if timestamp is None else timestamp
    return SignedWebhook(
        body=body,
        headers={
            "X-HMAC-Signature": webhook_signature(secret_key, signed_at, body),
            "X-Timestamp": str(signed_at),
            "X-Auth-Client": api_key,
            "X-ProofAge-Webhook-Delivery-Id": delivery_id or str(uuid.uuid4()),
        },
    )
