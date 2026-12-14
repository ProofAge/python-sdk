from __future__ import annotations

import hashlib
import hmac
import json
import re
import warnings
from datetime import date
from typing import Any

import httpx
import pytest
import respx

from proofage import AsyncProofAge, ProofAge
from proofage.errors import (
    NotFoundError,
    PermissionDeniedError,
    ProofAgeError,
    RateLimitError,
    ServerError,
    TransportError,
    ValidationError,
)
from proofage.models import (
    AcceptConsentResult,
    AgeEstimation,
    BlockFaceReasonCode,
    CreatedVerification,
    DocumentGender,
    DocumentResultType,
    ErasureReasonCode,
    Verification,
    VerificationDocument,
    VerificationList,
    VerificationOutcome,
    VerificationStatus,
)

from .conftest import API_KEY, NOW, SECRET_KEY, VERIFICATION_ID, Harness
from .test_models import VERIFICATION

VID = VERIFICATION_ID


def sign_raw(canonical: str) -> str:
    """The signature computed here, independently of the SDK's signing module."""
    return hmac.new(SECRET_KEY.encode(), f"{NOW}.{canonical}".encode(), hashlib.sha256).hexdigest()


def body(route: respx.Route) -> Any:
    return json.loads(route.calls.last.request.content)


def test_create_sends_only_what_was_given(sdk: Harness, api: respx.MockRouter) -> None:
    route = api.post("/verifications").respond(201, json=VERIFICATION)
    created = sdk.call(
        lambda c: c.verifications.create(
            external_id="candidate-42", external_metadata={"email": "a@example.com"}
        )
    )
    assert isinstance(created, CreatedVerification)
    assert created.url.endswith("/v/token")
    assert body(route) == {
        "external_id": "candidate-42",
        "external_metadata": {"email": "a@example.com"},
    }


REAUTH = {
    "reference_verification_id": "ver-kyc",
    "reference_verified_at": "2026-05-02T10:14:00+00:00",
}


def test_create_a_face_reverification_sends_the_reference_and_parses_the_reauth_block(
    sdk: Harness, api: respx.MockRouter
) -> None:
    route = api.post("/verifications").respond(201, json={**VERIFICATION, "reauth": REAUTH})
    created = sdk.call(
        lambda c: c.verifications.create(
            external_id="student-42", reference_verification_id="ver-kyc"
        )
    )
    assert body(route) == {"external_id": "student-42", "reference_verification_id": "ver-kyc"}
    assert route.calls.last.request.headers["X-HMAC-Signature"]
    assert created.reauth is not None
    assert created.reauth.reference_verification_id == "ver-kyc"
    assert created.reauth.reference_verified_at is not None
    assert not hasattr(created.reauth, "similarity")


def test_a_verification_without_reauth_has_none(sdk: Harness, api: respx.MockRouter) -> None:
    api.post("/verifications").respond(201, json=VERIFICATION)
    assert sdk.call(lambda c: c.verifications.create()).reauth is None


@pytest.mark.parametrize(
    ("status", "code", "error"),
    [
        (404, "REFERENCE_VERIFICATION_NOT_FOUND", NotFoundError),
        (422, "REFERENCE_NOT_APPROVED", ValidationError),
        (422, "REFERENCE_NOT_SUPPORTED", ValidationError),
        (422, "REFERENCE_UNAVAILABLE", ValidationError),
    ],
)
def test_a_refused_face_reverification_raises_with_its_code(
    sdk: Harness, api: respx.MockRouter, status: int, code: str, error: type[ProofAgeError]
) -> None:
    route = api.post("/verifications").respond(
        status, json={"error": {"code": code, "message": "Refused."}}
    )
    with pytest.raises(error) as caught:
        sdk.call(lambda c: c.verifications.create(reference_verification_id="ver-kyc"))
    assert caught.value.status_code == status
    assert caught.value.code == code
    assert route.call_count == 1


def test_the_reauth_rate_limit_raises_at_once_without_retrying(
    sdk: Harness, api: respx.MockRouter
) -> None:
    route = api.post("/verifications").respond(
        429, json={"error": {"code": "REAUTH_RATE_LIMITED", "message": "Too many."}}
    )
    with pytest.raises(RateLimitError) as caught:
        sdk.call(
            lambda c: c.verifications.create(reference_verification_id="ver-kyc"), retry_delay=0
        )
    assert caught.value.code == "REAUTH_RATE_LIMITED"
    assert route.call_count == 1
    assert sdk.sleeps == []


