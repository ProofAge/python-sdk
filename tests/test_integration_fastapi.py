from __future__ import annotations

from typing import Annotated

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from proofage.integrations.fastapi import ProofAgeWebhook, webhook_dependency
from proofage.models import WebhookEvent

from .conftest import API_KEY, SECRET_KEY
from .integration_support import BODY, assert_needs_extra, configure_keys, signed_headers


def make_client() -> TestClient:
    app = FastAPI()

    @app.post("/webhooks/proofage")
    async def proofage_webhook(event: ProofAgeWebhook) -> dict[str, str | None]:
        return {
            "id": event.verification_id,
            "status": str(event.status),
            "delivery": event.delivery_id,
        }

    return TestClient(app)


def test_a_valid_webhook_reaches_the_handler_as_a_typed_event(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    configure_keys(monkeypatch)
    response = make_client().post("/webhooks/proofage", content=BODY, headers=signed_headers())
    assert response.status_code == 200
    assert response.json() == {"id": "v-1", "status": "approved", "delivery": "d-1"}


def test_a_tampered_body_is_a_401_with_the_reason(monkeypatch: pytest.MonkeyPatch) -> None:
    configure_keys(monkeypatch)
    response = make_client().post(
        "/webhooks/proofage",
        content=BODY.replace(b"approved", b"declined"),
        headers=signed_headers(),
    )
    assert response.status_code == 401
    assert response.json()["detail"]["code"] == "INVALID_SIGNATURE"


def test_missing_headers_are_a_401(monkeypatch: pytest.MonkeyPatch) -> None:
    configure_keys(monkeypatch)
    response = make_client().post("/webhooks/proofage", content=BODY)
    assert response.status_code == 401
    assert response.json()["detail"]["code"] == "MISSING_SIGNATURE"


def test_an_unconfigured_server_is_a_500(monkeypatch: pytest.MonkeyPatch) -> None:
    response = make_client().post("/webhooks/proofage", content=BODY, headers=signed_headers())
    assert response.status_code == 500
    assert response.json()["detail"]["code"] == "CONFIGURATION_ERROR"


def test_a_signed_body_that_is_not_an_event_is_a_400(monkeypatch: pytest.MonkeyPatch) -> None:
    configure_keys(monkeypatch)
    body = b'{"hello":"world"}'
    response = make_client().post("/webhooks/proofage", content=body, headers=signed_headers(body))
    assert response.status_code == 400
    assert response.json()["detail"]["code"] == "INVALID_PAYLOAD"


KeyedWebhook = Annotated[
    WebhookEvent, Depends(webhook_dependency(api_key=API_KEY, secret_key=SECRET_KEY))
]


def test_keys_can_be_passed_instead_of_read_from_the_environment() -> None:
    app = FastAPI()

    @app.post("/hook")
    async def hook(event: KeyedWebhook) -> dict[str, str]:
        return {"id": event.verification_id}

    response = TestClient(app).post("/hook", content=BODY, headers=signed_headers())
    assert response.status_code == 200
    assert response.json() == {"id": "v-1"}


def test_importing_without_fastapi_names_the_extra(monkeypatch: pytest.MonkeyPatch) -> None:
    assert_needs_extra(monkeypatch, "proofage.integrations.fastapi", "fastapi")


def test_a_misconfigured_server_says_so_in_its_own_log(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level("WARNING", logger="proofage"):
        make_client().post("/webhooks/proofage", content=BODY, headers=signed_headers())
    assert "PROOFAGE_SECRET_KEY" in caplog.text


def test_a_body_over_1_mib_is_a_413(monkeypatch: pytest.MonkeyPatch) -> None:
    configure_keys(monkeypatch)
    body = b'{"note":"' + b"x" * (1024 * 1024) + b'"}'
    response = make_client().post("/webhooks/proofage", content=body, headers=signed_headers(body))
    assert response.status_code == 413
    assert response.json()["detail"]["code"] == "PAYLOAD_TOO_LARGE"


def test_max_body_bytes_is_configurable_and_applies_to_a_chunked_body() -> None:
    app = FastAPI()

    @app.post("/small")
    async def small(
        event: Annotated[
            WebhookEvent,
            Depends(webhook_dependency(api_key=API_KEY, secret_key=SECRET_KEY, max_body_bytes=64)),
        ],
    ) -> dict[str, str]:
        return {"id": event.verification_id}

    def chunks():  # type: ignore[no-untyped-def]
        for _ in range(1000):
            yield b"x" * 32

    client = TestClient(app)
    small_body = BODY[:64]
    assert (
        client.post("/small", content=small_body, headers=signed_headers(small_body)).status_code
        != 413
    )
    response = client.post("/small", content=chunks(), headers=signed_headers())
    assert response.status_code == 413
    assert response.json()["detail"]["code"] == "PAYLOAD_TOO_LARGE"
