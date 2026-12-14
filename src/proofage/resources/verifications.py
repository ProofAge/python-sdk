"""The `/verifications` endpoints."""

from __future__ import annotations

import builtins
import os
import tempfile
from collections.abc import AsyncIterator, Iterator, Sequence
from contextlib import asynccontextmanager, contextmanager, suppress
from pathlib import Path
from typing import TYPE_CHECKING, Any, BinaryIO

import anyio
import httpx

from .._transport import resolve_idempotency_key
from ..errors import ProofAgeError, TransportError
from ..models import (
    AcceptConsentResult,
    AgeEstimation,
    BlockFaceReasonCode,
    CreatedVerification,
    ErasureReasonCode,
    OutcomeDocument,
    Verification,
    VerificationDocument,
    VerificationList,
    VerificationOutcome,
    VerificationStatus,
)
from ._payloads import (
    compact,
    path_segment,
    read_upload,
    read_upload_async,
    run_blocking,
    status_filter,
    upload_fields,
    verification_path,
    warn_widget_fields,
)

if TYPE_CHECKING:
    from .._async_client import AsyncProofAge
    from .._client import ProofAge


def _media_path(verification_id: str, media_id: str) -> str:
    return verification_path(verification_id, f"/media/{path_segment(media_id, 'media_id')}")


def _temporary_sibling(target: Path) -> tuple[int, str]:
    return tempfile.mkstemp(dir=target.parent, prefix=f".{target.name}.", suffix=".part")


def _open_part(target: Path) -> tuple[BinaryIO, str]:
    """The open temporary file next to `target`: created and opened in one step, so a
    cancellation can never leave a bare descriptor behind."""
    descriptor, temporary = _temporary_sibling(target)
    try:
        return os.fdopen(descriptor, "wb"), temporary
    except BaseException:
        os.close(descriptor)
        raise


_STREAM_ERRORS = (httpx.TransportError, httpx.DecodingError)
"""What reading a download body can raise: a transport failure, or a body that cannot be decoded.
Both surface as `TransportError` with the httpx error as `__cause__`."""


def _next_cursor(seen: set[str], cursor: str) -> str:
    """The cursor for the next page; a cursor this walk already used would loop for ever."""
    if cursor in seen:
        raise ProofAgeError(
            "The API returned a next_cursor this listing already followed; stopping instead of "
            "looping for ever"
        )
    seen.add(cursor)
    return cursor