def test_a_plain_429_is_still_retried(sdk: Harness, api: respx.MockRouter) -> None:
    route = api.post("/verifications").mock(
        side_effect=[
            httpx.Response(429, json={"error": {"code": "RATE_LIMIT", "message": "Slow."}}),
            httpx.Response(201, json=VERIFICATION),
        ]
    )
    sdk.call(lambda c: c.verifications.create(), retry_delay=0)
    assert route.call_count == 2


def test_create_with_nothing_sends_no_body(sdk: Harness, api: respx.MockRouter) -> None:
    route = api.post("/verifications").respond(201, json=VERIFICATION)
    sdk.call(lambda c: c.verifications.create())
    assert route.calls.last.request.content == b""


def test_get(sdk: Harness, api: respx.MockRouter) -> None:
    payload = {k: v for k, v in VERIFICATION.items() if k != "url"}
    api.get(f"/verifications/{VID}").respond(200, json=payload)
    verification = sdk.call(lambda c: c.verifications.get(VID))
    assert type(verification) is Verification
    assert verification.external_id == "candidate-42"


def test_accept_consent(sdk: Harness, api: respx.MockRouter) -> None:
    route = api.post(f"/verifications/{VID}/consent").respond(
        200, json={"consent_version_id": 3, "consent_accepted_at": "2026-09-28T12:00:00Z"}
    )
    with pytest.warns(DeprecationWarning, match="camera_permission, in_iframe"):
        result = sdk.call(
            lambda c: c.verifications.accept_consent(
                VID,
                consent_version_id=3,
                text_sha256="ab" * 32,
                camera_permission="granted",
                in_iframe=False,
            )
        )
    assert isinstance(result, AcceptConsentResult)
    assert body(route) == {
        "consent_version_id": 3,
        "text_sha256": "ab" * 32,
        "camera_permission": "granted",
        "in_iframe": False,
    }


def test_submit_returns_none(sdk: Harness, api: respx.MockRouter) -> None:
    route = api.post(f"/verifications/{VID}/submit").respond(200)
    assert sdk.call(lambda c: c.verifications.submit(VID)) is None
    assert route.calls.last.request.content == b""


def test_document(sdk: Harness, api: respx.MockRouter) -> None:
    api.get(f"/verifications/{VID}/document").respond(
        200,
        json={
            "document": {
                "fields": {
                    "first_name": None,
                    "last_name": None,
                    "date_of_birth": None,
                    "document_number": None,
                }
            },
            "media": [],
            "meta": {"attempt_id": "a1"},
        },
    )
    document = sdk.call(lambda c: c.verifications.document(VID))
    assert isinstance(document, VerificationDocument)
    assert document.meta.attempt_id == "a1"


def test_document_kyc_body_parses_all_eleven_fields(sdk: Harness, api: respx.MockRouter) -> None:
    api.get(f"/verifications/{VID}/document").respond(
        200,
        json={
            "document": {
                "type": "passport",
                "issuing_country": "DE",
                "issuing_subdivision": None,
                "fields": {
                    "first_name": "JANE",
                    "middle_name": None,
                    "last_name": "DOE",
                    "date_of_birth": "1990-04-12",
                    "gender": "F",
                    "nationality": "DE",
                    "place_of_birth": "BERLIN",
                    "address": "Rua das Flores 12\n1000-001 LISBOA",
                    "document_number": "X1234567",
                    "issue_date": "2020-04-14",
                    "expiry_date": "2030-04-30",
                },
            },
            "media": [],
            "meta": {"attempt_id": "a1"},
        },
    )
    document = sdk.call(lambda c: c.verifications.document(VID))
    assert document.document.type is DocumentResultType.PASSPORT
    assert document.document.issuing_country == "DE"
    assert document.document.issuing_subdivision is None
    assert document.document.fields.gender is DocumentGender.F
    assert document.document.fields.expiry_date == date(2030, 4, 30)
    assert document.document.fields.middle_name is None
    assert document.document.fields.address == "Rua das Flores 12\n1000-001 LISBOA"


