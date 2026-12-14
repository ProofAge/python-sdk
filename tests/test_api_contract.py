from __future__ import annotations

import inspect
import json
from dataclasses import dataclass
from importlib import resources
from pathlib import Path
from typing import Any, Literal, get_args, get_origin, get_type_hints

import pytest
from pydantic import BaseModel

from proofage import FILTERABLE_STATUSES, SUBSCRIBABLE_STATUSES
from proofage.models import (
    AcceptConsentResult,
    AgeEstimation,
    BlockFaceReasonCode,
    ConsentInfo,
    CreatedVerification,
    DocumentGender,
    DocumentResultType,
    ErasureReasonCode,
    OutcomeDocument,
    Reauth,
    Verification,
    VerificationDocument,
    VerificationList,
    VerificationOutcome,
    WebhookSubscription,
    WebhookSubscriptionList,
    WorkspaceInfo,
)
from proofage.resources.verifications import AsyncVerifications, Verifications
from proofage.resources.webhook_subscriptions import (
    AsyncWebhookSubscriptions,
    WebhookSubscriptions,
)
from proofage.resources.workspace import AsyncWorkspace, Workspace

SPEC: dict[str, Any] = json.loads(
    resources.files("proofage").joinpath("openapi.json").read_text(encoding="utf-8")
)
AGENTS = (Path(__file__).parent.parent / "AGENTS.md").read_text(encoding="utf-8")


@dataclass(frozen=True)
class Operation:
    method: str
    path: str
    request: tuple[str, ...]
    model: type[BaseModel] | None
    response_status: str | None = None
    query: tuple[str, ...] = ()


OPERATIONS: dict[str, Operation] = {
    "workspace.get": Operation("GET", "/workspace", (), WorkspaceInfo),
    "workspace.consent": Operation("GET", "/consent", (), ConsentInfo),
    "verifications.create": Operation(
        "POST",
        "/verifications",
        (
            "callback_url",
            "external_id",
            "external_metadata",
            "metadata",
            "reference_verification_id",
        ),
        CreatedVerification,
        "201",
    ),
    "verifications.list": Operation(
        "GET",
        "/verifications",
        (),
        VerificationList,
        query=("status", "external_id", "limit", "cursor"),
    ),
    "verifications.iterate": Operation(
        "GET",
        "/verifications",
        (),
        VerificationList,
        query=("status", "external_id", "limit", "cursor"),
    ),
    "verifications.get": Operation("GET", "/verifications/{verification}", (), Verification),
    "verifications.accept_consent": Operation(
        "POST",
        "/verifications/{verification}/consent",
        ("consent_version_id", "text_sha256"),
        AcceptConsentResult,
    ),
    "verifications.upload_media": Operation(
        "POST",
        "/verifications/{verification}/media",
        ("file", "type", "side", "document"),
        None,
    ),
    "verifications.submit": Operation("POST", "/verifications/{verification}/submit", (), None),
    "verifications.document": Operation(
        "GET", "/verifications/{verification}/document", (), VerificationDocument
    ),
    "verifications.download_media": Operation(
        "GET", "/verifications/{verification}/media/{media}", (), None
    ),
    "verifications.download_media_to": Operation(
        "GET", "/verifications/{verification}/media/{media}", (), None
    ),
    "verifications.estimation": Operation(
        "GET", "/verifications/{verification}/estimation", (), AgeEstimation
    ),
    "verifications.block_face": Operation(
        "POST", "/verifications/{verification}/blocked-face", ("reason", "reason_code"), None
    ),
    "verifications.erase_personal_data": Operation(
        "DELETE",
        "/verifications/{verification}/personal-data",
        ("reason", "reason_code"),
        Verification,
    ),
    "verifications.set_test_outcome": Operation(
        "POST",
        "/verifications/{verification}/test-outcome",
        ("status", "reason", "document"),
        Verification,
    ),
    "webhook_subscriptions.create": Operation(
        "POST",
        "/webhook-subscriptions",
        ("url", "statuses", "include_document_data"),
        WebhookSubscription,
        "201",
    ),
    "webhook_subscriptions.list": Operation(
        "GET", "/webhook-subscriptions", (), WebhookSubscriptionList
    ),
    "webhook_subscriptions.delete": Operation(
        "DELETE", "/webhook-subscriptions/{subscription}", (), None
    ),
}

SYNC = {
    "workspace": Workspace,
    "verifications": Verifications,
    "webhook_subscriptions": WebhookSubscriptions,
}
ASYNC = {
    "workspace": AsyncWorkspace,
    "verifications": AsyncVerifications,
    "webhook_subscriptions": AsyncWebhookSubscriptions,
}