class Verifications:
    """Verification sessions: create one, read its outcome, act on it."""

    def __init__(self, client: ProofAge) -> None:
        self._client = client

    def create(
        self,
        *,
        callback_url: str | None = None,
        external_id: str | None = None,
        external_metadata: dict[str, Any] | None = None,
        metadata: dict[str, Any] | None = None,
        reference_verification_id: str | None = None,
        fingerprint: str | None = None,
        page_url: str | None = None,
        idempotency_key: str | None = None,
    ) -> CreatedVerification:
        """`POST /verifications`. Send the person to the returned `url`.

        The call carries an `Idempotency-Key` (yours in `idempotency_key`, else a new UUID v4),
        the same on every retry, so a retried create never makes a second session. Within 24
        hours the same key and request return the first response; the same key with a different
        request raises `ProofAgeError` `IDEMPOTENCY_KEY_REUSED` (409).

        `reference_verification_id` makes the session a face re-verification: the id of an
        approved, document-based verification of the same workspace. The person takes a selfie
        only, it is compared with the face of that verification and decided on the spot. It is
        not billed, it is taken in the hosted page, and the response and webhooks carry a
        `reauth` block. A refusal raises: `NotFoundError` `REFERENCE_VERIFICATION_NOT_FOUND`,
        `ValidationError` `REFERENCE_NOT_APPROVED`, `REFERENCE_NOT_SUPPORTED` or
        `REFERENCE_UNAVAILABLE`, `RateLimitError` `REAUTH_RATE_LIMITED`.

        `fingerprint` and `page_url` are deprecated: the ProofAge widget sends them.
        """
        warn_widget_fields("create", {"fingerprint": fingerprint, "page_url": page_url})
        payload = compact(
            {
                "callback_url": callback_url,
                "external_id": external_id,
                "external_metadata": external_metadata,
                "metadata": metadata,
                "reference_verification_id": reference_verification_id,
                "fingerprint": fingerprint,
                "page_url": page_url,
            }
        )
        return self._client._post_model(
            "verifications",
            payload,
            CreatedVerification,
            idempotency_key=resolve_idempotency_key(idempotency_key),
        )

    def get(self, verification_id: str) -> Verification:
        """`GET /verifications/{id}`."""
        return self._client._get_model(verification_path(verification_id), Verification)

    def list(
        self,
        *,
        status: VerificationStatus | str | Sequence[VerificationStatus | str] | None = None,
        external_id: str | None = None,
        limit: int | None = None,
        cursor: str | None = None,
    ) -> VerificationList:
        """`GET /verifications`: one page of the workspace's verifications, newest first.

        `status` is one status, a list of them or a comma-separated string. `limit` is 1 to 100
        (the API's default is 20). For the next page pass the page's `next_cursor` as `cursor`
        with the same filters; it is None on the last page.
        """
        query = {
            "status": status_filter(status),
            "external_id": external_id,
            "limit": limit,
            "cursor": cursor,
        }
        return self._client._get_model("verifications", VerificationList, query)

    def iterate(
        self,
        *,
        status: VerificationStatus | str | Sequence[VerificationStatus | str] | None = None,
        external_id: str | None = None,
        limit: int | None = None,
        cursor: str | None = None,
    ) -> Iterator[Verification]:
        """Every verification that matches, newest first, across pages.

        Takes the filters of `list()`; `limit` is the page size, not a total, so stop with
        `break` or `itertools.islice`. A page is fetched only when the loop asks for an item past
        the current one, `cursor` starts after that page, and an API error raises from the
        iterator after the items before it were yielded.
        """
        seen: set[str] = {cursor} if cursor is not None else set()
        while True:
            page = self.list(status=status, external_id=external_id, limit=limit, cursor=cursor)
            yield from page.data
            if page.next_cursor is None:
                return
            cursor = _next_cursor(seen, page.next_cursor)

    def accept_consent(
        self,
        verification_id: str,
        *,
        consent_version_id: int,
        text_sha256: str,
        device: dict[str, Any] | None = None,
        in_app_browser: str | None = None,
        camera_permission: str | None = None,
        camera_policy_allowed: bool | None = None,
        in_iframe: bool | None = None,
        referrer: str | None = None,
    ) -> AcceptConsentResult:
        """`POST /verifications/{id}/consent`. Custom capture flows only.

        Everything after `text_sha256` is deprecated: the ProofAge widget sends it.
        """
        warn_widget_fields(
            "accept_consent",
            {
                "device": device,
                "in_app_browser": in_app_browser,
                "camera_permission": camera_permission,
                "camera_policy_allowed": camera_policy_allowed,
                "in_iframe": in_iframe,
                "referrer": referrer,
            },
        )
        payload = compact(
            {
                "consent_version_id": consent_version_id,
                "text_sha256": text_sha256,
                "device": device,
                "in_app_browser": in_app_browser,
                "camera_permission": camera_permission,
                "camera_policy_allowed": camera_policy_allowed,
                "in_iframe": in_iframe,
                "referrer": referrer,
            }
        )
        return self._client._post_model(
            verification_path(verification_id, "/consent"), payload, AcceptConsentResult
        )

    def submit(self, verification_id: str) -> None:
        """`POST /verifications/{id}/submit`. Custom capture flows only."""
        self._client._post_empty(verification_path(verification_id, "/submit"))

    def document(self, verification_id: str) -> VerificationDocument:
        """`GET /verifications/{id}/document`: extracted fields and media ids."""
        return self._client._get_model(
            verification_path(verification_id, "/document"), VerificationDocument
        )

    def estimation(self, verification_id: str) -> AgeEstimation:
        """`GET /verifications/{id}/estimation`."""
        return self._client._get_model(
            verification_path(verification_id, "/estimation"), AgeEstimation
        )

    def block_face(
        self,
        verification_id: str,
        *,
        reason_code: BlockFaceReasonCode | str | None = None,
        reason: str | None = None,
    ) -> None:
        """`POST /verifications/{id}/blocked-face`. Irreversible for the person."""
        payload = compact({"reason_code": reason_code, "reason": reason})
        self._client._post_empty(verification_path(verification_id, "/blocked-face"), payload)

    def erase_personal_data(
        self,
        verification_id: str,
        *,
        reason_code: ErasureReasonCode | str,
        reason: str | None = None,
    ) -> Verification:
        """`DELETE /verifications/{id}/personal-data`. Irreversible.

        Erases the verification's images, recordings, document fields, analysis results and
        device data; the status, reason, dates and the fact of the erasure stay, and no webhook is
        sent. Returns the verification, as `get()` does, with its `erasure` block. Only
        `approved`, `declined`, `abandoned` and `expired` verifications can be erased; a repeat
        call on an erased one returns it again. `reason` (at most 1000 characters) is required
        when `reason_code` is `other`.

        A 409 (`VERIFICATION_PROCESSING`, `ERASURE_IN_PROGRESS`) or a 503 (`ERASURE_FAILED`,
        nothing erased) is not retried: call again after about 3 seconds. Only a 429 is retried.
        """
        payload = compact({"reason_code": reason_code, "reason": reason})
        return self._client._delete_model(
            verification_path(verification_id, "/personal-data"), payload, Verification
        )

    def set_test_outcome(
        self,
        verification_id: str,
        *,
        status: VerificationOutcome | str,
        reason: str | None = None,
        document: OutcomeDocument | None = None,
    ) -> Verification:
        """`POST /verifications/{id}/test-outcome`. Test workspaces only.

        Finishes the verification with `status` (`approved`, `declined`, `review` or
        `resubmission_requested`) without a person, sending the decision webhooks as a real
        outcome would. `reason` is a note kept with a `resubmission_requested` outcome, not the
        decision reason code. Not retried on a 5xx: read the verification before trying again.

        `document` chooses values of the test document; the ones left out are made up. It is
        not allowed with `review` or in a check that reads no document.
        """
        payload = compact({"status": status, "reason": reason, "document": document})
        return self._client._post_model(
            verification_path(verification_id, "/test-outcome"), payload, Verification
        )

    def upload_media(
        self,
        verification_id: str,
        *,
        file: bytes | bytearray | os.PathLike[str] | BinaryIO,
        type: str,
        side: str | None = None,
        document: str | None = None,
        filename: str | None = None,
        fingerprint: str | None = None,
        head_turn_step: int | None = None,
        capture_resolution: str | dict[str, Any] | None = None,
        device_info: str | dict[str, Any] | None = None,
        liveness_telemetry: str | builtins.list[Any] | None = None,
    ) -> None:
        """`POST /verifications/{id}/media` (multipart). Custom capture flows only.

        `type="liveness_selfie"` and the arguments after `filename` are deprecated: the ProofAge
        widget sends them. Upload a person's selfie as `type="selfie"`.
        """
        warn_widget_fields(
            "upload_media",
            {
                "type='liveness_selfie'": True if type == "liveness_selfie" else None,
                "fingerprint": fingerprint,
                "head_turn_step": head_turn_step,
                "capture_resolution": capture_resolution,
                "device_info": device_info,
                "liveness_telemetry": liveness_telemetry,
            },
        )
        fields = upload_fields(
            type=type,
            side=side,
            document=document,
            fingerprint=fingerprint,
            head_turn_step=head_turn_step,
            capture_resolution=capture_resolution,
            device_info=device_info,
            liveness_telemetry=liveness_telemetry,
        )
        content, name = read_upload(file, filename)
        self._client._post_multipart(
            verification_path(verification_id, "/media"), fields, filename=name, content=content
        )

    @contextmanager
    def download_media(self, verification_id: str, media_id: str) -> Iterator[Iterator[bytes]]:
        """`GET /verifications/{id}/media/{media}` as a byte stream.

        Take `media_id` from `document().media`; a media whose `url` is None is gone.
        An HTTP status is never retried (a queue's backoff should own that wait); a
        transport failure is retried `download_retry_attempts` times, before the first byte.
        """
        with self._client._stream_media(_media_path(verification_id, media_id)) as response:

            def chunks() -> Iterator[bytes]:
                try:
                    yield from response.iter_bytes()
                except _STREAM_ERRORS as exc:
                    raise TransportError(f"Download interrupted: {exc}") from exc

            yield chunks()

    def download_media_to(
        self, verification_id: str, media_id: str, path: str | os.PathLike[str]
    ) -> Path:
        """Stream a media file to `path`; a failure never leaves a partial file there."""
        target = Path(path)
        with self.download_media(verification_id, media_id) as chunks:
            descriptor, temporary = _temporary_sibling(target)
            try:
                with os.fdopen(descriptor, "wb") as handle:
                    for chunk in chunks:
                        handle.write(chunk)
                os.replace(temporary, target)
            except BaseException:
                with suppress(FileNotFoundError):
                    os.unlink(temporary)
                raise
        return target