def test_document_age_body_leaves_the_kyc_only_keys_unset(
    sdk: Harness, api: respx.MockRouter
) -> None:
    api.get(f"/verifications/{VID}/document").respond(
        200,
        json={
            "document": {
                "type": "driver_license",
                "issuing_country": "US",
                "issuing_subdivision": "CA",
                "fields": {
                    "first_name": "JEAN",
                    "last_name": "MARTIN",
                    "date_of_birth": None,
                    "document_number": "X4RTBPFW4",
                },
            },
            "media": [],
            "meta": {"attempt_id": None},
        },
    )
    document = sdk.call(lambda c: c.verifications.document(VID))
    assert document.document.issuing_subdivision == "CA"
    fields = document.document.fields
    assert fields.date_of_birth is None
    assert fields.gender is None and fields.expiry_date is None and fields.nationality is None
    assert fields.address is None


def test_document_unknown_type_and_gender_arrive_as_strings(
    sdk: Harness, api: respx.MockRouter
) -> None:
    api.get(f"/verifications/{VID}/document").respond(
        200,
        json={
            "document": {
                "type": "health_card",
                "issuing_country": None,
                "fields": {
                    "first_name": None,
                    "last_name": None,
                    "date_of_birth": None,
                    "document_number": None,
                    "gender": "Z",
                },
            },
            "media": [],
            "meta": {"attempt_id": None},
        },
    )
    document = sdk.call(lambda c: c.verifications.document(VID))
    assert document.document.type == "health_card"
    assert not isinstance(document.document.type, DocumentResultType)
    assert document.document.fields.gender == "Z"


def test_estimation(sdk: Harness, api: respx.MockRouter) -> None:
    api.get(f"/verifications/{VID}/estimation").respond(
        200,
        json={
            "verification_id": VID,
            "attempt_id": None,
            "age_threshold": {"minimum": 18, "passed": False, "confidence": 0.8},
            "gender": {"value": 0, "confidence": 0.9},
        },
    )
    estimation = sdk.call(lambda c: c.verifications.estimation(VID))
    assert isinstance(estimation, AgeEstimation)
    assert estimation.gender is not None and estimation.gender.value == 0


def test_block_face_accepts_the_enum_or_a_string(sdk: Harness, api: respx.MockRouter) -> None:
    route = api.post(f"/verifications/{VID}/blocked-face").respond(204)
    sdk.call(
        lambda c: c.verifications.block_face(
            VID, reason_code=BlockFaceReasonCode.UNDERAGE, reason="Admitted being 15"
        )
    )
    assert body(route) == {"reason_code": "underage", "reason": "Admitted being 15"}
    sdk.call(lambda c: c.verifications.block_face(VID, reason_code="other", reason="x"))
    assert body(route) == {"reason_code": "other", "reason": "x"}


GET_PAYLOAD = {k: v for k, v in VERIFICATION.items() if k != "url"}


def test_list_sends_no_query_without_filters(sdk: Harness, api: respx.MockRouter) -> None:
    route = api.get("/verifications").respond(
        200, json={"data": [GET_PAYLOAD], "next_cursor": "eyJpZCI6MX0"}
    )
    page = sdk.call(lambda c: c.verifications.list())
    assert isinstance(page, VerificationList)
    assert type(page.data[0]) is Verification
    assert page.data[0].status is VerificationStatus.APPROVED
    assert page.next_cursor == "eyJpZCI6MX0"
    request = route.calls.last.request
    assert request.url.query == b""
    assert request.headers["X-HMAC-Signature"] == sign_raw("GET/v1/verifications")


def test_list_signs_the_query_it_sends(sdk: Harness, api: respx.MockRouter) -> None:
    route = api.get("/verifications").respond(200, json={"data": [], "next_cursor": None})
    page = sdk.call(
        lambda c: c.verifications.list(
            status=[VerificationStatus.APPROVED, "declined"],
            external_id="user 42",
            limit=50,
            cursor="eyJpZCI6MX0",
        )
    )
    assert page.data == [] and page.next_cursor is None
    request = route.calls.last.request
    query = "cursor=eyJpZCI6MX0&external_id=user%2042&limit=50&status=approved%2Cdeclined"
    assert request.url.query == query.encode()
    assert request.headers["X-HMAC-Signature"] == sign_raw(f"GET/v1/verifications?{query}")