def schema_properties(schema: Any) -> list[str]:
    """Top-level property names, resolving $ref and merging allOf/anyOf/oneOf."""
    if not isinstance(schema, dict):
        return []
    if "$ref" in schema:
        name = schema["$ref"].rsplit("/", 1)[-1]
        return schema_properties(SPEC["components"]["schemas"][name])
    names: list[str] = []
    for combinator in ("allOf", "anyOf", "oneOf"):
        for sub in schema.get(combinator, []):
            names += schema_properties(sub)
    names += list(schema.get("properties", {}))
    return sorted(set(names))


def request_properties(op: Operation) -> list[str]:
    content = SPEC["paths"][op.path][op.method.lower()].get("requestBody", {}).get("content", {})
    schema = (content.get("application/json") or content.get("multipart/form-data") or {}).get(
        "schema", {}
    )
    return schema_properties(schema)


def response_properties(op: Operation) -> list[str]:
    responses = SPEC["paths"][op.path][op.method.lower()].get("responses", {})
    for code, response in responses.items():
        if not code.startswith("2") or (op.response_status and code != op.response_status):
            continue
        schema = response.get("content", {}).get("application/json", {}).get("schema")
        if schema:
            return schema_properties(schema)
    return []


def method(name: str, surface: dict[str, type]) -> Any:
    resource, attribute = name.split(".")
    return getattr(surface[resource], attribute)


def test_every_sdk_operation_exists_in_the_spec() -> None:
    for name, op in OPERATIONS.items():
        assert op.method.lower() in SPEC["paths"].get(op.path, {}), f"{name}: {op.method} {op.path}"


def test_every_spec_operation_is_covered() -> None:
    mapped = {(op.method, op.path) for op in OPERATIONS.values()}
    for path, methods in SPEC["paths"].items():
        for verb in methods:
            assert (verb.upper(), path) in mapped, f"no SDK method covers {verb.upper()} {path}"


@pytest.mark.parametrize("name", [n for n, op in OPERATIONS.items() if op.request])
def test_request_fields_match_the_spec(name: str) -> None:
    op = OPERATIONS[name]
    assert request_properties(op) == sorted(op.request)
    parameters = inspect.signature(method(name, SYNC)).parameters
    assert set(op.request) <= set(parameters), f"{name} is missing a request field"


def query_parameters(op: Operation) -> list[str]:
    parameters = SPEC["paths"][op.path][op.method.lower()].get("parameters", [])
    return sorted(p["name"] for p in parameters if p.get("in") == "query")


@pytest.mark.parametrize("name", list(OPERATIONS))
def test_query_parameters_match_the_spec(name: str) -> None:
    op = OPERATIONS[name]
    assert query_parameters(op) == sorted(op.query)
    parameters = inspect.signature(method(name, SYNC)).parameters
    assert set(op.query) <= set(parameters), f"{name} is missing a query parameter"


@pytest.mark.parametrize("name", list(OPERATIONS))
def test_sync_and_async_surfaces_match(name: str) -> None:
    sync_params = list(inspect.signature(method(name, SYNC)).parameters)
    async_params = list(inspect.signature(method(name, ASYNC)).parameters)
    assert sync_params == async_params


def test_response_models_match_the_spec_where_it_describes_them() -> None:
    checked = []
    for name, op in OPERATIONS.items():
        properties = response_properties(op)
        if not properties or op.model is None:
            continue
        assert sorted(op.model.model_fields) == properties, f"response fields for {name}"
        checked.append(name)
    assert sorted(checked) == [
        "verifications.accept_consent",
        "verifications.create",
        "verifications.document",
        "verifications.erase_personal_data",
        "verifications.estimation",
        "verifications.get",
        "verifications.iterate",
        "verifications.list",
        "verifications.set_test_outcome",
        "webhook_subscriptions.create",
        "webhook_subscriptions.list",
        "workspace.consent",
        "workspace.get",
    ]


def test_calls_resolving_to_none_have_no_json_body() -> None:
    for name in ("verifications.upload_media", "verifications.submit", "verifications.block_face"):
        op = OPERATIONS[name]
        responses = SPEC["paths"][op.path][op.method.lower()]["responses"]
        for code, response in responses.items():
            if code.startswith("2"):
                assert "application/json" not in response.get("content", {}), f"{name} {code}"


def test_agents_md_documents_every_endpoint() -> None:
    for op in OPERATIONS.values():
        heading = f"### {op.method} {op.path} "
        assert heading in AGENTS, f"AGENTS.md has no section for {op.method} {op.path}"


