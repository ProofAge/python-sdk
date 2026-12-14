# Changelog

All notable changes to this project are documented here. The project follows
[Semantic Versioning](https://semver.org/); while the version is 0.x, a minor
release may change the API and a patch release never does.

## 0.18.0 — 2026-12-14

- **Added:** `Reason`, `ReasonOutcome`, `ReasonScope` and `Reason.lookup()`: every published reason
  code with its outcome and scope, generated from the API spec.
- **Added:** the functions `is_final`, `is_approved` and `needs_resubmission`, which take a
  `VerificationStatus` or any string (an unknown status is `False`); `FILTERABLE_STATUSES`,
  `SUBSCRIBABLE_STATUSES`.
- **Added:** `verifications.iterate()` on both clients.
- **Added:** `proofage.testing.sign_webhook()` builds a signed webhook for tests.
- **Added:** `retry_after_cap=` (or `PROOFAGE_RETRY_AFTER_CAP`) sets the longest `Retry-After` the
  client waits for (60 s as before). With `0` a `Retry-After` above 0 is raised at once, a 429
  without `Retry-After` still backs off, and `Retry-After: 0` is retried.
- **Added:** `BadRequestError` (400) and `ConflictError` (409). Both extend `ProofAgeError`, so
  existing handlers keep working; a handler that tested `type(error) is ProofAgeError` for a 400
  or a 409 must change.
- **Changed:** `WebhookVerificationError` extends `ProofAgeError`. An `except ProofAgeError` around
  `verify_webhook` now catches it: put `except WebhookVerificationError` first.
- **Changed:** `WebhookEvent.event` is `status.updated` when the body has no `event`; it is no
  longer `None`. `WebhookEvent.model_dump_json()` now emits `"event":"status.updated"` for a
  body that had no `event`.
- **Changed:** `reason` on `Verification` and `WebhookEvent` is a `Reason` member for a published
  code and a plain string otherwise. A member still equals its string, hashes like it and
  serialises the same (`==`, dict keys, `json.dumps`, f-strings and `model_dump(mode="json")` are
  unchanged), but `repr()` shows the member, `type(x) is str` is false for a published code, and
  `model_dump()` in Python mode returns the member instead of a `str`.
- **Changed:** a 429 without `Retry-After` is retried with backoff on every method (it already
  was), and `REAUTH_RATE_LIMITED` is raised at once with `retry_after` `None`, also when the response
  carries a `Retry-After`.
- **Changed:** the bundled `openapi.json` is refreshed; the SDK implements ProofAge SDK standard v1.

## 0.17.0 — 2026-12-11

- **Added:** `set_test_outcome(..., document=)` chooses values of the test document (name, date of
  birth, document type and so on) in a test workspace; the keys left out stay made up. Typed by
  `proofage.OutcomeDocument`.
- **Changed:** the bundled `openapi.json` is refreshed.

## 0.16.0 — 2026-12-07

- **Security:** `verify_webhook` and the FastAPI, Flask and Django integrations refuse a body over
  1 MiB (`max_body_bytes=`) as `PAYLOAD_TOO_LARGE` (413) before any hashing; the integrations check
  the declared `Content-Length` before reading the body, and FastAPI stops reading a chunked body at
  the limit.
- **Security:** the fallback that re-encodes the body's JSON when the raw body does not verify now
  runs only for bodies up to 128 KiB. It decoded unauthenticated input of any size, so anyone
  holding the API key could make every request cost a full JSON decode.
- **Fixed:** a deeply nested JSON body (`[[[[…]]]]`) no longer raises `RecursionError` from the
  fallback, which answered 500; it is `INVALID_SIGNATURE` (401).

## 0.15.0 — 2026-12-06

- **Fixed:** after a `fork()` (gunicorn `--preload`, uWSGI, Celery prefork, `multiprocessing`) a
  client the SDK owns builds a new HTTP client in the child. Before, parent and child shared one
  keep-alive socket and could read each other's responses. A client built around your own
  `http_client` is refused in the child with `ConfigurationError`: create it after the fork. On
  macOS the rebuilt client does not read proxy settings.
- **Fixed:** an `AsyncProofAge` reused across `asyncio.run()` calls (Lambda, Celery, Django
  `async_to_sync`) no longer raises `Event loop is closed`: an owned client rebuilds itself on a new
  loop; a supplied `httpx.AsyncClient` used on a second loop raises `ConfigurationError`. One
  client per event loop.
- **Fixed:** retries sleep with `anyio`, so they work under trio.
- **Fixed:** `ProofAge()` under Pyodide / Cloudflare Python Workers raises a `ConfigurationError`
  that says to use `AsyncProofAge`, instead of an `AttributeError`.
- **Fixed:** `PROOFAGE_WEBHOOK_TOLERANCE` that is not a number raises `WebhookVerificationError`
  `CONFIGURATION_ERROR`; NaN, negative or (from the environment) infinite values fall back to 300
  seconds, so the timestamp check is never switched off by accident (an explicit `tolerance=inf`
  still means no limit). A signature header that is not a string, or is repeated, is
  `INVALID_SIGNATURE`.
- **Changed:** the async client reads and writes files (`upload_media(file=<path>)`,
  `download_media_to`) in a worker thread, not on the event loop.
- **Changed:** `httpx>=0.23.1` (installs next to python-telegram-bot 20.x), `anyio>=3.1`, and
  per-Python Pydantic floors, because older ones have no wheels: 2.9 on Python 3.13, 2.12 on 3.14,
  2.14 on 3.15. Python 3.15 is supported. README: Pydantic v2 is required, plus new "Where it
  runs" and "Serverless" sections. The Flask decorator documents that it takes sync views only.
- **Tested:** CI installs only the built wheel in Alpine (3.10, 3.15), Linux arm64, Windows, macOS,
  free-threaded 3.14t, the AWS Lambda image and Pyodide, and runs the golden vectors, signed sync
  and async requests against a server that re-checks each signature, and the fork, event-loop and
  trio regressions.

## 0.14.0 — 2026-11-21

- **Added:** every signed request now carries `X-Timestamp` (Unix seconds) and the signature covers
  `{timestamp}.{canonical request}`. The timestamp and the signature are computed again on every
  attempt, so a retry is never rejected as a replay (`REPLAYED_REQUEST`). Workspaces that require a
  timestamp (`TIMESTAMP_REQUIRED`) now work; `TIMESTAMP_OUT_OF_RANGE` means the machine's clock is
  more than 5 minutes off.
- **Added:** a POST or DELETE answered `401 REPLAYED_REQUEST` (two byte-identical requests signed in
  the same second share a signature) is resent once after the next whole second, re-signed with a
  new `X-Timestamp` and with the same `Idempotency-Key`. It is not counted in `retry_attempts` and
  applies even where the normal rules do not retry; a second `REPLAYED_REQUEST` raises
  `AuthenticationError`. GET is unaffected.
- **Added:** clock-skew recovery. On `401 TIMESTAMP_OUT_OF_RANGE` with a parseable `Date` header the
  client keeps an offset (server `Date` minus local clock) for all later timestamps and resends the
  request once, with the same `Idempotency-Key`, outside `retry_attempts`. Without `Date`, or on a
  second one, `AuthenticationError` is raised. Media downloads get the same one-shot correction.
- **Changed:** before any re-attempt of a POST or DELETE (a retry, the replay resend or the skew
  resend) the client waits until the clock is in a later whole second than the previous attempt's
  `X-Timestamp`, so a retried 5xx or 429 is not refused as `REPLAYED_REQUEST`.
- **Added:** `Idempotency-Key` on `verifications.create()` and `webhook_subscriptions.create()`,
  sync and async. The SDK sends a new UUID v4 per call and keeps it across its own retries; pass
  `idempotency_key=` to use your own (1 to 255 printable ASCII characters, else `ConfigurationError`).
  Within 24 hours the same key and request return the first response; the same key with a different
  request raises `ProofAgeError` `IDEMPOTENCY_KEY_REUSED` (409).
- **Changed:** a create call, because it carries a key, is now retried like a GET (408, 429, 5xx and
  any transport failure) and waits out `409 IDEMPOTENCY_KEY_IN_PROGRESS` using `Retry-After`. Every
  other POST and DELETE keeps its retry rules, and the attempt counts and delays are unchanged.
- **Changed:** the bundled `openapi.json` is synced with the docs; `tests/fixtures/hmac-vectors.json`
  gains the `timestamped` vectors.

## 0.13.0 — 2026-11-18

- **Added:** `WorkspaceInfo.webhook_include_document_data` (defaults to `True` when the server does
  not send it). When it is `False`, webhooks to `webhook_url` carry no `document`,
  `fingerprint_signals` or `manual_moderation.performed_by`, and no `data.updated` is sent there.
- **Changed:** the bundled `openapi.json` is synced with the docs.

## 0.12.0 — 2026-11-14

- **Removed (breaking in 0.x, a minor release):** `Reauth.similarity`. The `reauth` block of a face
  re-verification, in `Verification` and in `WebhookEvent`, holds `reference_verification_id` and
  `reference_verified_at` only; trust the decision (`status`, and `reason` `reference.face.mismatch`
  when declined). There is no replacement field, and a test re-verification has no illustrative score
  either. Remove any read of `reauth.similarity`.
- **Changed:** the bundled `openapi.json` is synced with the docs.

## 0.11.0 — 2026-11-14

- **Added:** face re-verification. `client.verifications.create(reference_verification_id=...)` takes
  the id of an approved, document-based verification of the same workspace; the person takes a selfie
  only, it is compared 1:1 with that verification's face and decided automatically, and it is not
  billed. `Verification.reauth` and `WebhookEvent.reauth` (a new `Reauth` model: `reference_verification_id`,
  `reference_verified_at`, `similarity`) are set on re-verifications and `None` otherwise. The
  refusals (`REFERENCE_VERIFICATION_NOT_FOUND`, `REFERENCE_NOT_APPROVED`, `REFERENCE_NOT_SUPPORTED`,
  `REFERENCE_UNAVAILABLE`, `REAUTH_RATE_LIMITED`, and `REAUTH_HOSTED_ONLY` on the headless capture
  calls) are documented in the README and `AGENTS.md`.
- **Changed:** the bundled `openapi.json` is synced with the re-verification fields.

## 0.10.0 — 2026-11-06

- **Added:** `client.verifications.erase_personal_data(verification_id, reason_code=, reason=)`
  → `Verification`, for `DELETE /v1/verifications/{id}/personal-data`: irreversibly erases the
  images, recordings, document fields, analysis results and device data of an `approved`,
  `declined`, `abandoned` or `expired` verification and returns it with its `erasure` block. A
  repeat call returns it again. `reason_code` takes the new `ErasureReasonCode` enum
  (`data_subject_request`, `customer_request`, `retention_policy`, `test_data`, `other`; `other`
  needs a `reason`). Like every DELETE it is retried only on 429: a `409`
  (`VERIFICATION_PROCESSING`, `ERASURE_IN_PROGRESS`) raises `ProofAgeError` and a `503`
  (`ERASURE_FAILED`, nothing erased) raises `ServerError` at once; call again after about 3 seconds.
- **Changed:** the bundled `openapi.json` is synced with the erasure endpoint.

## 0.9.1 — 2026-11-02

- **Changed:** the package metadata (`Homepage`, author e-mail) and the README link to
  `proofage.net`. No code changes.

## 0.9.0 — 2026-10-09

- **Changed:** the default `base_url` is `https://api.proofage.net`, where ProofAge moved on
  9 October 2026. `https://api.proofage.xyz` keeps answering the same API with the same keys and
  signatures, so a client that pins `base_url` (or `PROOFAGE_BASE_URL`) to it keeps working. No
  other behaviour changes.
- **Changed:** the bundled `openapi.json` is synced from `https://docs.proofage.net/openapi.json`,
  which `scripts/sync_spec.py` now reads by default; the only differences are the hostnames.

## 0.8.0 — 2026-10-09

- **Added:** `client.verifications.list(status=, external_id=, limit=, cursor=)` → `VerificationList`
  (`data`, `next_cursor`): the workspace's verifications, newest first, a page at a time. `status`
  takes one status, a list or a comma-separated string. The query string is built, signed and sent
  in the form the API normalises (keys sorted, RFC 3986).
- **Added:** `client.webhook_subscriptions.create(url=, statuses=, include_document_data=)`,
  `list()` and `delete(subscription_id)`, for REST hooks such as Zapier. DELETE follows the POST
  retry rules: never retried on a 5xx.
- **Added:** `client.verifications.set_test_outcome(verification_id, status=, reason=)` and the
  `VerificationOutcome` enum: finish a verification in a test workspace without a person.
- **Fixed:** `ManualModeration.performed_by` is optional. A webhook subscription created without
  `include_document_data` receives `manual_moderation` without it, which `verify_webhook` rejected
  as `INVALID_PAYLOAD`.

## 0.7.0 — 2026-10-08

- **Added:** `WebhookEvent.event` (`WebhookEventType.STATUS_UPDATED` or `DATA_UPDATED`, an unknown
  value as a plain string) and `WebhookEvent.changed_fields`. `data.updated` is sent when a tenant
  corrects document fields the reader got wrong: `status` is the current one, unchanged, `document`
  holds the corrected values and `changed_fields` names what changed. Both default to `None`, so a
  body without `event` (a retry of an older delivery, which means `status.updated`) still parses.
  Read `event` before `status`; the examples and `AGENTS.md` do.

## 0.6.0 — 2026-10-02

- **Added:** `Document.issuing_subdivision`, the state or province of issuance as a bare code
  (`FL` with `US`), or `None`; filled today for US driving licences and ID cards. It defaults to
  `None`, so an older body still parses, and it also arrives on `WebhookEvent.document`.

## 0.5.0 — 2026-10-01

- **Added:** `DocumentFields.address` on identity (KYC) workspaces: the printed text as read,
  trimmed, `None` when empty, not parsed and possibly several lines. It defaults to `None`, so an
  age-workspace body (where the key is absent) still parses. `DocumentGender.X` now means the
  document states that the sex is unspecified.
- **Added:** `WebhookEvent.document`, the `Document` model `verifications.document()` returns, on
  every decision webhook (no media). It defaults to `None`, so a body sent before it existed, or one
  from a retry after erasure, still parses; the FastAPI, Django and Flask integrations hand it on.

## 0.4.0 — 2026-09-30

- **Added:** `verifications.document()` returns `document.type` and `document.issuing_country` on
  every workspace, and on identity (KYC) workspaces six more `DocumentFields`: `middle_name`,
  `gender`, `nationality`, `place_of_birth`, `issue_date` and `expiry_date`. All default to `None`,
  so an older API body and an age-workspace body (where the six keys are absent) still parse.
  `type` and `gender` are open enums (`DocumentResultType`, `DocumentGender`): an unknown value
  arrives as a plain string.

## 0.3.1 — 2026-09-29

- **Deprecated:** the keyword arguments only the ProofAge widget sends: `fingerprint` and `page_url`
  on `create()`, the browser fields of `accept_consent()` (`device`, `in_app_browser`,
  `camera_permission`, `camera_policy_allowed`, `in_iframe`, `referrer`), and the capture fields and
  `type="liveness_selfie"` of `upload_media()`. They are not part of the public API; the API still
  accepts them, so they keep working and now raise `DeprecationWarning`. They will be removed in a
  future minor release. `AGENTS.md` documents only the public contract.
- **Changed:** the bundled `openapi.json` is synced from the published docs, and
  `scripts/sync_spec.py` reads `https://docs.proofage.xyz/openapi.json` by default.

## 0.3.0 — 2026-09-28

- **Added:** webhook integrations as extras: `proofage[fastapi]`, `proofage[django]` and
  `proofage[flask]` (`proofage.integrations.*`). Each verifies the request and hands the handler a
  typed `WebhookEvent`; a failed verification is answered 401, 400 or 500 before your code runs.
- **Added:** runnable examples in `examples/`: an aiogram Telegram bot, a FastAPI app and Django
  views.

## 0.2.0 — 2026-09-28

- **Changed:** `ConsentInfo.version` is an `int`, the type the API has always sent. 0.1.0
  typed it `str` after the API's own documentation, and turned the number into a string.

## 0.1.0 — 2026-09-28

First release.

- `ProofAge` and `AsyncProofAge` clients for every `/v1` endpoint.
- Pydantic v2 response models; unknown fields and statuses never break parsing.
- Typed errors for the API's four error body shapes.
- Retries that never repeat a POST the server may already have acted on.
- Webhook verification (`verify_webhook`, `verify_webhook_signature`).
- `X-ProofAge-Sdk` and User-Agent identification on every request.
- Supports Python 3.10–3.14.