@pytest.mark.parametrize(
    ("status", "sent"),
    [
        ("review", "review"),
        (VerificationStatus.EXPIRED, "expired"),
        ("approved,declined", "approved%2Cdeclined"),
        (("created",), "created"),
    ],
)
def test_list_takes_one_status_a_list_or_a_comma_string(
    sdk: Harness, api: respx.MockRouter, status: Any, sent: str
) -> None:
    route = api.get("/verifications").respond(200, json={"data": [], "next_cursor": None})
    sdk.call(lambda c: c.verifications.list(status=status))
    assert route.calls.last.request.url.query == f"status={sent}".encode()


def test_list_refuses_an_empty_status_list(api: respx.MockRouter) -> None:
    with (
        ProofAge(api_key=API_KEY, secret_key=SECRET_KEY, base_url="https://api.test") as client,
        pytest.raises(ValueError, match="at least one status"),
    ):
        client.verifications.list(status=[])
    assert not api.calls


def test_list_is_retried_on_5xx(sdk: Harness, api: respx.MockRouter) -> None:
    route = api.get("/verifications").mock(
        side_effect=[
            httpx.Response(502),
            httpx.Response(200, json={"data": [], "next_cursor": None}),
        ]
    )
    sdk.call(lambda c: c.verifications.list(limit=1), retry_delay=0)
    assert route.call_count == 2
    assert route.calls.last.request.url.query == b"limit=1"


ERASED_PAYLOAD = {
    **GET_PAYLOAD,
    "external_id": None,
    "external_metadata": None,
    "erasure": {
        "erased_at": "2026-11-06T12:00:00+00:00",
        "scope": "personal_data",
        "reason": "customer_request",
        "requested_via": "customer",
    },
}
ERASE_PATH = f"/verifications/{VID}/personal-data"


def test_erase_personal_data_sends_a_signed_delete_with_the_reason(
    sdk: Harness, api: respx.MockRouter
) -> None:
    route = api.delete(ERASE_PATH).respond(200, json=ERASED_PAYLOAD)
    verification = sdk.call(
        lambda c: c.verifications.erase_personal_data(
            VID,
            reason_code=ErasureReasonCode.CUSTOMER_REQUEST,
            reason="one-time public demo session",
        )
    )
    assert type(verification) is Verification
    assert verification.erasure is not None
    assert verification.erasure.scope == "personal_data"
    assert verification.erasure.reason == "customer_request"
    assert verification.erasure.requested_via == "customer"
    request = route.calls.last.request
    assert request.method == "DELETE"
    assert request.headers["Content-Type"] == "application/json"
    assert body(route) == {
        "reason_code": "customer_request",
        "reason": "one-time public demo session",
    }
    assert request.headers["X-HMAC-Signature"] == sign_raw(
        f"DELETE/v1{ERASE_PATH}{request.content.decode()}"
    )


def test_erase_personal_data_sends_only_the_reason_code_when_no_reason(
    sdk: Harness, api: respx.MockRouter
) -> None:
    route = api.delete(ERASE_PATH).respond(200, json=ERASED_PAYLOAD)
    sdk.call(lambda c: c.verifications.erase_personal_data(VID, reason_code="test_data"))
    assert route.calls.last.request.content == b'{"reason_code":"test_data"}'


@pytest.mark.parametrize("code", ["VERIFICATION_PROCESSING", "ERASURE_IN_PROGRESS"])
def test_erase_personal_data_is_not_retried_on_409(
    sdk: Harness, api: respx.MockRouter, code: str
) -> None:
    route = api.delete(ERASE_PATH).respond(
        409, headers={"Retry-After": "3"}, json={"error": {"code": code, "message": "Retry."}}
    )
    with pytest.raises(ProofAgeError) as caught:
        sdk.call(
            lambda c: c.verifications.erase_personal_data(VID, reason_code="test_data"),
            retry_delay=0,
        )
    assert caught.value.status_code == 409
    assert caught.value.code == code
    assert route.call_count == 1
    assert sdk.sleeps == []


