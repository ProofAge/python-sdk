from __future__ import annotations

from typing import Any
from urllib.parse import parse_qsl

import pytest

from proofage._signing import (
    build_query,
    canonical_request,
    rawurlencode,
    serialize_json_body,
    to_multipart_fields,
)

from .test_standard import load

# The vectors themselves run in tests/test_standard.py (kinds hmac.*).
VECTORS: dict[str, Any] = load("hmac-vectors.json")


def test_built_query_is_already_normalised() -> None:
    for vector in VECTORS["json"]:
        if not vector.get("query"):
            continue
        built = build_query(dict(parse_qsl(vector["query"], keep_blank_values=True)))
        canonical = canonical_request(vector["method"], vector["path"], vector["body"], built)
        assert canonical == vector["canonical"]
        assert canonical == f"{vector['method']}{vector['path']}?{built}{vector['body']}"


def test_build_query_drops_none_and_sorts() -> None:
    query = build_query({"status": "approved,declined", "cursor": None, "limit": 20, "flag": True})
    assert query == "flag=1&limit=20&status=approved%2Cdeclined"
    assert build_query({}) == ""


def test_rawurlencode_matches_php() -> None:
    assert rawurlencode("a b!'()*~-_.") == "a%20b%21%27%28%29%2A~-_."


def test_empty_payload_is_the_empty_string() -> None:
    assert serialize_json_body({}) == ""


def test_json_body_is_compact_and_keeps_unicode() -> None:
    body = serialize_json_body({"name": "Jürgen", "n": 1})
    assert body == '{"name":"Jürgen","n":1}'


def test_json_body_refuses_nan() -> None:
    with pytest.raises(ValueError):
        serialize_json_body({"x": float("nan")})


def test_multipart_fields_are_the_strings_that_go_on_the_wire() -> None:
    fields = to_multipart_fields(
        {
            "type": "selfie",
            "skip": None,
            "flag": True,
            "off": False,
            "step": 3,
            "device_info": {"os": "iOS", "ua": "Mozilla/5.0 (é)"},
            "telemetry": [1, 2],
        }
    )
    assert fields == {
        "type": "selfie",
        "flag": "1",
        "off": "0",
        "step": "3",
        "device_info": '{"os":"iOS","ua":"Mozilla/5.0 (é)"}',
        "telemetry": "[1,2]",
    }