class AsyncVerifications:
    """Verification sessions: create one, read its outcome, act on it."""

    def __init__(self, client: AsyncProofAge) -> None:
        self._client = client

    async def create(
        self,
        *,
        callback_url: str | None = None,
        external_id: str | None = None,
        external_metadata: dict[str, Any] | None = None,
        metadata: dict[str, Any] | None = None,
        reference_verification_id: str | None = None,
        fingerprint: str | None = None,
        page_url: str | None = None,
        idempotency_key: str | None = None,
    ) -> CreatedVerification:
        """`POST /verifications`. Send the person to the returned `url`.

        The call carries an `Idempotency-Key` (yours in `idempotency_key`, else a new UUID v4),
        the same on every retry, so a retried create never makes a second session. Within 24
        hours the same key and request return the first response; the same key with a different
        request raises `ProofAgeError` `IDEMPOTENCY_KEY_REUSED` (409).

        `reference_verification_id` makes the session a face re-verification: the id of an
        approved, document-based verification of the same workspace. The person takes a selfie
        only, it is compared with the face of that verification and decided on the spot. It is
        not billed, it is taken in the hosted page, and the response and webhooks carry a
        `reauth` block. A refusal raises: `NotFoundError` `REFERENCE_VERIFICATION_NOT_FOUND`,
        `ValidationError` `REFERENCE_NOT_APPROVED`, `REFERENCE_NOT_SUPPORTED` or
        `REFERENCE_UNAVAILABLE`, `RateLimitError` `REAUTH_RATE_LIMITED`.

        `fingerprint` and `page_url` are deprecated: the ProofAge widget sends them.
        """
        warn_widget_fields("create", {"fingerprint": fingerprint, "page_url": page_url})
        payload = compact(
            {
                "callback_url": callback_url,
                "external_id": external_id,
                "external_metadata": external_metadata,
                "metadata": metadata,
                "reference_verification_id": reference_verification_id,
                "fingerprint": fingerprint,
                "page_url": page_url,
            }
        )
        return await self._client._post_model(
            "verifications",
            payload,
            CreatedVerification,
            idempotency_key=resolve_idempotency_key(idempotency_key),
        )

    async def get(self, verification_id: str) -> Verification:
        """`GET /verifications/{id}`."""
        return await self._client._get_model(verification_path(verification_id), Verification)

    async def list(
        self,
        *,
        status: VerificationStatus | str | Sequence[VerificationStatus | str] | None = None,
        external_id: str | None = None,
        limit: int | None = None,
        cursor: str | None = None,
    ) -> VerificationList:
        """`GET /verifications`: one page of the workspace's verifications, newest first.

        `status` is one status, a list of them or a comma-separated string. `limit` is 1 to 100
        (the API's default is 20). For the next page pass the page's `next_cursor` as `cursor`
        with the same filters; it is None on the last page.
        """
        query = {
            "status": status_filter(status),
            "external_id": external_id,
            "limit": limit,
            "cursor": cursor,
        }
        return await self._client._get_model("verifications", VerificationList, query)

    async def iterate(
        self,
        *,
        status: VerificationStatus | str | Sequence[VerificationStatus | str] | None = None,
        external_id: str | None = None,
        limit: int | None = None,
        cursor: str | None = None,
    ) -> AsyncIterator[Verification]:
        """Every verification that matches, across pages: use `async for` (see the sync twin)."""
        seen: set[str] = {cursor} if cursor is not None else set()
        while True:
            page = await self.list(
                status=status, external_id=external_id, limit=limit, cursor=cursor
            )
            for verification in page.data:
                yield verification
            if page.next_cursor is None:
                return
            cursor = _next_cursor(seen, page.next_cursor)

    async def accept_consent(
        self,
        verification_id: str,
        *,
        consent_version_id: int,
        text_sha256: str,
        device: dict[str, Any] | None = None,
        in_app_browser: str | None = None,
        camera_permission: str | None = None,
        camera_policy_allowed: bool | None = None,
        in_iframe: bool | None = None,
        referrer: str | None = None,
    ) -> AcceptConsentResult:
        """`POST /verifications/{id}/consent`. Custom capture flows only.

        Everything after `text_sha256` is deprecated: the ProofAge widget sends it.
        """
        warn_widget_fields(
            "accept_consent",
            {
                "device": device,
                "in_app_browser": in_app_browser,
                "camera_permission": camera_permission,
                "camera_policy_allowed": camera_policy_allowed,
                "in_iframe": in_iframe,
                "referrer": referrer,
            },
        )
        payload = compact(
            {
                "consent_version_id": consent_version_id,
                "text_sha256": text_sha256,
                "device": device,
                "in_app_browser": in_app_browser,
                "camera_permission": camera_permission,
                "camera_policy_allowed": camera_policy_allowed,
                "in_iframe": in_iframe,
                "referrer": referrer,
            }
        )
        return await self._client._post_model(
            verification_path(verification_id, "/consent"), payload, AcceptConsentResult
        )

    async def submit(self, verification_id: str) -> None:
        """`POST /verifications/{id}/submit`. Custom capture flows only."""
        await self._client._post_empty(verification_path(verification_id, "/submit"))

    async def document(self, verification_id: str) -> VerificationDocument:
        """`GET /verifications/{id}/document`: extracted fields and media ids."""
        return await self._client._get_model(
            verification_path(verification_id, "/document"), VerificationDocument
        )

    async def estimation(self, verification_id: str) -> AgeEstimation:
        """`GET /verifications/{id}/estimation`."""
        return await self._client._get_model(
            verification_path(verification_id, "/estimation"), AgeEstimation
        )

    async def block_face(
        self,
        verification_id: str,
        *,
        reason_code: BlockFaceReasonCode | str | None = None,
        reason: str | None = None,
    ) -> None:
        """`POST /verifications/{id}/blocked-face`. Irreversible for the person."""
        payload = compact({"reason_code": reason_code, "reason": reason})
        await self._client._post_empty(verification_path(verification_id, "/blocked-face"), payload)

    async def erase_personal_data(
        self,
        verification_id: str,
        *,
        reason_code: ErasureReasonCode | str,
        reason: str | None = None,
    ) -> Verification:
        """`DELETE /verifications/{id}/personal-data`. Irreversible (see the sync twin)."""
        payload = compact({"reason_code": reason_code, "reason": reason})
        return await self._client._delete_model(
            verification_path(verification_id, "/personal-data"), payload, Verification
        )

    async def set_test_outcome(
        self,
        verification_id: str,
        *,
        status: VerificationOutcome | str,
        reason: str | None = None,
        document: OutcomeDocument | None = None,
    ) -> Verification:
        """`POST /verifications/{id}/test-outcome`. Test workspaces only.

        Finishes the verification with `status` (`approved`, `declined`, `review` or
        `resubmission_requested`) without a person, sending the decision webhooks as a real
        outcome would. `reason` is a note kept with a `resubmission_requested` outcome, not the
        decision reason code. Not retried on a 5xx: read the verification before trying again.

        `document` chooses values of the test document; the ones left out are made up. It is
        not allowed with `review` or in a check that reads no document.
        """
        payload = compact({"status": status, "reason": reason, "document": document})
        return await self._client._post_model(
            verification_path(verification_id, "/test-outcome"), payload, Verification
        )

    async def upload_media(
        self,
        verification_id: str,
        *,
        file: bytes | bytearray | os.PathLike[str] | BinaryIO,
        type: str,
        side: str | None = None,
        document: str | None = None,
        filename: str | None = None,
        fingerprint: str | None = None,
        head_turn_step: int | None = None,
        capture_resolution: str | dict[str, Any] | None = None,
        device_info: str | dict[str, Any] | None = None,
        liveness_telemetry: str | builtins.list[Any] | None = None,
    ) -> None:
        """`POST /verifications/{id}/media` (multipart). Custom capture flows only.

        The file is read before the request, in the calling thread.
        `type="liveness_selfie"` and the arguments after `filename` are deprecated: the ProofAge
        widget sends them. Upload a person's selfie as `type="selfie"`.
        """
        warn_widget_fields(
            "upload_media",
            {
                "type='liveness_selfie'": True if type == "liveness_selfie" else None,
                "fingerprint": fingerprint,
                "head_turn_step": head_turn_step,
                "capture_resolution": capture_resolution,
                "device_info": device_info,
                "liveness_telemetry": liveness_telemetry,
            },
        )
        fields = upload_fields(
            type=type,
            side=side,
            document=document,
            fingerprint=fingerprint,
            head_turn_step=head_turn_step,
            capture_resolution=capture_resolution,
            device_info=device_info,
            liveness_telemetry=liveness_telemetry,
        )
        content, name = await read_upload_async(file, filename)
        await self._client._post_multipart(
            verification_path(verification_id, "/media"), fields, filename=name, content=content
        )

    @asynccontextmanager
    async def download_media(
        self, verification_id: str, media_id: str
    ) -> AsyncIterator[AsyncIterator[bytes]]:
        """`GET /verifications/{id}/media/{media}` as an async byte stream (see the sync twin)."""
        async with self._client._stream_media(_media_path(verification_id, media_id)) as response:

            async def chunks() -> AsyncIterator[bytes]:
                try:
                    async for chunk in response.aiter_bytes():
                        yield chunk
                except _STREAM_ERRORS as exc:
                    raise TransportError(f"Download interrupted: {exc}") from exc

            yield chunks()

    async def download_media_to(
        self, verification_id: str, media_id: str, path: str | os.PathLike[str]
    ) -> Path:
        """Stream a media file to `path`; a failure never leaves a partial file there."""
        target = Path(path)
        async with self.download_media(verification_id, media_id) as chunks:
            handle, temporary = await run_blocking(_open_part, target)
            try:
                async for chunk in chunks:
                    await run_blocking(handle.write, chunk)
                with anyio.CancelScope(shield=True):
                    await run_blocking(handle.close)
                    await run_blocking(os.replace, temporary, target)
            except BaseException:
                # Closed here, not awaited: inside a cancelled scope an await raises at once.
                handle.close()
                with suppress(FileNotFoundError):
                    os.unlink(temporary)
                raise
        return target