def test_erase_personal_data_is_not_retried_on_503(sdk: Harness, api: respx.MockRouter) -> None:
    route = api.delete(ERASE_PATH).respond(
        503,
        headers={"Retry-After": "3"},
        json={"error": {"code": "ERASURE_FAILED", "message": "Nothing was erased."}},
    )
    with pytest.raises(ServerError) as caught:
        sdk.call(
            lambda c: c.verifications.erase_personal_data(VID, reason_code="test_data"),
            retry_delay=0,
        )
    assert caught.value.code == "ERASURE_FAILED"
    assert route.call_count == 1


def test_erase_personal_data_is_not_retried_once_sending_began(
    sdk: Harness, api: respx.MockRouter
) -> None:
    route = api.delete(ERASE_PATH).mock(side_effect=httpx.ReadTimeout("slow"))
    with pytest.raises(TransportError):
        sdk.call(
            lambda c: c.verifications.erase_personal_data(VID, reason_code="test_data"),
            retry_delay=0,
        )
    assert route.call_count == 1


def test_erase_personal_data_is_retried_on_429(sdk: Harness, api: respx.MockRouter) -> None:
    route = api.delete(ERASE_PATH).mock(
        side_effect=[
            httpx.Response(429, headers={"Retry-After": "1"}),
            httpx.Response(200, json=ERASED_PAYLOAD),
        ]
    )
    verification = sdk.call(
        lambda c: c.verifications.erase_personal_data(VID, reason_code="test_data"),
        retry_delay=0,
    )
    assert verification.erasure is not None
    assert route.call_count == 2
    assert sdk.sleeps == [1.0]
    first, second = (call.request for call in route.calls)
    assert first.content == second.content
    assert int(second.headers["X-Timestamp"]) > int(first.headers["X-Timestamp"])
    assert first.headers["X-HMAC-Signature"] != second.headers["X-HMAC-Signature"]


def test_erase_personal_data_of_a_verification_not_final(
    sdk: Harness, api: respx.MockRouter
) -> None:
    api.delete(ERASE_PATH).respond(
        422,
        json={"error": {"code": "VERIFICATION_NOT_FINAL", "message": "Not final yet."}},
    )
    with pytest.raises(ValidationError) as caught:
        sdk.call(lambda c: c.verifications.erase_personal_data(VID, reason_code="test_data"))
    assert caught.value.code == "VERIFICATION_NOT_FINAL"


def test_erase_personal_data_with_an_invalid_reason(sdk: Harness, api: respx.MockRouter) -> None:
    api.delete(ERASE_PATH).respond(
        422,
        json={
            "error": {"code": "VALIDATION_ERROR", "message": "The reason field is required."},
            "errors": {"reason": ["The reason field is required when reason code is other."]},
        },
    )
    with pytest.raises(ValidationError) as caught:
        sdk.call(lambda c: c.verifications.erase_personal_data(VID, reason_code="other"))
    assert caught.value.code == "VALIDATION_ERROR"
    assert list(caught.value.errors) == ["reason"]


def test_erase_personal_data_of_another_workspace(sdk: Harness, api: respx.MockRouter) -> None:
    api.delete(ERASE_PATH).respond(
        403,
        json={"error": {"code": "VERIFICATION_MISMATCH", "message": "Not in this workspace."}},
    )
    with pytest.raises(PermissionDeniedError) as caught:
        sdk.call(lambda c: c.verifications.erase_personal_data(VID, reason_code="test_data"))
    assert caught.value.code == "VERIFICATION_MISMATCH"


def test_set_test_outcome(sdk: Harness, api: respx.MockRouter) -> None:
    route = api.post(f"/verifications/{VID}/test-outcome").respond(
        200, json={**GET_PAYLOAD, "status": "resubmission_requested"}
    )
    verification = sdk.call(
        lambda c: c.verifications.set_test_outcome(
            VID, status=VerificationOutcome.RESUBMISSION_REQUESTED, reason="Blurry photo"
        )
    )
    assert type(verification) is Verification
    assert verification.status is VerificationStatus.RESUBMISSION_REQUESTED
    assert body(route) == {"status": "resubmission_requested", "reason": "Blurry photo"}
    sdk.call(lambda c: c.verifications.set_test_outcome(VID, status="approved"))
    assert body(route) == {"status": "approved"}


