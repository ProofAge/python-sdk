from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
import respx

from proofage import (
    FILTERABLE_STATUSES,
    SUBSCRIBABLE_STATUSES,
    Reason,
    ReasonOutcome,
    ReasonScope,
    VerificationStatus,
    is_approved,
    is_final,
    needs_resubmission,
)
from proofage.models import Verification, WebhookEvent

from .conftest import Harness

ROOT = Path(__file__).resolve().parent.parent
SPEC: dict[str, Any] = json.loads(
    (ROOT / "src" / "proofage" / "openapi.json").read_text(encoding="utf-8")
)
X: dict[str, Any] = SPEC["x-proofage"]


def load_generator() -> ModuleType:
    path = ROOT / "scripts" / "generate_facts.py"
    spec = importlib.util.spec_from_file_location("generate_facts", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


generator = load_generator()


def test_the_generated_file_is_current() -> None:
    assert generator.render(SPEC) == (ROOT / "src/proofage/_facts.py").read_text(encoding="utf-8")


def test_every_published_reason_has_its_outcome_and_scope() -> None:
    assert [r.value for r in Reason] == [r["code"] for r in X["reasons"]]
    for entry in X["reasons"]:
        reason = Reason(entry["code"])
        assert (reason.outcome.value, reason.scope.value) == (entry["outcome"], entry["scope"])
        assert isinstance(reason.outcome, ReasonOutcome)
        assert isinstance(reason.scope, ReasonScope)
    assert Reason.DOCUMENT_FACE_MISMATCH.value == "document.face.mismatch"
    assert ReasonScope.DOCUMENT_FRONT.value == "document.front"


def test_every_status_has_its_flags() -> None:
    assert [s.value for s in VerificationStatus] == [s["value"] for s in X["statuses"]]
    for entry in X["statuses"]:
        status = VerificationStatus(entry["value"])
        assert is_final(status) is entry["final"]
        assert is_approved(status) is (entry["value"] == "approved")
        assert needs_resubmission(status) is (entry["value"] == "resubmission_requested")
    assert [s.value for s in FILTERABLE_STATUSES] == [
        s["value"] for s in X["statuses"] if s["filterable"]
    ]
    assert [s.value for s in SUBSCRIBABLE_STATUSES] == [
        s["value"] for s in X["statuses"] if s["subscribable"]
    ]


def test_helpers_take_members_plain_strings_and_unknown_values() -> None:
    assert is_final("approved") and is_final(VerificationStatus.DECLINED)
    assert not is_final("documents_required") and not is_final("held_for_something_new")
    assert is_approved("approved") and not is_approved("declined")
    assert needs_resubmission("resubmission_requested") and not needs_resubmission("review")
    assert not needs_resubmission(VerificationStatus.REVIEW)
    assert Reason.lookup("document.face.mismatch") is Reason.DOCUMENT_FACE_MISMATCH
    assert Reason.lookup("future.check.not_invented_yet") is None and Reason.lookup(None) is None


def test_the_helpers_are_functions_only_and_accept_unknown_statuses() -> None:
    assert not hasattr(VerificationStatus, "is_final")
    for unknown in ("held_for_something_new", "", "APPROVED"):
        assert is_final(unknown) is False
        assert is_approved(unknown) is False
        assert needs_resubmission(unknown) is False
    parsed = Verification.model_validate(verification("held_for_something_new", None))
    assert type(parsed.status) is str
    assert is_final(parsed.status) is False


def verification(status: str, reason: str | None) -> dict[str, Any]:
    return {
        "id": "v",
        "external_id": None,
        "external_metadata": None,
        "redirect_url": None,
        "status": status,
        "reason": reason,
        "duplicate_check": {"checked": False, "duplicate_count": 0, "duplicates": []},
        "erasure": None,
        "consent_accepted_at": None,
        "created_at": "2026-12-01T00:00:00+00:00",
        "updated_at": "2026-12-01T00:00:00+00:00",
    }


def test_a_verification_reads_known_unknown_and_absent_reasons() -> None:
    known = Verification.model_validate(verification("declined", "document.face.mismatch"))
    assert known.reason is Reason.DOCUMENT_FACE_MISMATCH
    assert known.reason == "document.face.mismatch"
    for code in ("document.quality.poor", "future.check.not_invented_yet"):
        # A retired code on an old verification, and one added after this SDK was released.
        unknown = Verification.model_validate(verification("declined", code))
        assert unknown.reason == code
        assert type(unknown.reason) is str
        assert Reason.lookup(unknown.reason) is None
    assert "document.quality.poor" not in {r.value for r in Reason}
    absent = Verification.model_validate(verification("resubmission_requested", None))
    assert absent.reason is None
    event = WebhookEvent.model_validate(
        {
            "verification_id": "v",
            "status": "declined",
            "external_id": None,
            "external_metadata": None,
            "reason": "selfie.liveness.failed",
            "timestamp": "2026-12-01T00:00:00+00:00",
        }
    )
    assert event.reason is Reason.SELFIE_LIVENESS_FAILED


def test_render_refuses_a_name_collision_and_a_bad_character() -> None:
    def spec(codes: list[str]) -> dict[str, Any]:
        return {
            "x-proofage": {
                "statuses": X["statuses"],
                "reasons": [{"code": c, "outcome": "declined", "scope": "aml"} for c in codes],
            }
        }

    with pytest.raises(ValueError, match="collide"):
        generator.render(spec(["a.b", "a_b"]))
    with pytest.raises(ValueError, match="character"):
        generator.render(spec(["A-b"]))
    assert "A_B" in generator.render(spec(["a.b"]))


def test_filters_pass_an_unknown_status_through(sdk: Harness, api: respx.MockRouter) -> None:
    listed = api.get("/verifications").respond(200, json={"data": [], "next_cursor": None})
    sdk.call(lambda c: c.verifications.list(status="held_for_something_new"))
    assert listed.calls.last.request.url.params["status"] == "held_for_something_new"

    created = api.post("/webhook-subscriptions").respond(
        201,
        json={
            "id": "s",
            "url": "https://example.com/hook",
            "statuses": ["held_for_something_new"],
            "include_document_data": True,
            "created_at": "2026-12-01T00:00:00+00:00",
        },
    )
    sdk.call(
        lambda c: c.webhook_subscriptions.create(
            url="https://example.com/hook", statuses=["held_for_something_new"]
        )
    )
    assert json.loads(created.calls.last.request.content)["statuses"] == ["held_for_something_new"]
