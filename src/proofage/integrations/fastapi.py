"""FastAPI / Starlette: a dependency that hands the handler a verified `WebhookEvent`.

```python
from proofage.integrations.fastapi import ProofAgeWebhook

@app.post("/webhooks/proofage")
async def proofage_webhook(event: ProofAgeWebhook): ...
```

A failed verification answers 401 (400 for a signed body that is not an event, 413 for a body over
`max_body_bytes`, default 1 MiB, 500 when the keys are not configured) with
`{"detail": {"code": ..., "message": ...}}`.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Annotated

from ..errors import WebhookVerificationError
from ..models import WebhookEvent
from ..webhooks import DEFAULT_MAX_BODY_BYTES, payload_too_large, verify_webhook
from ._common import declared_too_large, error_body, missing_extra, report_failure

try:
    from fastapi import Depends, HTTPException, Request
except ImportError as exc:
    raise missing_extra("proofage.integrations.fastapi", "fastapi") from exc

__all__ = ["ProofAgeWebhook", "webhook_dependency"]


def webhook_dependency(
    *,
    api_key: str | None = None,
    secret_key: str | None = None,
    tolerance: int | None = None,
    max_body_bytes: int = DEFAULT_MAX_BODY_BYTES,
) -> Callable[[Request], Awaitable[WebhookEvent]]:
    """A dependency verifying the request with explicit keys (default: the environment).

    The body is read no further than `max_body_bytes`; a larger one is 413 `PAYLOAD_TOO_LARGE`.
    """

    async def verified_event(request: Request) -> WebhookEvent:
        try:
            return verify_webhook(
                await _read_body(request, max_body_bytes),
                request.headers,
                api_key=api_key,
                secret_key=secret_key,
                tolerance=tolerance,
                max_body_bytes=max_body_bytes,
            )
        except WebhookVerificationError as error:
            report_failure(error)
            raise HTTPException(
                status_code=error.http_status, detail=error_body(error)["error"]
            ) from error

    return verified_event


async def _read_body(request: Request, limit: int) -> bytes:
    """The body, read no further than the first chunk past `limit` (then 413)."""
    if declared_too_large(request.headers.get("content-length"), limit):
        raise payload_too_large()
    chunks: list[bytes] = []
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > limit:
            raise payload_too_large()
        chunks.append(chunk)
    body = b"".join(chunks)
    # Starlette's own cache, so a later `await request.body()` in the handler still works.
    request._body = body
    return body


ProofAgeWebhook = Annotated[WebhookEvent, Depends(webhook_dependency())]
"""A handler parameter annotated with this receives the verified event; keys come from
`PROOFAGE_API_KEY` and `PROOFAGE_SECRET_KEY`. For explicit keys use `webhook_dependency(...)`."""