def test_set_test_outcome_with_a_document(sdk: Harness, api: respx.MockRouter) -> None:
    route = api.post(f"/verifications/{VID}/test-outcome").respond(
        200, json={**GET_PAYLOAD, "status": "approved"}
    )
    sdk.call(
        lambda c: c.verifications.set_test_outcome(
            VID,
            status="approved",
            document={
                "type": DocumentResultType.PASSPORT,
                "gender": "X",
                "first_name": "Zoë",
                "date_of_birth": "2001-02-03",
                "middle_name": None,
            },
        )
    )
    assert body(route) == {
        "status": "approved",
        "document": {
            "type": "passport",
            "gender": "X",
            "first_name": "Zoë",
            "date_of_birth": "2001-02-03",
            "middle_name": None,
        },
    }


def test_set_test_outcome_is_not_retried_on_5xx(sdk: Harness, api: respx.MockRouter) -> None:
    route = api.post(f"/verifications/{VID}/test-outcome").respond(500)
    with pytest.raises(ServerError):
        sdk.call(lambda c: c.verifications.set_test_outcome(VID, status="approved"), retry_delay=0)
    assert route.call_count == 1


def test_set_test_outcome_in_a_live_workspace(sdk: Harness, api: respx.MockRouter) -> None:
    api.post(f"/verifications/{VID}/test-outcome").respond(
        403,
        json={
            "error": {
                "code": "TEST_WORKSPACE_ONLY",
                "message": "The outcome can only be set in a test workspace.",
            }
        },
    )
    with pytest.raises(PermissionDeniedError) as caught:
        sdk.call(lambda c: c.verifications.set_test_outcome(VID, status="approved"))
    assert caught.value.code == "TEST_WORKSPACE_ONLY"


def test_set_test_outcome_on_a_final_verification(sdk: Harness, api: respx.MockRouter) -> None:
    api.post(f"/verifications/{VID}/test-outcome").respond(
        422,
        json={
            "error": {
                "code": "INVALID_STATUS",
                "message": "The verification is already approved, a final status.",
            }
        },
    )
    with pytest.raises(ValidationError) as caught:
        sdk.call(lambda c: c.verifications.set_test_outcome(VID, status="declined"))
    assert caught.value.code == "INVALID_STATUS"


@pytest.mark.parametrize("bad_id", ["../workspace", "abc?x=1", "", "a/b", "a#b", "a%2F"])
def test_a_malformed_id_never_reaches_the_network(api: respx.MockRouter, bad_id: str) -> None:
    with (
        ProofAge(api_key=API_KEY, secret_key=SECRET_KEY, base_url="https://api.test") as client,
        pytest.raises(ValueError, match="verification_id"),
    ):
        client.verifications.get(bad_id)
    assert not api.calls


def test_create_warns_about_the_widget_fields_and_still_sends_them(
    sdk: Harness, api: respx.MockRouter
) -> None:
    route = api.post("/verifications").respond(201, json=VERIFICATION)
    with pytest.warns(
        DeprecationWarning, match=r"create\(\): page_url is sent by the ProofAge widget"
    ):
        sdk.call(lambda c: c.verifications.create(page_url="https://shop.example/checkout"))
    assert body(route) == {"page_url": "https://shop.example/checkout"}


def test_public_fields_raise_no_warning(sdk: Harness, api: respx.MockRouter) -> None:
    api.post("/verifications").respond(201, json=VERIFICATION)
    api.post(f"/verifications/{VID}/consent").respond(
        200, json={"consent_version_id": 3, "consent_accepted_at": "2026-09-28T12:00:00Z"}
    )
    api.post(f"/verifications/{VID}/media").respond(200)
    with warnings.catch_warnings():
        warnings.simplefilter("error", DeprecationWarning)
        sdk.call(lambda c: c.verifications.create(external_id="candidate-42"))
        sdk.call(
            lambda c: c.verifications.accept_consent(
                VID, consent_version_id=3, text_sha256="ab" * 32
            )
        )
        sdk.call(lambda c: c.verifications.upload_media(VID, file=b"x", type="selfie"))


@pytest.mark.parametrize(
    ("kwargs", "named"),
    [
        ({"type": "selfie", "head_turn_step": 2}, "head_turn_step"),
        ({"type": "liveness_selfie"}, "type='liveness_selfie'"),
    ],
)
def test_upload_warns_about_the_widget_fields(
    sdk: Harness, api: respx.MockRouter, kwargs: dict[str, Any], named: str
) -> None:
    api.post(f"/verifications/{VID}/media").respond(200)
    with pytest.warns(DeprecationWarning, match=re.escape(named)):
        sdk.call(lambda c: c.verifications.upload_media(VID, file=b"x", **kwargs))