def test_reason_codes_match_the_api() -> None:
    op = OPERATIONS["verifications.block_face"]
    schema = SPEC["paths"][op.path]["post"]["requestBody"]["content"]["application/json"]["schema"]

    def find_enum(node: Any) -> list[str] | None:
        if isinstance(node, dict):
            if "$ref" in node:
                return find_enum(SPEC["components"]["schemas"][node["$ref"].rsplit("/", 1)[-1]])
            if "enum" in node:
                return list(node["enum"])
            for key in ("allOf", "anyOf", "oneOf"):
                for sub in node.get(key, []):
                    found = find_enum(sub)
                    if found:
                        return found
            reason = node.get("properties", {}).get("reason_code")
            if reason is not None:
                return find_enum(reason)
        return None

    assert sorted(find_enum(schema) or []) == sorted(code.value for code in BlockFaceReasonCode)


def request_enum(path: str, method_name: str, field: str) -> list[str]:
    body = SPEC["paths"][path][method_name]["requestBody"]["content"]["application/json"]
    name = body["schema"]["$ref"].rsplit("/", 1)[-1]
    schema = SPEC["components"]["schemas"][name]["properties"][field]
    return sorted(schema.get("items", schema)["enum"])


def test_erasure_reason_codes_match_the_api() -> None:
    body = SPEC["components"]["schemas"]["ErasePersonalDataRequest"]["properties"]["reason_code"]
    enum = SPEC["components"]["schemas"][body["$ref"].rsplit("/", 1)[-1]]["enum"]
    assert enum == [code.value for code in ErasureReasonCode]


def test_test_outcomes_match_the_api() -> None:
    enum = request_enum("/verifications/{verification}/test-outcome", "post", "status")
    assert enum == sorted(outcome.value for outcome in VerificationOutcome)


def test_the_test_outcome_document_matches_the_api() -> None:
    schema = SPEC["components"]["schemas"]["SetTestVerificationOutcomeRequest"]
    properties = schema["properties"]["document"]["properties"]
    assert sorted(OutcomeDocument.__annotations__) == sorted(properties)
    for field, enum in (("type", DocumentResultType), ("gender", DocumentGender)):
        values = [value for value in properties[field]["enum"] if value is not None]
        assert values == [member.value for member in enum]
        hint = get_type_hints(OutcomeDocument)[field]
        literal = next(arg for arg in get_args(hint) if get_origin(arg) is Literal)
        assert list(get_args(literal)) == values


def test_subscription_statuses_are_the_subscribable_ones() -> None:
    enum = request_enum("/webhook-subscriptions", "post", "statuses")
    assert enum == sorted(status.value for status in SUBSCRIBABLE_STATUSES)


def test_list_status_filter_names_only_known_statuses() -> None:
    parameter = next(
        p for p in SPEC["paths"]["/verifications"]["get"]["parameters"] if p["name"] == "status"
    )
    for status in FILTERABLE_STATUSES:
        assert f"`{status.value}`" in parameter["description"]


def test_the_reauth_block_is_described_as_the_models_have_it() -> None:
    fields = ["reference_verification_id", "reference_verified_at"]
    schema = SPEC["paths"]["/verifications/{verification}"]["get"]["responses"]["200"]["content"][
        "application/json"
    ]["schema"]
    assert schema["properties"]["reauth"]["type"] == "object"
    assert list(schema["properties"]["reauth"]["properties"]) == fields
    assert "reauth" not in schema["required"], "reauth is on re-verifications only"
    assert sorted(Reauth.model_fields) == sorted(fields)

    webhook = SPEC["webhooks"]["verificationDecision"]["post"]["requestBody"]["content"][
        "application/json"
    ]["schema"]
    assert list(webhook["properties"]["reauth"]["properties"]) == fields


def test_the_refusals_of_a_face_reverification_are_documented_on_create() -> None:
    responses = SPEC["paths"]["/verifications"]["post"]["responses"]
    assert "MISSING_SIGNATURE" in json.dumps(responses["401"])
    assert "REFERENCE_VERIFICATION_NOT_FOUND" in json.dumps(responses["404"])
    for code in ("REFERENCE_NOT_APPROVED", "REFERENCE_NOT_SUPPORTED", "REFERENCE_UNAVAILABLE"):
        assert code in json.dumps(responses["422"])
    assert "REAUTH_RATE_LIMITED" in json.dumps(responses["429"])


def test_idempotency_key_is_a_header_of_exactly_the_create_operations() -> None:
    keyed = set()
    for path, methods in SPEC["paths"].items():
        for verb, operation in methods.items():
            parameters = operation.get("parameters", [])
            headers = [p["name"] for p in parameters if p.get("in") == "header"]
            if "Idempotency-Key" in headers:
                keyed.add((verb.upper(), path))
    assert keyed == {("POST", "/verifications"), ("POST", "/webhook-subscriptions")}
    for name in ("verifications.create", "webhook_subscriptions.create"):
        assert "idempotency_key" in inspect.signature(method(name, SYNC)).parameters
        assert "idempotency_key" in inspect.signature(method(name, ASYNC)).parameters
