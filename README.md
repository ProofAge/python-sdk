# proofage — ProofAge for Python

Python client for [ProofAge](https://proofage.net), the age and identity verification API. It
gives you a sync and an async client for every `/v1` endpoint, typed Pydantic models, typed errors
and webhook verification — enough to go from `pip install` to a verified result in a few minutes,
from a backend, a Telegram bot or an AI agent.

Implements ProofAge SDK standard v1 (https://github.com/ProofAge/sdk-standard/tree/v1).

## Install

```bash
pip install proofage
# or
uv add proofage
```

The response models are Pydantic **v2** (`pydantic>=2`); a project still on Pydantic v1 cannot
install this package. On Python 3.13 and newer the floor is higher, because older Pydantic
releases have no wheels for those versions: 2.9 on 3.13, 2.12 on 3.14, 2.14 on 3.15. `httpx>=0.23`
is enough, so the SDK installs next to `python-telegram-bot` 20.x.

## Quick start

Set `PROOFAGE_API_KEY` and `PROOFAGE_SECRET_KEY` (from your workspace in the ProofAge console),
then:

```python
from proofage import ProofAge

with ProofAge() as client:
    verification = client.verifications.create(
        external_id="candidate-42",
        callback_url="https://your-app.example/verified",
    )
    print(verification.url)  # send the person here

    # later, or when the webhook arrives
    print(client.verifications.get(verification.id).status)
```

The person opens `verification.url` on their phone, ProofAge runs the checks, and you learn the
outcome from a webhook (below) or by calling `get()`.

## Async

`AsyncProofAge` has the same methods, awaited — the natural choice in aiogram bots, FastAPI and
other asyncio code:

```python
from proofage import AsyncProofAge

async with AsyncProofAge() as client:
    verification = await client.verifications.create(external_id="tg-12345")
```

## Receiving results (webhooks)

ProofAge POSTs the outcome to your workspace's webhook URL. The framework extras verify it for
you and hand your handler a typed `WebhookEvent`; install the one you use:

```bash
pip install "proofage[fastapi]"   # or proofage[django], proofage[flask]
```

FastAPI:

```python
from fastapi import FastAPI
from proofage.integrations.fastapi import ProofAgeWebhook

app = FastAPI()


@app.post("/webhooks/proofage")
async def proofage_webhook(event: ProofAgeWebhook):
    print(event.verification_id, event.status, event.reason)
```

Django (CSRF-exempt and POST-only; the event is `request.proofage_event`):

```python
from django.http import HttpResponse
from proofage.integrations.django import proofage_webhook


@proofage_webhook
def webhook(request):
    event = request.proofage_event
    return HttpResponse(status=200)
```

Flask:

```python
from proofage.integrations.flask import proofage_webhook


@app.post("/webhooks/proofage")
@proofage_webhook
def webhook(event):
    return "", 200
```

A request that fails verification never reaches your handler: it is answered 401 with the reason
(`INVALID_SIGNATURE`, `TIMESTAMP_TOO_OLD`, …), 400 for a signed body that is not a webhook
event, or 500 when the keys are not configured. The keys come from `PROOFAGE_API_KEY` and
`PROOFAGE_SECRET_KEY`; to pass them explicitly use `@proofage_webhook(api_key=..., secret_key=...)`
or, in FastAPI, `Depends(webhook_dependency(api_key=..., secret_key=...))`. The Django and Flask
decorators are for synchronous views, and nothing in front of them (a middleware, an earlier
`request.body` read in Django) may have consumed the body. A missing key is also logged as a
warning by the `proofage` logger, so it shows in your own logs and not only in ProofAge's.

Any other framework (aiohttp, Starlette, Litestar, …) calls the same check itself. Verify with the
**raw** request body, not a re-serialised copy of its JSON:

```python
from proofage import WebhookVerificationError, verify_webhook

try:
    event = verify_webhook(raw_body, headers)
except WebhookVerificationError as error:
    ...  # answer error.http_status
```

`verify_webhook` refuses a body over 1 MiB (`max_body_bytes=`) as `PAYLOAD_TOO_LARGE` (413) before
any hashing, and the framework integrations take the same `max_body_bytes=` and check the declared
`Content-Length` before reading the body. If the raw body does not verify, the check also tries the
body's JSON re-encoding (a proxy that re-serialised it), but only for bodies up to 128 KiB.

A delivery can arrive more than once: de-duplicate on `event.delivery_id`, which stays the same
on every automatic retry.

Read `event.event` before `event.status`. It is `status.updated` for a decision, and `data.updated`
when someone on your team corrected document fields the reader got wrong: the status is then the
current one, unchanged, `event.document` has the corrected values and `event.changed_fields` the names
of the fields that changed. A body without `event` (a retry of an older delivery) is `status.updated`, so `event.event` is never `None`.

```python
from proofage import WebhookEventType

if event.event == WebhookEventType.DATA_UPDATED:
    ...  # refresh the stored document fields; this is not a new decision
elif event.status == VerificationStatus.APPROVED:
    ...
```

### Testing your handler

`proofage.testing.sign_webhook()` builds a signed webhook request, so you can test your handler
without ProofAge. It signs the exact bytes it returns as the body:

```python
from proofage.testing import sign_webhook

signed = sign_webhook(
    {
        "verification_id": "v-1",
        "status": "approved",
        "external_id": None,
        "external_metadata": None,
        "reason": None,
        "timestamp": "2026-12-01T00:00:00+00:00",
    },
    api_key="pk_test_...",
    secret_key="sk_test_...",
)
# POST signed.body with signed.headers to your endpoint
```

Runnable examples live in [`examples/`](https://github.com/ProofAge/python-sdk/tree/main/examples):
a Telegram bot on aiogram, a FastAPI app and Django views.

## Listing verifications

`verifications.list()` returns one page, newest first, filtered by status and `external_id`. Pass
a page's `next_cursor` back as `cursor`, with the same filters, until it is `None`:

```python
from proofage import VerificationStatus

cursor = None
while True:
    page = client.verifications.list(
        status=[VerificationStatus.APPROVED, VerificationStatus.DECLINED], limit=100, cursor=cursor
    )
    for verification in page.data:
        print(verification.id, verification.status)
    if page.next_cursor is None:
        break
    cursor = page.next_cursor
```

`verifications.iterate()` does the loop for you, with the same filters (`limit` is the page size).
It is a generator, and an async generator on `AsyncProofAge` (`async for`); a page is fetched only
when the loop asks for an item past the current one:

```python
for verification in client.verifications.iterate(status="approved", limit=100):
    print(verification.id)
```

## Webhook subscriptions (Zapier and other REST hooks)

Besides the workspace webhook URL set in the console, a workspace can subscribe up to 50 more
URLs to the decision webhooks over the API: subscribe when an automation is turned on, delete the
subscription when it is turned off.

```python
subscription = client.webhook_subscriptions.create(
    url="https://hooks.zapier.com/hooks/standard/12345678/abcdef/",
    statuses=["approved", "declined"],  # omit for every decision status
)
client.webhook_subscriptions.list().data  # newest first
client.webhook_subscriptions.delete(subscription.id)
```

Deliveries are signed and verified like the workspace webhook, and carry only `status.updated`
events. Unless the subscription was created with `include_document_data=True`, they leave out
`document`, `fingerprint_signals` and `manual_moderation.performed_by`, so personal data stays out
of the subscriber's logs.

## Erasing personal data

`erase_personal_data()` removes the images, recordings, document fields, analysis results and
device data of an `approved`, `declined`, `abandoned` or `expired` verification, for example when
the person asks for it. The status, dates and the fact of the erasure stay, and no webhook is sent:

```python
from proofage import ErasureReasonCode

verification = client.verifications.erase_personal_data(
    verification_id, reason_code=ErasureReasonCode.DATA_SUBJECT_REQUEST
)
verification.erasure  # erased_at, scope="personal_data", reason, requested_via="customer"
```

`reason_code` is `data_subject_request`, `customer_request`, `retention_policy`, `test_data` or
`other`; `other` needs a `reason` (at most 1000 characters). A repeat call returns the verification
again. A `409` (the decision is still being processed, or another erasure is running) or a `503`
`ERASURE_FAILED` (nothing was erased) is not retried by the SDK: call again after about 3 seconds.

## Face re-verification

Check that the person in front of the camera is the one who passed an earlier ID verification, with a
selfie only:

```python
created = client.verifications.create(
    external_id="student-42",
    reference_verification_id=kyc_verification_id,  # an approved document verification of the same workspace
)
# Send the person to created.url; the decision arrives by webhook.

verification = client.verifications.get(created.id)
verification.reauth  # reference_verification_id, reference_verified_at
```

The selfie is compared 1:1 with the reference's face and decided on the spot: `approved`, or
`declined` with `reference.face.mismatch` (`reference.unavailable` if the reference was erased in the
meantime). It is not billed, the person takes it in the hosted page (the headless consent, media and
submit calls answer `409 REAUTH_HOSTED_ONLY`), and `reauth` is `None` on every other verification. A
refusal raises: `NotFoundError` `REFERENCE_VERIFICATION_NOT_FOUND`, `ValidationError`
`REFERENCE_NOT_APPROVED`, `REFERENCE_NOT_SUPPORTED` or `REFERENCE_UNAVAILABLE`, and `RateLimitError`
`REAUTH_RATE_LIMITED` (more than 10 for one reference in 24 hours; it does not clear within seconds,
so the SDK raises it at once and does not retry it). See the
[Face re-verification guide](https://docs.proofage.net/integration/face-reverification).

## Testing outcomes in a test workspace

In a test workspace, `set_test_outcome()` finishes a verification without a person going through
the widget, sending the same webhooks a real outcome would, so you can test how your integration
handles each one:

```python
from proofage import VerificationOutcome

verification = client.verifications.create(external_id="candidate-42")
client.verifications.set_test_outcome(verification.id, status=VerificationOutcome.DECLINED)
```

The outcome is `approved`, `declined`, `review` or `resubmission_requested`. A live workspace
answers `PermissionDeniedError` with `code == "TEST_WORKSPACE_ONLY"`.

In a document check, the test document is filled with made-up values. Pass `document` to choose
some of them, such as a name and a date of birth; the keys you leave out stay made up:

```python
client.verifications.set_test_outcome(
    verification.id,
    status=VerificationOutcome.APPROVED,
    document={"first_name": "Ada", "date_of_birth": "2001-02-03"},
)
```

`document` is not allowed with `review`. Its keys are typed by `proofage.OutcomeDocument`.

## Statuses

`event.status` and `verification.status` are `VerificationStatus` members (`APPROVED`,
`DECLINED`, `RESUBMISSION_REQUESTED`, `REVIEW`, …). A status this version does not know yet
arrives as a plain string instead of raising, so compare with `==`:

```python
from proofage import VerificationStatus

if event.status == VerificationStatus.APPROVED:
    ...
```

`is_final()`, `is_approved()` and `needs_resubmission()` are functions that take a status (a
member or a plain string; an unknown one is `False`), and `FILTERABLE_STATUSES` / `SUBSCRIBABLE_STATUSES` list the statuses the
list filter and webhook subscriptions offer; any other string is passed through unchanged.

`verification.reason` and `event.reason` are a `Reason` member for every code the API publishes,
with `.outcome` and `.scope`, and a plain string for a retired or newer code:
`Reason.lookup(code)` returns `None` for it. Handle it; do not assert.

Unknown fields are kept too, in `model.model_extra`; `model.model_dump(mode="json")` gives a plain
dict.

## Errors

```python
from proofage import PaymentRequiredError, ProofAgeError, RateLimitError, ValidationError

try:
    client.verifications.create(external_id="x" * 300)
except ValidationError as error:
    print(error.errors)  # {"external_id": ["..."]}
except PaymentRequiredError:
    print("Add a payment method to the workspace")
except RateLimitError as error:
    print("Try again in", error.retry_after, "seconds")
except ProofAgeError as error:
    print(error.status_code, error.code, error.message)
```

`BadRequestError` (400), `AuthenticationError` (401), `PaymentRequiredError` (402),
`PermissionDeniedError` (403), `NotFoundError` (404), `ConflictError` (409), `ValidationError`
(422), `RateLimitError` (429), `ServerError` (5xx), `TransportError` (no response) and
`WebhookVerificationError` (a rejected webhook) all extend `ProofAgeError`; put
`except WebhookVerificationError` before `except ProofAgeError` around `verify_webhook`. `ConfigurationError` is raised when a
client is built with missing or invalid settings. A response whose shape this SDK version does not
recognise raises `ProofAgeError` naming the fields (never their values).

## Configuration

| Argument | Environment | Default |
|---|---|---|
| `api_key` | `PROOFAGE_API_KEY` | required |
| `secret_key` | `PROOFAGE_SECRET_KEY` | required |
| `base_url` | `PROOFAGE_BASE_URL` | `https://api.proofage.net` |
| `version` | `PROOFAGE_VERSION` | `v1` |
| `timeout` | `PROOFAGE_TIMEOUT` (seconds) | `30.0` |
| `retry_attempts` | `PROOFAGE_RETRY_ATTEMPTS` | `3` |
| `retry_delay` | `PROOFAGE_RETRY_DELAY` (**milliseconds**) | `1.0` seconds |
| `download_retry_attempts` | `PROOFAGE_DOWNLOAD_RETRY_ATTEMPTS` | `1` |
| `retry_after_cap` | `PROOFAGE_RETRY_AFTER_CAP` (seconds) | `60.0` |
| `http_client` | — | an owned `httpx` client |

The environment variables use the same names and units as the ProofAge Laravel and PHP SDKs, so
one `.env` serves all of them (the Node SDK reads `PROOFAGE_TIMEOUT` in milliseconds). Constructor
arguments are seconds.

`timeout` limits each network operation (connecting, each read, each write), not the whole
request. Pass your own `httpx.Client` / `httpx.AsyncClient` as `http_client` for proxies or custom
TLS; the SDK never closes a client you pass in.

## Where it runs

The SDK is pure Python on top of `httpx`, and it is exercised in CI on glibc and musl Linux
(x86-64 and arm64), macOS, Windows, free-threaded 3.14t, AWS Lambda's image and Pyodide.

- **Forked workers** (gunicorn `--preload`, uWSGI without `lazy-apps`, Celery prefork,
  `multiprocessing` with fork). A client the SDK owns notices that it is in a new process and
  builds a fresh HTTP client, so a child never shares a keep-alive socket with its parent. If you
  pass your own `http_client`, create it after the fork (in a `post_fork` hook or in the worker),
  because the SDK cannot rebuild a client it does not own. On macOS the rebuilt client does not
  read proxy settings (the system call that does so crashes after a fork).
- **One `AsyncProofAge` per event loop.** An `httpx.AsyncClient` belongs to the loop it first ran
  on. A client the SDK owns rebuilds itself when it is used on another loop, so a long-lived
  client works across `asyncio.run()` calls (Lambda handlers, Celery tasks, Django
  `async_to_sync`). A client you pass in cannot be rebuilt: using it on a second loop raises
  `ConfigurationError`. Retries sleep with `anyio`, so the async client also works under trio.
- **Async file I/O.** `upload_media(file=<path or file object>)` and `download_media_to()` do
  their blocking file work in a worker thread, off the event loop.
- **Pyodide and Cloudflare Python Workers.** Use `AsyncProofAge`, which goes through `fetch`; the
  synchronous `ProofAge()` raises `ConfigurationError` there. Environment variables are not
  inherited, so pass the keys from the Worker's `env` explicitly:
  `AsyncProofAge(api_key=env.PROOFAGE_API_KEY, secret_key=env.PROOFAGE_SECRET_KEY)`. `fetch` owns
  the `User-Agent`, so `user_agent=` does not reach the server there; `X-ProofAge-Sdk` does.
- **Flask** views must be synchronous (`def`, not `async def`); Django's decorator likewise.

## Serverless

AWS Lambda and Azure Functions run Linux, and Pydantic ships a compiled extension
(`pydantic-core`). A zip built on macOS or Windows holds the wrong binary and fails with an
import error. Build the bundle for the target platform instead:

```bash
# x86-64 Lambda
pip install proofage --target package --platform manylinux2014_x86_64 \
    --implementation cp --python-version 3.12 --only-binary=:all:
# arm64 (Graviton) Lambda
pip install proofage --target package --platform manylinux2014_aarch64 \
    --implementation cp --python-version 3.12 --only-binary=:all:
# with uv
uv pip install proofage --target package --python-platform x86_64-manylinux2014 \
    --python-version 3.12 --only-binary :all:
```

Zip the contents of `package/` together with your handler. Reuse one client across invocations
(create it outside the handler); if the runtime runs each invocation in a fresh `asyncio.run()`,
use `AsyncProofAge` as above.

## Retries

- A GET is retried on 408, 429, 5xx, timeouts and connection failures.
- `verifications.create()` and `webhook_subscriptions.create()` send an `Idempotency-Key` (a UUID v4
  per call, or your `idempotency_key=`), so they are retried like a GET, and a
  `409 IDEMPOTENCY_KEY_IN_PROGRESS` waits for its `Retry-After`. Every retry reuses the key and is
  signed again with a new `X-Timestamp`.
- A POST or DELETE answered `401 REPLAYED_REQUEST` (an identical request was signed in the same
  second) is resent once, after the next whole second, with a new `X-Timestamp`, signature and the
  same key. It does not count against `retry_attempts`; a second one raises `AuthenticationError`.
- A POST or DELETE is never re-sent within the same second as its previous attempt: the client waits
  for a new whole second first, so a retried 5xx or 429 is not refused as a replay.
- `401 TIMESTAMP_OUT_OF_RANGE` means this machine's clock is more than 5 minutes off. When the
  response has a `Date` header, the client learns the offset, keeps it for the life of the client and
  resends the request once (same key, outside `retry_attempts`). Fix the host's clock anyway.
- Any other POST or DELETE is retried only on 429 and when the connection never opened. It is never
  retried on a 5xx or once sending began, because the server may already have acted on it.
- A 429 is retried on every method. It waits for its `Retry-After`, up to `retry_after_cap` (60
  seconds by default); a longer `Retry-After` raises `RateLimitError` at once (with `retry_after`
  set) instead of blocking your thread. Without `Retry-After` the wait grows by `retry_delay` per
  attempt. In code that serves a request, or a job with a short timeout, lower the cap
  (`ProofAge(retry_after_cap=5)`) or catch `RateLimitError` and use `error.retry_after`.
  `REAUTH_RATE_LIMITED` clears over 24 hours and is always raised at once, with `retry_after` `None`.
- Media downloads never retry an HTTP status, except the one-shot clock-skew correction above; run them from a queue and let its backoff wait.

## Media

```python
document = client.verifications.document(verification_id)
for item in document.media:
    if item.url is not None:  # None once purged or past retention
        client.verifications.download_media_to(verification_id, item.id, f"{item.id}.jpg")
```

## Hosted flow first

`accept_consent`, `upload_media` and `submit` exist for custom capture flows. Most integrations
only create a session, send the person to its `url`, and read the result.

## For packages that wrap this SDK

A plugin or bot template built on this SDK can name itself in the `X-ProofAge-Sdk` header, which
helps ProofAge support tell integrations apart:

```python
ProofAge(sdk_tokens=["telegram-bot/1.2.0"])  # X-ProofAge-Sdk: telegram-bot/1.2.0 python/0.1.0
```

`user_agent=` replaces the default `ProofAge-Python/<version> (Python <x.y.z>)` User-Agent.

## Supported versions

A Python version stays supported for 12 months after its upstream end of life, or until httpx or
Pydantic stop supporting it, whichever comes first. A version leaves only in a minor release,
announced one release ahead in the changelog.

| Python | Upstream end of life | Supported by `proofage` until |
|---|---|---|
| 3.10 | 2026-10 | 2027-10 |
| 3.11 | 2027-10 | 2028-10 |
| 3.12 | 2028-10 | 2029-10 |
| 3.13 | 2029-10 | 2030-10 |
| 3.14 | 2030-10 | 2031-10 |
| 3.15 | 2031-10 | 2032-10 |

The webhook extras follow the same rule against their framework: each supports the oldest release
that still runs on the Python floor. Today that is `fastapi>=0.100`, `flask>=3.0` and
`django>=5.2` (the 5.2 LTS, supported by Django until April 2028; Django 4.2 is out of support).

## AI agents

The package ships `AGENTS.md` next to its code: the full request and response contract of every
method, written for coding agents. Agents that speak MCP can also use the ProofAge MCP server
directly.

## License

MIT
