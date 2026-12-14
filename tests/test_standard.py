"""Runs the vendored ProofAge SDK standard: the integrity checks and one runner per fixture kind.

`tests/sdk-standard/` is vendored by `scripts/sync_spec.py` and never edited by hand.
"""

from __future__ import annotations

import base64
import email.utils
import hashlib
import hmac
import itertools
import json
import re
from collections.abc import Callable
from contextlib import aclosing
from pathlib import Path
from typing import Any
from urllib.parse import unquote

import httpx
import pytest
import respx

from proofage import AsyncProofAge, Reason, VerificationStatus, WebhookEventType, verify_webhook
from proofage._signing import (
    canonical_multipart_request,
    canonical_request,
    sign,
    timestamped_canonical,
    webhook_signature,
)
from proofage.errors import (
    AuthenticationError,
    BadRequestError,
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
from proofage.testing import sign_webhook

from .conftest import API, Harness

ROOT = Path(__file__).resolve().parent.parent
STANDARD = Path(__file__).resolve().parent / "sdk-standard"
MANIFEST: dict[str, Any] = json.loads((STANDARD / "manifest.json").read_text(encoding="utf-8"))

HMAC_ARRAYS = ("json", "multipart", "timestamped", "webhook")

Runner = Callable[[dict[str, Any], dict[str, Any], Harness], None]


def load(name: str) -> dict[str, Any]:
    """A fixture file by its name, for example `retry.json`."""
    data: dict[str, Any] = json.loads((STANDARD / "fixtures" / name).read_text(encoding="utf-8"))
    return data


def manifest_kinds() -> set[str]:
    return {kind for entry in MANIFEST["files"].values() for kind in entry.get("kinds", [])}


def all_cases() -> list[tuple[str, dict[str, Any], dict[str, Any]]]:
    """(file name, file data, case) for every case of every fixture the manifest lists."""
    found: list[tuple[str, dict[str, Any], dict[str, Any]]] = []
    for path, entry in MANIFEST["files"].items():
        if "kinds" not in entry:
            continue
        name = path.removeprefix("fixtures/")
        data = load(name)
        if name == "hmac-vectors.json":
            for array in HMAC_ARRAYS:
                found.extend((name, data, case) for case in data[array])
        else:
            found.extend((name, data, case) for case in data["cases"])
    return found


# --- hmac ---------------------------------------------------------------------------------------


def _legacy_canonical(case: dict[str, Any]) -> str:
    if case.get("fields") is not None:
        files = [base64.b64decode(f["content_base64"]) for f in case["files"]]
        return canonical_multipart_request(case["method"], case["path"], case["fields"], files)
    return canonical_request(case["method"], case["path"], case["body"], case.get("query", ""))


def run_hmac_request(file: dict[str, Any], case: dict[str, Any], sdk: Harness) -> None:
    canonical = _legacy_canonical(case)
    assert canonical == case["canonical"]
    assert sign(file["secret"], canonical) == case["expected"]


def run_hmac_timestamped(file: dict[str, Any], case: dict[str, Any], sdk: Harness) -> None:
    assert case["form"] in ("json", "multipart")
    canonical = timestamped_canonical(case["timestamp"], _legacy_canonical(case))
    assert canonical.startswith(f"{case['timestamp']}.")
    assert canonical == case["canonical"]
    assert sign(file["secret"], canonical) == case["expected"]


def run_hmac_webhook(file: dict[str, Any], case: dict[str, Any], sdk: Harness) -> None:
    payload = case["payload"].encode("utf-8")
    assert webhook_signature(file["secret"], case["timestamp"], payload) == case["expected"]
    if "expected_canonical" in case:
        canonical = json.dumps(
            json.loads(case["payload"]), ensure_ascii=False, separators=(",", ":")
        ).encode("utf-8")
        assert canonical != payload
        assert (
            webhook_signature(file["secret"], case["timestamp"], canonical)
            == (case["expected_canonical"])
        )


# --- errors -------------------------------------------------------------------------------------

ERROR_KINDS: dict[str, type[ProofAgeError]] = {
    "bad_request": BadRequestError,
    "authentication": AuthenticationError,
    "payment_required": PaymentRequiredError,
    "permission": PermissionDeniedError,
    "not_found": NotFoundError,
    "conflict": ConflictError,
    "validation": ValidationError,
    "rate_limit": RateLimitError,
    "server": ServerError,
    "network": TransportError,
    "webhook_verification": WebhookVerificationError,
    "base": ProofAgeError,
}


def assert_error(error: BaseException, expect: dict[str, Any]) -> None:
    """The error is of the expected kind, descends from the base, and carries the expected
    status and code; `retry_after` and `field_errors` are compared only when the key is present."""
    kind = ERROR_KINDS[expect["error_kind"]]
    assert isinstance(error, kind), f"{type(error).__name__} is not a {kind.__name__}"
    assert isinstance(error, ProofAgeError)
    if expect["error_kind"] == "base":
        assert type(error) is ProofAgeError
    assert error.status_code == expect.get("status")
    if "code" in expect:
        assert error.code == expect["code"]
    if "retry_after" in expect:
        assert isinstance(error, RateLimitError)
        assert error.retry_after == expect["retry_after"]
    if "field_errors" in expect:
        assert isinstance(error, ValidationError)
        assert error.errors == expect["field_errors"]


def fixture_response(response: dict[str, Any]) -> httpx.Response:
    return httpx.Response(
        response["status"], headers=response["headers"], content=response["body"].encode("utf-8")
    )


def run_error_response(file: dict[str, Any], case: dict[str, Any], sdk: Harness) -> None:
    assert file["operation"] == "getVerification"
    verification = file["args"]["verification"]
    with respx.mock(base_url=API, assert_all_called=False) as router:
        route = router.get(f"/verifications/{verification}").mock(
            return_value=fixture_response(case["response"])
        )
        with pytest.raises(ProofAgeError) as raised:
            sdk.call(lambda c: c.verifications.get(verification), retry_attempts=1)
        assert route.call_count == 1
    assert_error(raised.value, case["expect"])


def run_error_transport(file: dict[str, Any], case: dict[str, Any], sdk: Harness) -> None:
    assert file["operation"] == "getVerification"
    verification = file["args"]["verification"]
    cause: Exception = (
        httpx.ConnectError("connection refused")
        if case["transport"] == "not_sent"
        else httpx.ReadTimeout("timed out")
    )
    with respx.mock(base_url=API, assert_all_called=False) as router:
        router.get(f"/verifications/{verification}").mock(side_effect=cause)
        with pytest.raises(ProofAgeError) as raised:
            sdk.call(lambda c: c.verifications.get(verification), retry_attempts=1)
    assert_error(raised.value, case["expect"])
    assert raised.value.__cause__ is cause


# --- operations ---------------------------------------------------------------------------------


def _download_media(client: Any, args: dict[str, str], key: str | None) -> Any:
    if isinstance(client, AsyncProofAge):

        async def consume() -> None:
            async with client.verifications.download_media(
                args["verification"], args["media"]
            ) as chunks:
                async for _ in chunks:
                    pass

        return consume()
    with client.verifications.download_media(args["verification"], args["media"]) as chunks:
        for _ in chunks:
            pass
    return None


CALLS: dict[str, Callable[[Any, dict[str, str], str | None], Any]] = {
    "getVerification": lambda c, a, key: c.verifications.get(a["verification"]),
    "createVerification": lambda c, a, key: c.verifications.create(idempotency_key=key),
    "submitVerification": lambda c, a, key: c.verifications.submit(a["verification"]),
    "deleteWebhookSubscription": lambda c, a, key: c.webhook_subscriptions.delete(
        a["subscription"]
    ),
    "erasePersonalData": lambda c, a, key: c.verifications.erase_personal_data(
        a["verification"], reason_code="test_data"
    ),
    "downloadVerificationMedia": _download_media,
}
"""Each public operation of the fixtures as a call on either client (the async client's call
returns an awaitable, which `Harness.call` awaits)."""


# --- retries ------------------------------------------------------------------------------------


def _resend_gaps(method: str, steps: list[dict[str, Any]], requests: int) -> set[int]:
    """The request indexes that are an uncounted resend: the request after the first 401
    `REPLAYED_REQUEST` (not on a GET) and the one after the first 401 `TIMESTAMP_OUT_OF_RANGE`
    that carries a parseable `Date`."""
    used: set[str] = set()
    gaps: set[int] = set()
    for index, step in enumerate(steps[: requests - 1]):
        response = step.get("response")
        if response is None or response["status"] != 401:
            continue
        code = json.loads(response["body"]).get("error", {}).get("code")
        dated = any(
            name.lower() == "date" and email.utils.parsedate_to_datetime(value) is not None
            for name, value in response["headers"].items()
        )
        if code == "REPLAYED_REQUEST" and method != "GET":
            kind = "replay"
        elif code == "TIMESTAMP_OUT_OF_RANGE" and dated:
            kind = "timestamp"
        else:
            continue
        if kind not in used:
            used.add(kind)
            gaps.add(index + 1)
    return gaps


def run_retry_sequence(file: dict[str, Any], case: dict[str, Any], sdk: Harness) -> None:
    operation = file["operations"][case["operation"]]
    config = {**file["defaults"], **case.get("config", {})}
    steps: list[dict[str, Any]] = case["steps"]
    requests: list[httpx.Request] = []
    gaps: list[float] = []
    seen_sleeps = 0.0

    def answer(request: httpx.Request) -> httpx.Response:
        nonlocal seen_sleeps
        slept = sum(sdk.sleeps)
        gaps.append(slept - seen_sleeps)
        seen_sleeps = slept
        index = len(requests)
        requests.append(request)
        assert index < len(steps), f"request {index + 1} has no step: the SDK made too many"
        step = steps[index]
        if "response" in step:
            return fixture_response(step["response"])
        if step.get("success"):
            return fixture_response(operation["success"])
        if step["transport"] == "not_sent":
            raise httpx.ConnectError("connection refused", request=request)
        raise httpx.ReadTimeout("timed out", request=request)

    def call(client: Any) -> Any:
        return CALLS[case["operation"]](client, operation["args"], case.get("idempotency_key"))

    options = {
        "secret_key": file.get("secret", "vector-secret-2026"),
        "retry_attempts": config["max_attempts"],
        "retry_after_cap": config["retry_after_cap"],
    }
    outcome = case["expect"]["outcome"]
    with respx.mock(assert_all_called=False) as router:
        router.route().mock(side_effect=answer)
        if outcome["result"] == "success":
            sdk.call(call, **options)
        else:
            with pytest.raises(ProofAgeError) as raised:
                sdk.call(call, **options)
            assert_error(raised.value, {k: v for k, v in outcome.items() if k != "result"})

    expect = case["expect"]
    assert len(requests) == expect["attempts"]
    method = operation["method"]
    resends = _resend_gaps(method, steps, len(requests))
    recorded = [wait for index, wait in enumerate(gaps) if index > 0 and index not in resends]
    assert len(recorded) == len(expect["waits"]), (recorded, expect["waits"])
    for wait, wanted in zip(recorded, expect["waits"], strict=True):
        if wanted == "backoff":
            assert wait > 0
        elif method == "GET":
            assert wait == pytest.approx(wanted)
        else:
            assert wanted - 1e-9 <= wait <= wanted + 1.1

    previous = 0
    for request in requests:
        assert request.headers["X-HMAC-Signature"]
        timestamp = int(request.headers["X-Timestamp"])
        assert timestamp > previous, "each attempt is signed again with a later timestamp"
        previous = timestamp
    keys = {request.headers.get("Idempotency-Key") for request in requests}
    if operation["keyed"]:
        assert len(keys) == 1 and None not in keys
        if "idempotency_key" in case:
            assert keys == {case["idempotency_key"]}
    else:
        assert keys == {None}


# --- pagination ---------------------------------------------------------------------------------


def _decoded_query(request: httpx.Request) -> dict[str, str]:
    """The query as the fixtures write it: percent-decoded, `+` literal (not form decoding)."""
    query = request.url.query.decode("ascii")
    pairs = (part.partition("=") for part in query.split("&") if part)
    return {unquote(name): unquote(value) for name, _, value in pairs}


def run_pagination_iterate(file: dict[str, Any], case: dict[str, Any], sdk: Harness) -> None:
    assert file["operation"] == "listVerifications"
    params: dict[str, Any] = dict(case["params"])
    if "limit" in params:
        params["limit"] = int(params["limit"])
    take: int | None = case["take"]
    requests: list[httpx.Request] = []

    def page(index: int) -> httpx.Response:
        item = case["pages"][index]
        data = [{**file["item_template"], "id": identifier} for identifier in item["ids"]]
        return httpx.Response(
            200, content=json.dumps({"data": data, "next_cursor": item["next_cursor"]}).encode()
        )

    def answer(request: httpx.Request) -> httpx.Response:
        assert len(requests) < len(case["pages"]), "the SDK asked for a page that is not there"
        requests.append(request)
        return page(len(requests) - 1)

    def consume(client: Any) -> Any:
        if isinstance(client, AsyncProofAge):

            async def collect() -> list[str]:
                found: list[str] = []
                async with aclosing(client.verifications.iterate(**params)) as items:
                    async for verification in items:
                        found.append(verification.id)
                        if take is not None and len(found) >= take:
                            break
                return found

            return collect()
        items = client.verifications.iterate(**params)
        return [v.id for v in (items if take is None else itertools.islice(items, take))]

    with respx.mock(assert_all_called=False) as router:
        router.route().mock(side_effect=answer)
        found = sdk.call(consume)
    assert found == case["expect"]["ids"]
    assert len(requests) == len(case["expect"]["queries"])
    for request, wanted in zip(requests, case["expect"]["queries"], strict=True):
        assert request.method == "GET"
        assert request.url.path == "/v1/verifications"
        assert _decoded_query(request) == wanted


# --- paths --------------------------------------------------------------------------------------

SENT_AS_IS = {"a UUID is sent as is", "letters, digits, hyphen and underscore are sent as is"}
"""The ids this SDK sends: it refuses every id outside `[A-Za-z0-9_-]` (the standard allows it
wherever a case says `may_reject`), so a loosening of `path_segment` shows up as a failure."""


def run_path_segment(file: dict[str, Any], case: dict[str, Any], sdk: Harness) -> None:
    operation = file["operations"][case["operation"]]
    retry = load("retry.json")["operations"]
    success = retry.get(case["operation"], {}).get("success")
    requests: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return fixture_response(success) if success else httpx.Response(200, content=b"x")

    expect = case["expect"]
    refused = False
    with respx.mock(assert_all_called=False) as router:
        router.route().mock(side_effect=answer)
        try:
            sdk.call(
                lambda c: CALLS[case["operation"]](c, case["args"], None),
                secret_key=file["secret"],
                retry_attempts=1,
            )
        except ValueError:
            refused = True
    if expect.get("rejected") or (expect.get("may_reject") and refused):
        assert refused and requests == []
        assert expect.get("rejected") or case["name"] not in SENT_AS_IS
        return
    assert not refused
    assert len(requests) == 1
    request = requests[0]
    assert request.method == operation["method"]
    assert request.url.raw_path.decode("ascii") == expect["path"]
    mac = hmac.new(
        file["secret"].encode(),
        f"{request.headers['X-Timestamp']}.{operation['method']}{expect['path']}".encode(),
        hashlib.sha256,
    )
    assert request.headers["X-HMAC-Signature"] == mac.hexdigest()
    assert case["name"] in SENT_AS_IS or not expect.get("may_reject"), "this SDK refuses it"


# --- webhooks -----------------------------------------------------------------------------------


def run_webhook_verify(file: dict[str, Any], case: dict[str, Any], sdk: Harness) -> None:
    expect = case["expect"]

    def verify() -> Any:
        return verify_webhook(
            case["body"].encode("utf-8"),
            case["headers"],
            api_key=file["api_key"],
            secret_key=file["secret"],
            tolerance=case.get("tolerance", file["tolerance"]),
            now=case["now"],
        )

    if not expect["valid"]:
        with pytest.raises(ProofAgeError) as raised:
            verify()
        assert isinstance(raised.value, WebhookVerificationError)
        assert raised.value.code == expect["code"]
        return
    event = verify()
    wanted = expect["event"]
    for name in ("verification_id", "event", "status", "reason", "delivery_id"):
        assert getattr(event, name) == wanted[name], name
    known = {"event": WebhookEventType, "status": VerificationStatus, "reason": Reason}
    for name in expect.get("unknown", []):
        value = getattr(event, name)
        assert isinstance(value, str)
        assert not isinstance(value, known[name])


def run_webhook_sign(file: dict[str, Any], case: dict[str, Any], sdk: Harness) -> None:
    secret = file["secret"]
    signed = sign_webhook(
        case["payload"],
        api_key=file["api_key"],
        secret_key=secret,
        timestamp=case["timestamp"],
        delivery_id=case.get("delivery_id"),
    )
    assert json.loads(signed.body) == case["payload"]
    mac = hmac.new(
        secret.encode("utf-8"), f"{case['timestamp']}.".encode() + signed.body, hashlib.sha256
    )
    assert signed.headers["X-HMAC-Signature"] == mac.hexdigest()
    assert signed.headers["X-Timestamp"] == str(case["timestamp"])
    assert signed.headers["X-Auth-Client"] == file["api_key"]
    delivery = signed.headers["X-ProofAge-Webhook-Delivery-Id"]
    assert delivery
    if "delivery_id" in case:
        assert delivery == case["delivery_id"]
    event = verify_webhook(
        signed.body,
        signed.headers,
        api_key=file["api_key"],
        secret_key=secret,
        now=case["timestamp"],
    )
    assert event.delivery_id == delivery


RUNNERS: dict[str, Runner] = {
    "pagination.iterate": run_pagination_iterate,
    "retry.sequence": run_retry_sequence,
    "path.segment": run_path_segment,
    "webhook.verify": run_webhook_verify,
    "webhook.sign": run_webhook_sign,
    "error.response": run_error_response,
    "error.transport": run_error_transport,
    "hmac.request": run_hmac_request,
    "hmac.multipart": run_hmac_request,
    "hmac.timestamped": run_hmac_timestamped,
    "hmac.webhook": run_hmac_webhook,
}

SKIPS: dict[str, str] = {}
"""Kinds of the manifest this SDK does not implement, each with its reason. A SHOULD feature only
(`pagination.iterate`); the SDK implements all of them, so this is empty."""


def run_case(file: dict[str, Any], case: dict[str, Any], sdk: Harness) -> None:
    """Dispatch on the case's kind; a kind the table does not know fails."""
    kind = case.get("kind")
    runner = RUNNERS.get(kind) if isinstance(kind, str) else None
    if runner is not None:
        runner(file, case, sdk)
    else:
        pytest.fail(f"unknown fixture kind {kind!r}")


# --- a small JSON Schema validator for the vendored schemas ---------------------------------------


def schema_errors(
    schema: dict[str, Any], value: Any, root: dict[str, Any], where: str = "$"
) -> list[str]:
    """The subset of JSON Schema the standard's schemas use."""
    problems: list[str] = []
    if "$ref" in schema:
        target: Any = root
        for part in schema["$ref"].removeprefix("#/").split("/"):
            target = target[part]
        problems += schema_errors(target, value, root, where)
    if "oneOf" in schema:
        matching = [s for s in schema["oneOf"] if not schema_errors(s, value, root, where)]
        if len(matching) != 1:
            problems.append(f"{where}: matches {len(matching)} of oneOf")
    kind = schema.get("type")
    checks: dict[str, Callable[[Any], bool]] = {
        "object": lambda v: isinstance(v, dict),
        "array": lambda v: isinstance(v, list),
        "string": lambda v: isinstance(v, str),
        "integer": lambda v: isinstance(v, int) and not isinstance(v, bool),
        "number": lambda v: isinstance(v, (int, float)) and not isinstance(v, bool),
        "boolean": lambda v: isinstance(v, bool),
        "null": lambda v: v is None,
    }
    if kind is not None:
        kinds = kind if isinstance(kind, list) else [kind]
        if not any(checks[k](value) for k in kinds):
            return [*problems, f"{where}: expected {kind}"]
    if "const" in schema and value != schema["const"]:
        problems.append(f"{where}: expected {schema['const']!r}")
    if "enum" in schema and value not in schema["enum"]:
        problems.append(f"{where}: not one of {schema['enum']}")
    if isinstance(value, str):
        if len(value) < schema.get("minLength", 0):
            problems.append(f"{where}: too short")
        if "pattern" in schema and not re.search(schema["pattern"], value):
            problems.append(f"{where}: does not match {schema['pattern']}")
    is_number = isinstance(value, (int, float)) and not isinstance(value, bool)
    if is_number and value < schema.get("minimum", float("-inf")):
        problems.append(f"{where}: below the minimum")
    if isinstance(value, list):
        if len(value) < schema.get("minItems", 0):
            problems.append(f"{where}: too few items")
        if "items" in schema:
            for index, item in enumerate(value):
                problems += schema_errors(schema["items"], item, root, f"{where}[{index}]")
    if isinstance(value, dict):
        properties = schema.get("properties", {})
        for name in schema.get("required", []):
            if name not in value:
                problems.append(f"{where}: missing {name}")
        for name, item in value.items():
            if name in properties:
                problems += schema_errors(properties[name], item, root, f"{where}.{name}")
            elif isinstance(schema.get("additionalProperties"), dict):
                problems += schema_errors(
                    schema["additionalProperties"], item, root, f"{where}.{name}"
                )
            elif schema.get("additionalProperties") is False:
                problems.append(f"{where}: unexpected {name}")
    return problems


def test_the_schema_validator_checks_the_keywords_next_to_oneof_and_ref() -> None:
    schema = {
        "oneOf": [{"type": "string"}, {"type": "integer"}],
        "minLength": 3,
        "$defs": {"n": {"type": "string"}},
    }
    assert schema_errors(schema, "abc", schema) == []
    assert schema_errors(schema, "ab", schema) == ["$: too short"]
    assert schema_errors(schema, 1.5, schema)
    ref = {"$ref": "#/$defs/n", "minLength": 2, "$defs": {"n": {"type": "string"}}}
    assert schema_errors(ref, "x", ref) == ["$: too short"]
    assert schema_errors(ref, "xy", ref) == []


def read_schema(name: str) -> dict[str, Any]:
    data: dict[str, Any] = json.loads((STANDARD / "schemas" / name).read_text(encoding="utf-8"))
    return data


# --- integrity ----------------------------------------------------------------------------------


def test_vendored_files_match_the_manifest() -> None:
    listed = set(MANIFEST["files"])
    for name, entry in MANIFEST["files"].items():
        data = (STANDARD / name).read_bytes()
        assert hashlib.sha256(data).hexdigest() == entry["sha256"], name
    present = {
        path.relative_to(STANDARD).as_posix() for path in STANDARD.rglob("*") if path.is_file()
    }
    assert present == listed | {"manifest.json"}


def test_the_manifest_is_valid_against_its_schema() -> None:
    schema = read_schema("manifest.schema.json")
    assert schema_errors(schema, MANIFEST, schema) == []


def test_every_fixture_is_valid_against_its_schema() -> None:
    for path, entry in MANIFEST["files"].items():
        if "kinds" not in entry:
            continue
        name = path.removeprefix("fixtures/")
        schema = read_schema(name.replace(".json", ".schema.json"))
        assert schema_errors(schema, load(name), schema) == [], name


def test_the_vendored_standard_is_version_1() -> None:
    assert MANIFEST["standard"] == "1"


def test_case_names_are_unique_within_a_kind() -> None:
    names = [(file, case["kind"], case["name"]) for file, _, case in all_cases()]
    assert len(names) == len(set(names))


def test_the_dispatch_table_is_the_manifest_kinds_minus_the_named_skips() -> None:
    assert not set(SKIPS) - manifest_kinds()
    assert not set(RUNNERS) & set(SKIPS)
    assert set(RUNNERS) == manifest_kinds() - set(SKIPS)


def test_every_case_has_a_kind_the_dispatch_table_knows() -> None:
    table = set(RUNNERS)
    assert {case["kind"] for _, _, case in all_cases()} <= table | set(SKIPS)


def test_an_unknown_kind_fails() -> None:
    with pytest.raises(pytest.fail.Exception, match=r"unknown fixture kind 'x\.unknown-kind'"):
        run_case({}, {"kind": "x.unknown-kind", "name": "unknown kind"}, Harness("sync"))


def test_agents_md_contains_the_shared_paragraphs() -> None:
    agents = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
    for path in MANIFEST["files"]:
        if path.startswith("shared/"):
            text = (STANDARD / path).read_text(encoding="utf-8")
            assert text.removesuffix("\n") in agents, path


def test_the_standard_version_is_declared() -> None:
    sentence = f"Implements ProofAge SDK standard v{MANIFEST['standard']}"
    link = f"https://github.com/ProofAge/sdk-standard/tree/v{MANIFEST['standard']}"
    for name in ("README.md", "AGENTS.md", "CLAUDE.md"):
        if not (ROOT / name).exists():
            # CLAUDE.md is not in the sdist, whose own test run has to pass.
            assert name == "CLAUDE.md", f"{name} must ship"
            continue
        text = (ROOT / name).read_text(encoding="utf-8")
        assert sentence in text and link in text, name


def test_the_drift_workflow_is_weekly_and_runs_the_check() -> None:
    path = ROOT / ".github" / "workflows" / "drift.yml"
    if not path.exists():
        pytest.skip(".github is not in the sdist")
    workflow = path.read_text(encoding="utf-8")
    assert "schedule:" in workflow and "cron:" in workflow
    assert "scripts/sync_spec.py --check" in workflow


def test_gitattributes_pin_the_bytes() -> None:
    path = ROOT / ".gitattributes"
    if not path.exists():
        pytest.skip(".gitattributes is not in the sdist")
    lines = path.read_text(encoding="utf-8").splitlines()
    for line in (
        "tests/sdk-standard/** -text",
        "AGENTS.md text eol=lf",
        "src/proofage/_facts.py text eol=lf",
    ):
        assert line in lines


Item = tuple[str, dict[str, Any], dict[str, Any]]
PURE_PREFIXES = ("hmac.", "webhook.")
"""Kinds that call no client run once; every other kind runs on the sync and async clients."""


def _case_id(item: Item) -> str:
    return f"{item[0]}:{item[2]['kind']}:{item[2]['name']}"


def _is_pure(item: Item) -> bool:
    return item[2]["kind"].startswith(PURE_PREFIXES)


@pytest.mark.parametrize("item", [i for i in all_cases() if _is_pure(i)], ids=_case_id)
def test_case(item: Item) -> None:
    _file, data, case = item
    run_case(data, case, Harness("sync"))


@pytest.mark.parametrize("item", [i for i in all_cases() if not _is_pure(i)], ids=_case_id)
def test_client_case(item: Item, sdk: Harness) -> None:
    _file, data, case = item
    run_case(data, case, sdk)
