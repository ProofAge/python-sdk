"""The asynchronous client: the same surface as `ProofAge`, awaited."""

from __future__ import annotations

import os
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from contextlib import asynccontextmanager
from types import TracebackType
from typing import Any

import anyio
import anyio.lowlevel
import httpx

from ._config import resolve_config
from ._runtime import forked_client_options
from ._transport import (
    DOWNLOAD_ACCEPT,
    NEW_SECOND_MARGIN,
    NEW_SECOND_MAX_WAITS,
    STREAM_ERRORS,
    M,
    PreparedRequest,
    api_path,
    decode_success,
    error_for_response,
    is_replayed_request,
    is_retryable_exception,
    is_retryable_status,
    is_signed_once,
    is_timestamp_out_of_range,
    parse_http_date,
    parse_model,
    parse_retry_after,
    prepare_json,
    prepare_multipart,
    retry_delay,
    within_retry_after_cap,
)
from .errors import ConfigurationError, TransportError
from .resources.verifications import AsyncVerifications
from .resources.webhook_subscriptions import AsyncWebhookSubscriptions
from .resources.workspace import AsyncWorkspace

_FORKED_MESSAGE = (
    "This client was given its own httpx client, which shares its connections with the process "
    "that forked this one: create the client (or at least the httpx client) after the fork, or "
    "leave out http_client= so the SDK can rebuild it"
)


def _current_loop() -> object | None:
    """Identifies the running event loop (asyncio loop, trio token), or None outside one."""
    try:
        return anyio.lowlevel.current_token()
    except Exception:
        return None


