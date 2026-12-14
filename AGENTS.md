# ProofAge Python SDK — API contract for agents

This package wraps the ProofAge v1 HTTP API. Methods live on `client.workspace`,
`client.verifications` and `client.webhook_subscriptions`; `AsyncProofAge` has the same methods,
awaited. Responses are Pydantic
models from `proofage.models`, and they are lenient: a field the SDK does not know yet is kept in
`model.model_extra`, and a status the SDK does not know yet arrives as a plain `str` instead of a
`VerificationStatus` member (compare with `==`, not `is`). `model.model_dump(mode="json")` gives a
plain dict. A machine-readable spec ships next to this file as `openapi.json` (authoritative for
endpoints and request bodies; where it does not describe a response, the shapes below are
authoritative).

All requests send `X-API-Key` and `X-HMAC-Signature`. Request bodies use **snake_case** to match
the API. A single object is never wrapped in `data`; the two list endpoints answer
`{ data: [...] }` (plus `next_cursor` on `GET /verifications`), and their models keep that shape.

## Configuration

Argument → environment variable → default. The environment variables use the **Laravel/PHP
SDK's units**, so one `.env` serves both; constructor arguments are seconds as floats.

| Argument | Environment | Default | Notes |
|---|---|---|---|
| `api_key` | `PROOFAGE_API_KEY` | required | Workspace API key |
| `secret_key` | `PROOFAGE_SECRET_KEY` | required | Used only to sign; never sent, never in `repr` |
| `base_url` | `PROOFAGE_BASE_URL` | `https://api.proofage.net` | API origin without the version; a trailing `/v1` is stripped; a non-http(s) URL, a query or a fragment raises `ConfigurationError` |
| `version` | `PROOFAGE_VERSION` | `v1` | |
| `timeout` | `PROOFAGE_TIMEOUT` (seconds) | `30.0` | httpx per-operation timeout (connect, each read, each write), not a deadline for the whole request. Node reads this variable in milliseconds |
| `retry_attempts` | `PROOFAGE_RETRY_ATTEMPTS` | `3` | Attempts for interactive requests |
| `retry_delay` | `PROOFAGE_RETRY_DELAY` (**milliseconds**) | `1.0` s | Linear backoff unit; `PROOFAGE_RETRY_DELAY=1000` is one second |
| `download_retry_attempts` | `PROOFAGE_DOWNLOAD_RETRY_ATTEMPTS` | `1` | Media downloads. An opt-in extension beyond ProofAge SDK standard v1, which does not retry a download: the default `1` means no retry, and a value above 1 retries only a transport failure before any response header arrived (never an HTTP status, never a failure while the body is read) |
| `retry_after_cap` | `PROOFAGE_RETRY_AFTER_CAP` (seconds) | `60.0` | The longest `Retry-After` the client waits out (a 429, or a create's 409 `IDEMPOTENCY_KEY_IN_PROGRESS`); a longer one is raised at once. With `0`, a `Retry-After` above 0 is raised at once, a 429 without `Retry-After` still backs off, and `Retry-After: 0` is retried; a negative number or NaN raises `ConfigurationError`. In code that serves a request, lower it |
| `http_client` | — | owned | Your `httpx.Client` / `httpx.AsyncClient`; the SDK never closes it |
| `sdk_tokens` | — | `()` | `name/version` tokens for a package wrapping this SDK (see "SDK identification") |
| `user_agent` | — | SDK default | Replaces the User-Agent; `X-ProofAge-Sdk` is still sent |

## Runtimes

- **Fork:** a client the SDK owns builds a new HTTP client in a forked child (gunicorn
  `--preload`, Celery prefork). A client you pass as `http_client` is not rebuilt: create it after
  the fork.
- **Event loops:** one `AsyncProofAge` per event loop. An owned client rebuilds itself when used
  on another loop (`asyncio.run()` called twice); a supplied `httpx.AsyncClient` used on a second
  loop raises `ConfigurationError`. Retries use `anyio.sleep`, so trio works.
- **Pyodide / Cloudflare Python Workers:** use `AsyncProofAge` (fetch); `ProofAge()` raises
  `ConfigurationError` there. Pass the keys explicitly from the Worker `env`. `user_agent=` does
  not reach the server under Pyodide; `X-ProofAge-Sdk` does.
- Needs Pydantic v2 and `httpx>=0.23.1`. Flask's `proofage_webhook` takes sync views only.
- `PROOFAGE_WEBHOOK_TOLERANCE` that is not a number raises `WebhookVerificationError`
  `CONFIGURATION_ERROR`; NaN or negative values fall back to 300 seconds (never "no limit").

## Errors

Every non-2xx response raises. All request errors extend `ProofAgeError`, which carries
`status_code`, `message`, `code` (the API's machine-readable code, when sent), `error_data` and the
raw `response_body`:

```
ProofAgeError
├── BadRequestError         400  code IDEMPOTENCY_KEY_INVALID
├── AuthenticationError     401
├── PaymentRequiredError    402  code PAYMENT_METHOD_REQUIRED; error_data has free_verifications_remaining, trial_ends_at, trial_active
├── PermissionDeniedError   403  code TEST_WORKSPACE_ONLY from set_test_outcome() in a live workspace; VERIFICATION_MISMATCH from erase_personal_data()
├── NotFoundError           404
├── ConflictError           409  codes IDEMPOTENCY_KEY_REUSED, VERIFICATION_PROCESSING, ERASURE_IN_PROGRESS
├── ValidationError         422  .errors: dict[str, list[str]]; media rejections carry .code (e.g. FACE_NOT_FOUND); also INVALID_STATUS, WEBHOOK_SUBSCRIPTION_LIMIT, VERIFICATION_NOT_FINAL, VALIDATION_ERROR
├── RateLimitError          429  .retry_after: float | None (None when the API sent none, and for REAUTH_RATE_LIMITED), raised after the retries run out or when the wait is above the cap
├── ServerError             5xx  code ERASURE_FAILED (503) from erase_personal_data()
├── TransportError          no response (DNS, connection, TLS, timeout); __cause__ is the httpx exception
└── WebhookVerificationError  a rejected webhook; status_code is None, http_status is the answer to send; see "Outbound webhook"
ConfigurationError           raised when a client is built; it is not a ProofAgeError
```

A status without its own class (such as `408` or `418`) raises `ProofAgeError` itself; read
`status_code` and `code`. `except WebhookVerificationError` placed before `except ProofAgeError`
still wins around `verify_webhook`.

| Kind | When | Carries |
| --- | --- | --- |
| bad request | 400 | error code |
| authentication | 401 | error code |
| payment required | 402 | error code |
| permission | 403 | error code |
| not found | 404 | error code |
| conflict | 409 | error code |
| validation | 422 | field errors, and the error code when the body has one |
| rate limit | 429 | the wait from `Retry-After`, in seconds, or nothing when the API sent none; the error code when the body has one |
| server | 5xx | status, and the error code when the body has one |
| network / timeout | no HTTP response | the underlying error as its cause |
| webhook verification | rejected webhook | reason code |

Every kind, the webhook verification error included, descends from the SDK's one base error, so catching the base catches them all. A failure below HTTP is always wrapped in the network kind, with the original error kept as its cause.

The error code is the API's machine-readable `code`, for example `INVALID_SIGNATURE`. The API adds codes without an SDK release: branch on the ones you know and handle the rest by kind.

A 429 whose `Retry-After` is at most the cap (60 seconds by default, set in the client options) is waited out and retried by the SDK. Above the cap the rate-limit error is raised at once, carrying the wait. In code that serves a request, or in a job with a short timeout, lower the cap or catch the rate-limit error and use its wait.

The API uses four error body shapes; the client reads all of them:

- `{ error: { code, message } }` — most errors (401 auth, 429 `RATE_LIMIT`, submit 422, media download 404, test outcome 403 `TEST_WORKSPACE_ONLY` and 422 `INVALID_STATUS`, subscription 422 `WEBHOOK_SUBSCRIPTION_LIMIT`, and on an erasure 403 `VERIFICATION_MISMATCH`, 409 `VERIFICATION_PROCESSING` / `ERASURE_IN_PROGRESS`, 422 `VERIFICATION_NOT_FINAL` and 503 `ERASURE_FAILED`; an erasure's 422 `VALIDATION_ERROR` also carries `errors`). `error_data` is the inner object.
- `{ code, message, ...extra }` — flat: `402 PAYMENT_METHOD_REQUIRED` (extra: `free_verifications_remaining`, `trial_ends_at`, `trial_active`) and media-quality rejections on upload (`422`, e.g. `FACE_NOT_FOUND`; `500 VALIDATION_SERVICE_UNAVAILABLE`). `error_data` is the whole body.
- `{ message, errors }` — request validation (`422`). `code` is `None`; `errors` has the fields.
- `{ message }` — `403` (verification not in your workspace) and `404` (`Resource not found`, also an unknown webhook subscription).

A 2xx with an empty body returns `None` from the methods typed `-> None`; where a model is
promised, an empty or non-JSON 2xx raises `ProofAgeError` (a non-JSON one almost always means
`base_url` points at a website rather than the API).

Retries: GETs, and the two create calls (`verifications.create`, `webhook_subscriptions.create`,
which carry an `Idempotency-Key`), retry on 408, 429, 5xx, timeouts and transport errors; a create
also retries `409 IDEMPOTENCY_KEY_IN_PROGRESS`, waiting for `Retry-After` (up to `retry_after_cap`, 60 s by default). Every retry
uses the same key and a new `X-Timestamp` and signature. A non-GET request answered `401 REPLAYED_REQUEST` (a byte-identical request was signed in the same
second, so the signature repeated; the server refuses it before anything runs) is resent **once**
after waiting for the next whole second, with a new `X-Timestamp` and signature and the same
`Idempotency-Key`; this applies to every POST and DELETE, whatever the rules below, and does not
count against `retry_attempts`. A second `REPLAYED_REQUEST` raises `AuthenticationError`. Before any re-attempt of a non-GET (a normal retry, this resend, the skew resend) the client waits until its clock is in a later whole second than the previous attempt's `X-Timestamp`, so a 5xx or 429 retried within the same second is not refused as a replay. On `401 TIMESTAMP_OUT_OF_RANGE` (any method) with a parseable `Date` header, the client sets an offset (server `Date` minus local clock) that it applies to every later timestamp, and resends that request once, with the same `Idempotency-Key`, outside `retry_attempts`; with no `Date`, or on a second one, `AuthenticationError` is raised as before. Other POSTs and DELETEs retry
**only** on 429 and on errors raised before anything was sent (`httpx.ConnectError`,
`httpx.ConnectTimeout`) — never on 5xx or after sending began (`WriteError`, `WriteTimeout`,
`ReadError`, `ReadTimeout`, `RemoteProtocolError`), where the server may already have created the
verification or subscription, stored the upload, set the outcome or erased the verification. A 429 is retried on every method, GET included: it waits for `Retry-After` (seconds or an HTTP date) when present, up to `retry_after_cap` (60 seconds by default) — a longer one raises `RateLimitError` at once with `retry_after` set — else it backs off `retry_delay * attempt`. `REAUTH_RATE_LIMITED` clears over 24 hours, so on any method it raises `RateLimitError` at once with `retry_after` `None`. `erase_personal_data()` follows the POST and DELETE rules and nothing more: retried before anything was sent and after a 429, never after a 409, a 5xx or a request that may have arrived.
A 2xx whose body does not match the model raises `ProofAgeError` ("Unexpected response shape from
GET /v1/..."), naming the fields but never their values.

## Auth / HMAC

- Path ids are checked, not encoded: an id outside `[A-Za-z0-9_-]` (a slash, `.`, `..`, an empty string) raises `ValueError` before any request is made.

- `X-API-Key`: workspace API key (plaintext; the server SHA256-hashes it).
- `X-Timestamp`: current Unix time in seconds, sent on every request. The signature then covers
  `{X-Timestamp}.{canonical string}` (the strings below, with that prefix). The server accepts a
  timestamp within 300 seconds and a signed request other than GET once, so the client computes the
  timestamp and the signature again on every attempt, retries included. Errors (all 401, `AuthenticationError`):
  `TIMESTAMP_OUT_OF_RANGE` (the clock is off by more than 5 minutes), `TIMESTAMP_REQUIRED` (the workspace
  requires the header), `REPLAYED_REQUEST` (the same signature was sent twice; this SDK never does).
- `Idempotency-Key`: sent only by the two create calls, a UUID v4 per call kept across retries, or
  your `idempotency_key=` (1 to 255 printable ASCII characters; anything else raises
  `ConfigurationError` before sending). Within 24 hours the same key and request return the first
  response (the header `Idempotent-Replayed: true`; only responses below 500 are stored). Errors:
  `400 IDEMPOTENCY_KEY_INVALID`, `409 IDEMPOTENCY_KEY_REUSED` (the same key with a different request;
  `ConflictError`), `409 IDEMPOTENCY_KEY_IN_PROGRESS` (the first call is still
  running, `Retry-After: 1`; the SDK waits and retries it).
- `X-HMAC-Signature`: hex HMAC-SHA256 with the workspace secret key over a canonical string:
  - JSON / no-file requests: `METHOD + /{version}/{path} + ?query + rawJsonBody` (direct
    concatenation, no delimiter; the query part only when there is one, keys sorted and keys and
    values RFC 3986-encoded, so `approved,declined` is `approved%2Cdeclined` and a space `%20`).
    The client builds the query in that form, skipping `None` arguments, and sends exactly the
    string it signed. The body is serialised once, compact, and sent as exactly the signed bytes;
    an empty payload is the empty string, never `{}`.
  - Multipart (file) requests: `METHOD/{version}/{path}\n{fields}\n{comma-joined sorted sha256(file) hashes}`,
    where `{fields}` is PHP `http_build_query(ksort($fields), '', '&', PHP_QUERY_RFC3986)` — keys
    sorted, values `rawurlencode`d (so `! ' ( ) *` are percent-encoded too). The client signs
    exactly what it sends: `None` fields are dropped, numbers are `str(n)`, booleans `"1"`/`"0"`,
    dicts and lists compact JSON strings. Golden vectors: `tests/sdk-standard/fixtures/hmac-vectors.json` in the
    source repository.

## Endpoints

Keyword arguments the ProofAge widget sends (`fingerprint`, `page_url`, the browser fields of `accept_consent`, the capture fields and `type="liveness_selfie"` of `upload_media`) are deprecated: they still work, raise `DeprecationWarning`, and are not part of this contract.

### GET /workspace — `client.workspace.get()` → `WorkspaceInfo`
Request: none.
Response: `{ id: str, name: str, flow_type: str, mode: str, age_mode: str|None, age_threshold: int|None, verification_type: str, redirect_url: str|None, webhook_url: str|None, webhook_include_document_data: bool, allow_expired_documents: bool, allow_duplicate_accounts: bool }`. `webhook_include_document_data: False` means webhooks to `webhook_url` leave out `document`, `fingerprint_signals` and `manual_moderation.performed_by` (all `None` on the parsed `WebhookEvent`), and no `data.updated` is sent there.

### GET /consent — `client.workspace.consent()` → `ConsentInfo`
Request: none.
Response: `{ id: int, version: int, text_sha256: str, url: str }` (`version` is informational: accept consent with `id` and `text_sha256`)

### POST /verifications — `client.verifications.create(*, ..., idempotency_key=None)` → `CreatedVerification`
Request (all optional keywords): `callback_url: url(<=2048), external_id: str(<=255), external_metadata: dict, metadata: dict, reference_verification_id: str(uuid)`. `reference_verification_id` makes the session a **face re-verification** (see below).
Response (`201`): `{ id, external_id, external_metadata, redirect_url, status, reason, duplicate_check: DuplicateCheck, erasure: Erasure|None, consent_accepted_at, created_at, updated_at, reauth: Reauth|None, url }` — `url` is the hosted session the person opens. `reauth` is set on a face re-verification only and is `None` on every other verification.
Errors: `402` `PaymentRequiredError`; `422` `ValidationError`; `400` `IDEMPOTENCY_KEY_INVALID` and `409` `IDEMPOTENCY_KEY_REUSED` (see *Auth / HMAC*); and, only when `reference_verification_id` is sent, the refusals under *Face re-verification*.

### Face re-verification — `client.verifications.create(reference_verification_id=...)`
Confirms that the person is the one who passed an earlier ID verification. Create the session with `reference_verification_id`: the `id` of an **approved, document-based verification of the same workspace** (a KYC, or an age verification done with a document; not an age estimation by selfie, not another re-verification). The person opens `url` and takes a selfie with the workspace's liveness check; no document is asked for. The selfie is compared 1:1 with the face of the reference verification and decided automatically: `approved` when it is the same person (ProofAge applies its own threshold, which is not exposed), `declined` with reason `reference.face.mismatch` when it is not, `declined` with `reference.unavailable` when the reference was erased or reversed in the meantime. There is no manual review of a re-verification. Liveness and anti-spoof reasons are the usual `selfie.*` ones.
- Not billed, in live workspaces too. The request must be HMAC-signed (the client always signs). The person completes it in the hosted page only: `POST .../consent`, `.../media` and `.../submit` answer `409 REAUTH_HOSTED_ONLY` for such a session (`ConflictError`), so this SDK's headless capture methods do not apply.
- The result is in the webhook (`WebhookEvent.reauth`) and in `get()` / `list()` as `Reauth`: `{ reference_verification_id: str|None, reference_verified_at: datetime|None }`. `reference_verified_at` is when the reference was approved. Nothing of the reference's document is returned: the webhook's `document` fields are all `None`, and there is no `fingerprint_signals`. Webhook subscriptions (Zapier-style) never receive re-verifications; the workspace webhook URL does.
- In a **test** workspace nothing is analysed: the reference need not hold a face, the session goes to `review` on submit like any test session, and `set_test_outcome()` decides it. No similarity or score is produced or returned.
- `external_id`, `external_metadata`, `metadata` and `callback_url` work as on any session; `external_id` is yours and is not compared with the reference's.
- Refusals when `reference_verification_id` is sent (all `{ error: { code, message } }`): `401 MISSING_SIGNATURE` (unsigned; `AuthenticationError`), `404 REFERENCE_VERIFICATION_NOT_FOUND` (`NotFoundError`; not in this workspace, and the answer is the same when it exists in another one), `422 REFERENCE_NOT_APPROVED`, `422 REFERENCE_NOT_SUPPORTED` (not a document verification), `422 REFERENCE_UNAVAILABLE` (the reference was erased, or its face data was deleted at the end of its retention period) — all `ValidationError` with `.code` —, `429 REAUTH_RATE_LIMITED` (`RateLimitError`; more than 10 re-verifications of one reference in a rolling 24 hours). `REAUTH_RATE_LIMITED` is not cleared by waiting seconds, so the SDK raises it at once without retrying (other 429s are retried); show it to a person or try again later.

- `DuplicateCheck`: `{ checked: bool, duplicate_count: int, duplicates: [ { verification_id: str, external_id: str|None, similarity_score: float, verified_at: datetime|None } ] }` — always present.
- `Reauth`: `{ reference_verification_id: str|None, reference_verified_at: datetime|None }` — only on face re-verifications; `reauth` is `None` on every other verification.
- `Erasure`: `{ erased_at: datetime, scope: "personal_data", reason: str|None, requested_via: "customer"|"proofage"|"retention"|None }` — `None` until the verification's personal data is erased. `reason` is an erasure reason code (`data_subject_request`, `customer_request`, `retention_policy`, `test_data`, `other`) or `None` if unrecorded.

### GET /verifications — `client.verifications.list(*, status=None, external_id=None, limit=None, cursor=None)` → `VerificationList`
Request (query, all optional): `status: VerificationStatus | str | list[VerificationStatus | str]` (one status, a list, or a comma-separated string; sent comma-separated; `documents_required` is not a filter, such a verification is stored as `started`; an empty list raises `ValueError`), `external_id: str(<=255)` (exact, case-sensitive), `limit: int(1..100, default 20)`, `cursor: str` (the previous page's `next_cursor`; send the same filters with it).
Response: `{ data: [Verification], next_cursor: str|None }` — newest first, each item the shape `get()` returns; `next_cursor` is `None` on the last page. Only the API key's workspace is listed.
Errors: `422` `ValidationError` (unknown status, `limit` out of range).

```python
cursor = None
while True:
    page = client.verifications.list(status=["approved", "declined"], limit=100, cursor=cursor)
    for verification in page.data:
        ...
    if page.next_cursor is None:
        break
    cursor = page.next_cursor
```

`client.verifications.iterate(*, status=None, external_id=None, limit=None, cursor=None)` does that loop for you: a generator of `Verification` (`async for` on `AsyncProofAge`, where it is an async generator, not awaited). It takes the filters of `list()`; `limit` is the page size, not a total, so stop with `break` or `itertools.islice`. A page is fetched only when the loop asks for an item past the current one, and an API error raises from the iterator. A `next_cursor` this walk already followed raises `ProofAgeError` instead of looping for ever. Each call of `iterate()` starts from the first page (or from `cursor`).

```python
for verification in client.verifications.iterate(status="approved", limit=100):
    ...
```

### GET /verifications/{verification} — `client.verifications.get(verification_id)` → `Verification`
Request: none.
Response: same as create **without** `url`.

### POST /verifications/{verification}/consent — `client.verifications.accept_consent(verification_id, *, consent_version_id, text_sha256, ...)` → `AcceptConsentResult`
Request: `consent_version_id: int, text_sha256: str(64 hex)`. `consent_version_id` / `text_sha256` are `id` / `text_sha256` from `workspace.consent()`. Custom capture flows only.
Response: `{ consent_version_id: int, consent_accepted_at: datetime }`

### POST /verifications/{verification}/media — `client.verifications.upload_media(verification_id, *, file, type, ...)` → `None`
Request (multipart): `file: bytes | pathlib.Path | binary file object (image, <=10 MB; documents >=200px per edge)`, `type: "selfie"|"document"`, `side: "front"|"back"` and `document: "id"|"driver_license"|"passport"|"residence_permit"` (both required when `type="document"`), optional `filename` (default: the path's name, else `upload.bin`). A text-mode file raises `TypeError`; an invalid `type`/`side`/`document` combination raises `ValueError`, both before any request. Requires consent accepted first.
Response: `200` with an **empty body**; returns `None`.
Errors: `422` `ValidationError` with `.code` when the image is rejected (e.g. `FACE_NOT_FOUND`) or `.errors` for invalid fields; `500` `ServerError` `VALIDATION_SERVICE_UNAVAILABLE`.

### POST /verifications/{verification}/submit — `client.verifications.submit(verification_id)` → `None`
Request: none.
Response: `200` with an **empty body**. Error: `422` `{ error: { code, message } }` (e.g. `MISSING_REQUIRED_MEDIA`).

### GET /verifications/{verification}/document — `client.verifications.document(verification_id)` → `VerificationDocument`
Request: none.
Response: `{ document: { type: DocumentResultType|str|None, issuing_country: str|None, issuing_subdivision: str|None, fields: { first_name: str|None, last_name: str|None, date_of_birth: date|None, document_number: str|None, middle_name: str|None, gender: DocumentGender|str|None, nationality: str|None, place_of_birth: str|None, address: str|None, issue_date: date|None, expiry_date: date|None } }, media: [ { id: str, type: "selfie"|"document_front"|"document_back", url: str|None } ], meta: { attempt_id: str|None } }`. `url` is None once the media has been purged or is past retention.

Document semantics. `None` means the field was not read or is not printed on that document (a passport has no address, many cards print no place of birth, the German identity card prints no sex). `type` is an open enum (`passport`, `id`, `driver_license`, `residence_permit`, `other`; an unknown value arrives as a plain string): `other` is a readable document that is not an identity card, passport, driving licence or residence permit, such as a health insurance card, and `id` is the same value the upload endpoint takes. `issuing_subdivision` is the state or province of issuance as a bare code (`FL` with `US`; up to three uppercase letters or digits) or `None`: `None` when `issuing_country` is, filled today for US driving licences and ID cards, present on every workspace, and kept after erasure. `issuing_country` and `nationality` are ISO 3166-1 alpha-2 (`XK` for Kosovo) and can differ, for example on a residence permit. `gender` is `F`, `M` or `X` (`DocumentGender`, open); `X` means the document states that the sex is unspecified, and `gender` is `None` on a Mexican voter card or driving licence created before 20 August 2026 17:00 UTC. `date_of_birth`, `issue_date` and `expiry_date` are dates: a document that prints only the month or year of expiry reports the last day of that period, a partially printed birth or issue date is `None`, and a permanent document (for example `PERMANENTE`) has a `None` `expiry_date`. `place_of_birth` is the printed text. `address` is the printed text as read (trimmed, `None` when empty, not parsed, may contain line breaks). Age workspaces receive only `type`, `issuing_country` and `first_name`, `last_name`, `date_of_birth`, `document_number`; on them the other seven keys are absent and read as `None`.

### GET /verifications/{verification}/media/{media} — `download_media()` / `download_media_to()`
`with client.verifications.download_media(verification_id, media_id) as chunks:` yields the image bytes as an iterator (`async with` and an async iterator on `AsyncProofAge`); `client.verifications.download_media_to(verification_id, media_id, path)` streams to disk and returns the `Path`, writing to a temporary sibling and renaming only after a 2xx, so a failure never leaves a partial file. `media_id` is `media[].id` from `document()`; check its `url` is not None first. Requests send `Accept: application/json, */*;q=0.8` so errors come back as JSON. Error: `404` `NotFoundError` with `code == "MEDIA_NOT_FOUND"`. A failure while the stream is read (a reset connection, a timeout, an undecodable body) raises `TransportError` with the httpx error as `__cause__`; a local file-system error from `download_media_to()` stays the `OSError` it is. An HTTP status is never retried, 429 included, except `401 TIMESTAMP_OUT_OF_RANGE` with a `Date` header, which learns the clock offset and is resent once; a transport failure is retried `download_retry_attempts` times, only before the first byte.

### GET /verifications/{verification}/estimation — `client.verifications.estimation(verification_id)` → `AgeEstimation`
Request: none.
Response: `{ verification_id: str, attempt_id: str|None, age_threshold: { minimum: int|None, passed: bool|None, confidence: float|None }, gender: { value: 0|1|None, confidence: float|None }|None }` (gender value: 0=female, 1=male).

### POST /verifications/{verification}/blocked-face — `client.verifications.block_face(verification_id, *, reason_code=None, reason=None)` → `None`
Request: `reason_code: BlockFaceReasonCode | str`, `reason: str(<=1000)`.
Response: `204 No Content`.

### DELETE /verifications/{verification}/personal-data — `client.verifications.erase_personal_data(verification_id, *, reason_code, reason=None)` → `Verification`
Irreversibly erases the verification's personal data: images, recordings, document fields, analysis results and device data. The status, reason, dates, audit trail and the fact of the erasure stay. No webhook is sent. Afterwards `get()` carries `erasure: { erased_at, scope: "personal_data", reason, requested_via: "customer" }`, `document()` returns `None` fields and every media item with `url: None`, and the media download answers 404.
Request: `reason_code: ErasureReasonCode | str` (required), `reason: str(<=1000)|None` (required when `reason_code` is `other`).
Response: the `Verification`, as `get()` returns it, with its `erasure` block. A repeat call on an erased verification answers `200` with it again and changes nothing.
Only `approved`, `declined`, `abandoned` and `expired` verifications can be erased. Errors: `422` `ValidationError` with `code == "VERIFICATION_NOT_FINAL"` for any other status, or `code == "VALIDATION_ERROR"` and `.errors` for a missing or unknown `reason_code` or `other` without a `reason`; `403` `PermissionDeniedError` with `code == "VERIFICATION_MISMATCH"` for another workspace's verification; `409` `ProofAgeError` (`status_code == 409`) with `code == "VERIFICATION_PROCESSING"` (the decision was made a moment ago and the pipeline is finishing) or `"ERASURE_IN_PROGRESS"` (another erasure of it is running), with `Retry-After: 3`; `503` `ServerError` with `code == "ERASURE_FAILED"` and `Retry-After: 3` (deleting the stored files failed, the erasure was rolled back and nothing was erased; safe to call again). The SDK retries neither the 409 nor the 503: call again after about 3 seconds. Limited to 60 calls a minute per workspace (a 429 is retried).

### POST /verifications/{verification}/test-outcome — `client.verifications.set_test_outcome(verification_id, *, status, reason=None, document=None)` → `Verification`
**Test workspaces only.** Finishes the verification with the given outcome without a person, so an integration's handling of each outcome can be tested end to end; the decision webhooks are sent as for a real outcome. A verification nobody opened is moved through `started` and `submitted` first. Works from `created`, `started`, `submitted`, `review` and `resubmission_requested`.
Request: `status: VerificationOutcome | str` (`approved`, `declined`, `review`, `resubmission_requested`), `reason: str(<=1000)|None` — a note kept with a `resubmission_requested` outcome in the verification's history, **not** the decision `reason` code.
`document: OutcomeDocument | None` (a `TypedDict`, importable from `proofage`): in a document check, `approved`, `declined` and `resubmission_requested` fill the test document with made-up values (last name `SAMPLE`, a number starting `TEST`); `document` chooses them instead, and a key left out stays made up. Keys, all optional, `str | None`: `type` (`passport`, `id`, `driver_license`, `residence_permit`, `other`), `issuing_country`, `issuing_subdivision` (`FL`), `first_name`, `middle_name`, `last_name`, `date_of_birth`, `gender` (`F`, `M`, `X`), `nationality`, `place_of_birth`, `address`, `document_number`, `issue_date`, `expiry_date`. Countries are ISO 3166-1 alpha-2, dates `YYYY-MM-DD` strings (not `date` objects). Age workspaces take only `type`, `issuing_country`, `issuing_subdivision`, `first_name`, `last_name`, `date_of_birth` and `document_number`. Not allowed with `review` or in a check that reads no document.
Response: the `Verification`, as `get()` returns it, with its new `status`.
Errors: `403` `PermissionDeniedError` with `code == "TEST_WORKSPACE_ONLY"` in a live workspace (or `{ message }` for a verification of another workspace); `422` `ValidationError` with `code == "INVALID_STATUS"` when the verification is already final, or `.errors` for an invalid field. Not retried on 5xx.

### POST /webhook-subscriptions — `client.webhook_subscriptions.create(*, url, statuses=None, include_document_data=None, idempotency_key=None)` → `WebhookSubscription`
Subscribes a URL to the decision webhooks, in addition to the workspace webhook URL set in the console. Built for REST hooks such as Zapier: subscribe when an automation is turned on, delete the subscription when it is turned off. Up to 50 per workspace.
Request: `url: str` (http or https, <=2048, a public address: private, local and cloud-metadata addresses are refused), `statuses: list[VerificationStatus | str] | None` (any of `approved`, `declined`, `resubmission_requested`, `review`, `abandoned`, `expired`; `None` or omitted for all of them; a bare string raises `TypeError`), `include_document_data: bool` (API default `False`).
Response (`201`): `{ id: str, url: str, statuses: list[VerificationStatus | str]|None, include_document_data: bool, created_at: datetime }` — `statuses` is `None` when every decision status is delivered.
Errors: `422` `ValidationError` with `code == "WEBHOOK_SUBSCRIPTION_LIMIT"` at 50 subscriptions, or `.errors` for an invalid field. Takes `idempotency_key` like `verifications.create()`; retried on 5xx with the same key.

Deliveries have the workspace webhook's body and headers (see "Outbound webhook"), only `event == "status.updated"` (never `data.updated`) and only for the subscribed statuses. They are signed with the secret key that signed the create request while that key exists, then with the active secret key. Unless `include_document_data=True`, the body leaves out `document`, `fingerprint_signals` and `manual_moderation.performed_by` (all `None` on the parsed `WebhookEvent`). A delivery answered `410 Gone` deletes the subscription.

### GET /webhook-subscriptions — `client.webhook_subscriptions.list()` → `WebhookSubscriptionList`
Request: none.
Response: `{ data: [WebhookSubscription] }`, newest first. Not paginated (at most 50).

### DELETE /webhook-subscriptions/{subscription} — `client.webhook_subscriptions.delete(subscription_id)` → `None`
Request: none.
Response: `204 No Content`. Deliveries already queued are not sent.
Errors: `404` `NotFoundError` (`Resource not found`) for an id not in the workspace. Not retried on 5xx.

Every `verification_id`, `media_id` and `subscription_id` must be a ProofAge id (letters, digits, `-`, `_`); anything else raises `ValueError` before a request is built.

## Enums

- `status` (`VerificationStatus`, generated from the API spec): `created`, `started`, `submitted`, `resubmission_requested`, `approved`, `declined`, `abandoned`, `expired`, `review`, or `documents_required` (the last is surfaced from the latest attempt's state, not a verification status). Open: an unknown value arrives as `str`.
- Status helpers: `is_final(status)`, `is_approved(status)` and `needs_resubmission(status)` take a member or any string (an unknown string is `False`: `status` can be a plain `str`, so never call a method on it). `FILTERABLE_STATUSES` and `SUBSCRIBABLE_STATUSES` are the typed values `verifications.list(status=...)` and `webhook_subscriptions.create(statuses=...)` offer; the SDK never validates against them and passes any other string through unchanged, so a status added later works without a release.
- `status` of `set_test_outcome()` (`VerificationOutcome`): `approved`, `declined`, `review`, `resubmission_requested`.
- `reason_code` of `erase_personal_data()` (`ErasureReasonCode`): `data_subject_request` (the verified person asked for their data to be erased), `customer_request` (you are erasing it on your own initiative), `retention_policy` (your retention window elapsed), `test_data` (a test or synthetic session), `other` (explain in `reason`, which is then required).
- `reason_code` (`BlockFaceReasonCode`): `presentation_attack` (spoof: screen, print or mask), `fraudulent_document` (forged, edited, or not a real document), `scam_or_abuse` (identity may be genuine — blocked for behaviour on your platform), `underage`, `other` (explain in `reason`). Optional over the API, mandatory in the ProofAge consoles: send it whenever a person made the decision, or the block cannot be told apart from an automated one in reporting.
- `reason` (on `declined` / `resubmission_requested`, `None` otherwise, a `resubmission_requested` without one included): a `Reason` member for every code the API publishes (generated from the spec), each with `.outcome` (`ReasonOutcome`: `declined` or `resubmission`) and `.scope` (`ReasonScope`). `Reason.lookup(code)` returns `None` for an unknown code or `None`. A retired code, or one added after this release, arrives as a plain `str`: handle it, do not assert. Members equal their strings.

## Outbound webhook (ProofAge → your `callback_url` / workspace webhook URL / webhook subscription)

Headers: `X-Auth-Client` (api key), `X-Timestamp` (unix seconds), `X-HMAC-Signature`
(= hex HMAC-SHA256 of `{timestamp}.{rawJsonBody}` with the active secret key, or for a webhook
subscription the secret key that created it while that key exists),
`X-ProofAge-Webhook-Delivery-Id` (the same on every automatic retry of one delivery, a new one on a
manual resend).

The signature proves the request came from ProofAge and was not altered. The timestamp window (5 minutes by default) means a captured request cannot be sent again after it. Never skip the check.

Inside the window a captured request still verifies. Two things close that gap: apply status changes idempotently (a status you already hold changes nothing), and, if you want the gap closed completely, remember the signatures you accepted for the length of the window and refuse a repeat.

ProofAge retries a delivery your endpoint did not accept, and signs every retry again with a new timestamp, so a retry carries a different signature. The delivery ID stays the same across automatic retries (a manual resend gets a new one): de-duplicate ProofAge's retries on it. It is not covered by the signature, so it is no defence against a replay.

`proofage.testing.sign_webhook(payload, *, api_key, secret_key, timestamp=None, delivery_id=None)` → `SignedWebhook(body: bytes, headers: dict)` builds a signed request (body, `X-HMAC-Signature`, `X-Timestamp`, `X-Auth-Client`, `X-ProofAge-Webhook-Delivery-Id`) to test your handler without ProofAge; it signs the exact bytes it returns.

```python
from proofage import WebhookVerificationError, verify_webhook

try:
    # api_key=, secret_key= and tolerance= fall back to the environment
    event = verify_webhook(raw_body, headers)
except WebhookVerificationError as error:
    ...  # answer error.http_status; error.code says which check failed
```

- `verify_webhook(raw_body, headers, *, api_key=None, secret_key=None, tolerance=None, max_body_bytes=1048576)` → `WebhookEvent`; `verify_webhook_signature(...)` → `None` (checks only, no body limit). The fallback to the body's JSON re-encoding runs only for bodies up to 128 KiB. Keys and tolerance fall back to `PROOFAGE_API_KEY`, `PROOFAGE_SECRET_KEY`, `PROOFAGE_WEBHOOK_TOLERANCE` (default 300 seconds, in both directions).
- Pass the body **exactly as received** (`bytes` or `str`). A body whose only change is whitespace is still accepted (the canonical compact JSON is tried once), but one that lost PHP's `\/` escapes is not.
- Error codes, in check order: `PAYLOAD_TOO_LARGE` (413, `verify_webhook` and the integrations only, a body over `max_body_bytes`, before any hashing); `MISSING_SIGNATURE`, `MISSING_TIMESTAMP`, `MISSING_AUTH_CLIENT` (401); `CONFIGURATION_ERROR` (500, keys missing — checked after the three headers); `INVALID_AUTH_CLIENT`, `MISSING_TIMESTAMP` for a non-integer timestamp, `TIMESTAMP_TOO_OLD`, `INVALID_SIGNATURE` (401); `INVALID_PAYLOAD` (400, correctly signed but not a webhook event; the message names the fields, never the body's values).
- `WebhookEvent`:

```
{
  "verification_id": str,
  "event": WebhookEventType | str,             # "status.updated" | "data.updated"; a body without it reads as status.updated
  "status": VerificationStatus | str,          # on data.updated: the current status, unchanged
  "external_id": str|None,
  "external_metadata": dict|None,
  "reason": str|None,                          # a code only on resubmission_requested / declined
  "timestamp": datetime,
  "document": Document|None,                   # as verifications.document() returns it, no media; None on a body sent before it existed, on a subscription delivery without include_document_data, and when the workspace's webhook_include_document_data is false
  "reauth": Reauth|None,                       # only on a face re-verification; its document fields are all None
  "changed_fields": list[str]|None,            # only on data.updated: names of what the correction changed (document.fields keys, or type, issuing_country, issuing_subdivision), no values
  "duplicate_detected": bool (default False),  # the three duplicate_* keys appear together
  "duplicate_count": int|None,
  "duplicate_of": { "verification_id": str, "external_id": str|None }|None,
  "fingerprint_signals": dict|None,            # None on a subscription delivery without include_document_data, and when webhook_include_document_data is false
  "manual_moderation": {                       # after a console approve/decline
    "action": "approve"|"decline", "reason": str, "source": "tenant_admin"|"landlord_admin",
    "performed_by": { "id": int, "name": str|None, "email": str|None, "role": str|None }|None,  # None on a subscription delivery without include_document_data, and when webhook_include_document_data is false
    "source_status": str|None, "source_reason": str|None
  }|None,
  "delivery_id": str|None                      # from X-ProofAge-Webhook-Delivery-Id
}
```

**Dispatch on `event` first.** `status.updated` (also what a body without `event` reads as, so `event` is never `None`) is every webhook you already know:
the verification moved to `status`. `data.updated` means someone on the tenant's team corrected document
fields the reader got wrong (console or MCP): `status` is the current one and a correction never changes
it, `document` holds the corrected values and `changed_fields` names what changed. It is not a decision:
update the stored document fields and leave the verification's status alone. A handler that ignores
`event` sees what looks like a resend of the same status, which it must tolerate anyway (make applying a status idempotent). Compare with `==` (`event.event == WebhookEventType.DATA_UPDATED`):
an event added later arrives as a plain string.

## Framework integrations

Extras (floors: `fastapi>=0.100`, `flask>=3.0`, `django>=5.2`) that wrap `verify_webhook` (install `proofage[fastapi]`, `proofage[django]` or
`proofage[flask]`; importing one without its framework raises `ImportError` with the exact
command). Each answers a failed verification itself (401, `INVALID_PAYLOAD` 400, `PAYLOAD_TOO_LARGE`
413, `CONFIGURATION_ERROR` 500) and never calls your handler. Each takes `max_body_bytes=` (default
1 MiB) and refuses a declared `Content-Length` over it without reading the body; FastAPI also stops
reading a chunked body at the limit.

- FastAPI: `from proofage.integrations.fastapi import ProofAgeWebhook` — annotate a parameter
  `event: ProofAgeWebhook`; explicit keys: `Depends(webhook_dependency(api_key=, secret_key=, tolerance=, max_body_bytes=))`.
  Error body: `{"detail": {"code", "message"}}`.
- Django: `@proofage_webhook` (bare or with the keyword arguments) — CSRF-exempt, POST-only, sets
  `request.proofage_event`; synchronous views. Error body: `{"error": {"code", "message"}}`.
- Flask: `@proofage_webhook` (bare or with the keyword arguments) — passes the `WebhookEvent` as the
  view's first argument. Error body: `{"error": {"code", "message"}}`.

## SDK identification

Every request carries `X-ProofAge-Sdk: [wrapper tokens ]python/{version}` (wrappers pass
`sdk_tokens=["telegram-bot/1.2.0"]`, outermost first; a wrapper token named `python` is dropped)
and `User-Agent: ProofAge-Python/{version} (Python {x.y.z})` unless you pass `user_agent` or your
`http_client` carries its own. Neither header is part of the signature.

## Keeping this in sync

This contract is drift-tested against `openapi.json` by `tests/test_api_contract.py`, so it stays
aligned with the API. Maintainers refreshing it after an API change: see the checklist for
carrying an API change to every client, `.ai/guidelines/api-changes.md` in the ProofAge app repo.

Implements ProofAge SDK standard v1 (https://github.com/ProofAge/sdk-standard/tree/v1). The standard's fixtures, schemas, shared paragraphs and manifest are vendored in `tests/sdk-standard/` by `scripts/sync_spec.py` and run by `tests/test_standard.py`; the generated `src/proofage/_facts.py` comes from `openapi.json` through `scripts/generate_facts.py`.