def _page(ids: list[str], cursor: str | None) -> dict[str, Any]:
    return {"data": [{**GET_PAYLOAD, "id": i} for i in ids], "next_cursor": cursor}


def _collect(client: Any) -> Any:
    if isinstance(client, AsyncProofAge):

        async def go() -> list[str]:
            return [v.id async for v in client.verifications.iterate()]

        return go()
    return [v.id for v in client.verifications.iterate()]


def test_iterate_continues_past_an_empty_page_that_has_a_cursor(
    sdk: Harness, api: respx.MockRouter
) -> None:
    route = api.get("/verifications").mock(
        side_effect=[
            httpx.Response(200, json=_page([], "c1")),
            httpx.Response(200, json=_page(["a", "b"], None)),
        ]
    )
    assert sdk.call(_collect) == ["a", "b"]
    assert route.call_count == 2
    assert route.calls.last.request.url.query == b"cursor=c1"


def test_iterate_raises_the_error_of_a_later_page_after_yielding_the_first(
    sdk: Harness, api: respx.MockRouter
) -> None:
    api.get("/verifications").mock(
        side_effect=[
            httpx.Response(200, json=_page(["a", "b"], "c1")),
            httpx.Response(404, json={"message": "Gone"}),
        ]
    )
    seen: list[str] = []

    def consume(client: Any) -> Any:
        if isinstance(client, AsyncProofAge):

            async def go() -> None:
                async for v in client.verifications.iterate():
                    seen.append(v.id)

            return go()
        for v in client.verifications.iterate():
            seen.append(v.id)
        return None

    with pytest.raises(NotFoundError):
        sdk.call(consume)
    assert seen == ["a", "b"]


def test_iterate_stops_with_an_error_on_a_repeated_cursor(
    sdk: Harness, api: respx.MockRouter
) -> None:
    route = api.get("/verifications").mock(
        side_effect=[
            httpx.Response(200, json=_page(["a"], "c1")),
            httpx.Response(200, json=_page(["b"], "c2")),
            httpx.Response(200, json=_page(["c"], "c1")),
            httpx.Response(200, json=_page(["d"], None)),
        ]
    )
    with pytest.raises(ProofAgeError, match="cursor"):
        sdk.call(_collect)
    assert route.call_count == 3


def test_iterate_stops_when_the_cursor_repeats_the_one_it_started_with(
    sdk: Harness, api: respx.MockRouter
) -> None:
    api.get("/verifications").respond(200, json=_page(["a"], "start"))

    def consume(client: Any) -> Any:
        if isinstance(client, AsyncProofAge):

            async def go() -> list[str]:
                return [v.id async for v in client.verifications.iterate(cursor="start")]

            return go()
        return [v.id for v in client.verifications.iterate(cursor="start")]

    with pytest.raises(ProofAgeError, match="cursor"):
        sdk.call(consume)


def test_iterating_again_starts_from_the_first_page(api: respx.MockRouter) -> None:
    route = api.get("/verifications").respond(200, json=_page(["a"], None))
    with ProofAge(api_key=API_KEY, secret_key=SECRET_KEY, base_url="https://api.test") as client:
        assert [v.id for v in client.verifications.iterate()] == ["a"]
        assert [v.id for v in client.verifications.iterate()] == ["a"]
    assert all(call.request.url.query == b"" for call in route.calls)


def test_iterate_fetches_lazily(api: respx.MockRouter) -> None:
    route = api.get("/verifications").mock(
        side_effect=[
            httpx.Response(200, json=_page(["a"], "c1")),
            httpx.Response(200, json=_page(["b"], None)),
        ]
    )
    with ProofAge(api_key=API_KEY, secret_key=SECRET_KEY, base_url="https://api.test") as client:
        items = client.verifications.iterate(status="approved", limit=1)
        assert route.call_count == 0
        assert next(items).id == "a"
        assert route.call_count == 1
        assert next(items).id == "b"
        assert route.call_count == 2
        assert list(items) == []
        assert route.call_count == 2