class AsyncProofAge:
    """Asynchronous ProofAge client. Use it with `async with` or call `aclose()`."""

    def __init__(
        self,
        *,
        api_key: str | None = None,
        secret_key: str | None = None,
        base_url: str | None = None,
        version: str | None = None,
        timeout: float | None = None,
        retry_attempts: int | None = None,
        retry_delay: float | None = None,
        download_retry_attempts: int | None = None,
        retry_after_cap: float | None = None,
        sdk_tokens: Sequence[str] = (),
        user_agent: str | None = None,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self._config = resolve_config(
            api_key=api_key,
            secret_key=secret_key,
            base_url=base_url,
            version=version,
            timeout=timeout,
            retry_attempts=retry_attempts,
            retry_delay=retry_delay,
            download_retry_attempts=download_retry_attempts,
            retry_after_cap=retry_after_cap,
            sdk_tokens=sdk_tokens,
            user_agent=user_agent,
            client_headers=http_client.headers if http_client is not None else None,
        )
        self._owns_http = http_client is None
        self._http = http_client or httpx.AsyncClient(timeout=self._config.timeout)
        self._pid = os.getpid()
        self._loop: object | None = None
        self._abandoned: list[httpx.AsyncClient] = []
        self._clock: Callable[[], float] = time.time
        self._clock_offset = 0.0
        self._sleep: Callable[[float], Awaitable[None]] = anyio.sleep
        self.workspace = AsyncWorkspace(self)
        self.verifications = AsyncVerifications(self)
        self.webhook_subscriptions = AsyncWebhookSubscriptions(self)

    def __repr__(self) -> str:
        return f"AsyncProofAge({self._config!r})"

    async def aclose(self) -> None:
        """Close the HTTP client, unless it was passed in by the caller."""
        # A client left behind by a fork or a finished event loop cannot be closed from here.
        if self._owns_http and os.getpid() == self._pid and not self._on_another_loop():
            await self._http.aclose()

    def _on_another_loop(self) -> bool:
        return self._loop is not None and _current_loop() != self._loop

    def _http_client(self) -> httpx.AsyncClient:
        """The client to send with: one `httpx.AsyncClient` belongs to one event loop and one
        process. A client the SDK owns is rebuilt when the loop changed (`asyncio.run()` called
        again, Lambda, Celery, Django `async_to_sync`) or the process forked; one the caller
        supplied cannot be, so using it on a second loop raises `ConfigurationError`. The old
        connections are abandoned, not closed: their loop is gone or is not ours to call."""
        loop = _current_loop()
        forked = os.getpid() != self._pid
        moved = self._loop is not None and loop != self._loop
        if self._owns_http:
            if forked or moved:
                if forked:
                    # Kept alive: the sockets are shared with the parent, so closing them from
                    # here (or letting the garbage collector do it) must not touch the parent's.
                    self._abandoned.append(self._http)
                self._http = httpx.AsyncClient(
                    timeout=self._config.timeout, **(forked_client_options() if forked else {})
                )
                self._pid = os.getpid()
        elif forked:
            raise ConfigurationError(_FORKED_MESSAGE)
        elif moved:
            raise ConfigurationError(
                "This AsyncProofAge was given its own httpx.AsyncClient, which belongs to the "
                "event loop it first ran on, and it is now used on another one: use one client "
                "per event loop, or leave out http_client= so the SDK can rebuild it"
            )
        self._loop = loop
        return self._http

    async def __aenter__(self) -> AsyncProofAge:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        await self.aclose()

    async def _get(self, endpoint: str, query: Mapping[str, Any] | None = None) -> Any:
        prepared = prepare_json(self._config, "GET", endpoint, query=query)
        return await self._send(prepared, expect_body=True)

    async def _post(
        self, endpoint: str, payload: Mapping[str, Any], *, idempotency_key: str | None = None
    ) -> Any:
        prepared = prepare_json(
            self._config, "POST", endpoint, payload, idempotency_key=idempotency_key
        )
        return await self._send(prepared, expect_body=True)

    async def _get_model(
        self, endpoint: str, model: type[M], query: Mapping[str, Any] | None = None
    ) -> M:
        data = await self._get(endpoint, query)
        return parse_model(model, data, f"GET {api_path(self._config, endpoint)}")

    async def _post_model(
        self,
        endpoint: str,
        payload: Mapping[str, Any],
        model: type[M],
        *,
        idempotency_key: str | None = None,
    ) -> M:
        data = await self._post(endpoint, payload, idempotency_key=idempotency_key)
        return parse_model(model, data, f"POST {api_path(self._config, endpoint)}")

    async def _post_empty(self, endpoint: str, payload: Mapping[str, Any] | None = None) -> None:
        prepared = prepare_json(self._config, "POST", endpoint, payload)
        await self._send(prepared, expect_body=False)

    async def _delete(self, endpoint: str) -> None:
        await self._send(prepare_json(self._config, "DELETE", endpoint), expect_body=False)

    async def _delete_model(self, endpoint: str, payload: Mapping[str, Any], model: type[M]) -> M:
        prepared = prepare_json(self._config, "DELETE", endpoint, payload)
        data = await self._send(prepared, expect_body=True)
        return parse_model(model, data, f"DELETE {api_path(self._config, endpoint)}")

    async def _post_multipart(
        self, endpoint: str, fields: Mapping[str, Any], *, filename: str, content: bytes
    ) -> None:
        prepared = prepare_multipart(
            self._config, "POST", endpoint, fields, filename=filename, content=content
        )
        await self._send(prepared, expect_body=False)

    def _now(self) -> float:
        """Unix time as the server sees it: the local clock plus the skew learned from `Date`."""
        return self._clock() + self._clock_offset

    async def _await_new_second(self, previous: int) -> None:
        """Wait until the clock is in another whole second than `previous`, the second the last
        attempt was signed in: a retry of a non-GET in the same second would repeat its
        signature. Loops because a sleep can wake early."""
        for _ in range(NEW_SECOND_MAX_WAITS):
            now = self._now()
            if int(now) != previous:
                return
            await self._sleep(previous + 1 - now + NEW_SECOND_MARGIN)

    async def _send(self, prepared: PreparedRequest, *, expect_body: bool) -> Any:
        attempts = self._config.retry_attempts
        attempt = 0
        replay_resent = False
        skew_resent = False
        previous: int | None = None
        while attempt < attempts:
            last = attempt == attempts - 1
            if previous is not None and is_signed_once(prepared.method):
                await self._await_new_second(previous)
            signed_at = self._now()
            previous = int(signed_at)
            try:
                response = await self._http_client().request(
                    prepared.method,
                    prepared.url,
                    headers=prepared.signed_headers(self._config.secret_key, signed_at),
                    content=prepared.content,
                    data=prepared.data,
                    files=prepared.files,
                    timeout=self._config.timeout,
                )
            except STREAM_ERRORS as exc:
                if not last and is_retryable_exception(
                    prepared.method, exc, keyed=prepared.idempotency_key is not None
                ):
                    await self._sleep(retry_delay(self._config, attempt, None, None))
                    attempt += 1
                    continue
                raise TransportError(f"{prepared.method} {prepared.url} failed: {exc}") from exc

            if response.is_success:
                return decode_success(
                    response.status_code,
                    response.text,
                    prepared.url,
                    response.headers.get("content-type"),
                    expect_body=expect_body,
                )
            if not replay_resent and is_replayed_request(
                prepared.method, response.status_code, response.text
            ):
                # Not counted against retry_attempts, and sent even when the retry policy would
                # not retry: the middleware refused it before anything ran. The next attempt
                # waits for a new second like any other.
                replay_resent = True
                continue
            if not skew_resent and is_timestamp_out_of_range(response.status_code, response.text):
                server_time = parse_http_date(response.headers.get("date"))
                if server_time is not None:
                    # This host's clock is off: learn the skew once, keep it for the client's
                    # later requests, and resend this one, outside retry_attempts.
                    skew_resent = True
                    self._clock_offset = server_time - self._clock()
                    continue
            retry_after = parse_retry_after(response.headers.get("retry-after"), self._now())
            if (
                not last
                and is_retryable_status(
                    prepared.method,
                    response.status_code,
                    keyed=prepared.idempotency_key is not None,
                    text=response.text,
                )
                and within_retry_after_cap(
                    self._config, response.status_code, retry_after, response.text
                )
            ):
                await self._sleep(
                    retry_delay(self._config, attempt, response.status_code, retry_after)
                )
                attempt += 1
                continue
            raise error_for_response(response.status_code, response.text, retry_after)
        raise AssertionError("unreachable: the loop returns or raises")

    @asynccontextmanager
    async def _stream_media(self, endpoint: str) -> AsyncIterator[httpx.Response]:
        prepared = prepare_json(self._config, "GET", endpoint, accept=DOWNLOAD_ACCEPT)
        attempts = self._config.download_retry_attempts
        attempt = 0
        skew_resent = False
        while attempt < attempts:
            http = self._http_client()
            request = http.build_request(
                "GET",
                prepared.url,
                headers=prepared.signed_headers(self._config.secret_key, self._now()),
                timeout=self._config.timeout,
            )
            try:
                response = await http.send(request, stream=True)
            except httpx.TransportError as exc:
                if attempt < attempts - 1:
                    await self._sleep(retry_delay(self._config, attempt, None, None))
                    attempt += 1
                    continue
                raise TransportError(f"GET {prepared.url} failed: {exc}") from exc
            try:
                if not response.is_success:
                    try:
                        await response.aread()
                    except STREAM_ERRORS as exc:
                        raise TransportError(
                            f"GET {prepared.url} failed while reading the response: {exc}"
                        ) from exc
                    server_time = parse_http_date(response.headers.get("date"))
                    if (
                        not skew_resent
                        and server_time is not None
                        and is_timestamp_out_of_range(response.status_code, response.text)
                    ):
                        # Learn the clock skew once and resend, outside the download attempts.
                        skew_resent = True
                        self._clock_offset = server_time - self._clock()
                        continue
                    raise error_for_response(
                        response.status_code,
                        response.text,
                        parse_retry_after(response.headers.get("retry-after"), self._now()),
                    )
                yield response
            finally:
                await response.aclose()
            return
