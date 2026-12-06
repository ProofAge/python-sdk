"""One smoke run of the installed `proofage` wheel: the same script in every environment.

    python smoke.py <path to hmac-vectors.json>

Needs nothing but the wheel (and, optionally, trio) next to the standard library. It checks the
golden vectors and webhook verification, signed sync and async requests against `server.py`
(which re-checks each signature with its own code), and the three runtime regressions: a forked
child, one async client across `asyncio.run()` calls, and retries under trio.
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import sys
import tempfile
import time
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import server

import proofage
from proofage import AsyncProofAge, ProofAge, WebhookVerificationError
from proofage._signing import (
    canonical_multipart_request,
    canonical_request,
    sign,
    webhook_signature,
)

sys.stdout.reconfigure(encoding="utf-8")  # Windows consoles default to cp1252

failures: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(("✓ " if ok else "✗ ") + name + (f" — {detail}" if detail and not ok else ""), flush=True)
    if not ok:
        failures.append(name)


def guarded(name: str):
    def wrap(fn):
        def run(*args, **kwargs):
            try:
                fn(*args, **kwargs)
            except BaseException as exc:
                traceback.print_exc()
                check(name, False, repr(exc))

        return run

    return wrap


def vectors(path: str) -> None:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    secret = data["secret"]
    count = 0
    for v in data["json"]:
        canonical = canonical_request(v["method"], v["path"], v["body"], v.get("query", ""))
        assert canonical == v["canonical"] and sign(secret, canonical) == v["expected"], v["name"]
        count += 1
    for v in data["multipart"]:
        files = [base64.b64decode(f["content_base64"]) for f in v["files"]]
        canonical = canonical_multipart_request(v["method"], v["path"], v["fields"], files)
        assert canonical == v["canonical"] and sign(secret, canonical) == v["expected"], v["name"]
        count += 1
    for v in data["timestamped"]:
        assert sign(secret, v["canonical"]) == v["expected"], v["name"]
        count += 1
    for v in data["webhook"]:
        payload = v["payload"].encode()
        assert webhook_signature(secret, v["timestamp"], payload) == v["expected"], v["name"]
        count += 1
    check(f"{count} golden vectors", count == 27, f"expected 27, ran {count}")


def webhook() -> None:
    body = json.dumps(
        {
            "verification_id": "v-1",
            "status": "approved",
            "external_id": None,
            "external_metadata": None,
            "reason": None,
            "timestamp": "2026-12-06T10:00:00+00:00",
        },
        separators=(",", ":"),
    ).encode()
    now = int(time.time())
    headers = {
        "X-HMAC-Signature": webhook_signature(server.SECRET, now, body),
        "X-Timestamp": str(now),
        "X-Auth-Client": server.API_KEY,
    }
    event = proofage.verify_webhook(body, headers, api_key=server.API_KEY, secret_key=server.SECRET)
    assert event.verification_id == "v-1"
    try:
        proofage.verify_webhook(
            body,
            {**headers, "X-HMAC-Signature": ["x"]},  # type: ignore[dict-item]
            api_key=server.API_KEY,
            secret_key=server.SECRET,
        )
        raise AssertionError("a list signature was accepted")
    except WebhookVerificationError as exc:
        assert exc.code == "INVALID_SIGNATURE", exc.code
    check("webhook verification", True)


def make(base: str, cls=ProofAge, **kwargs):
    options = {
        "api_key": server.API_KEY,
        "secret_key": server.SECRET,
        "base_url": base,
        "retry_delay": 0.05,
        **kwargs,
    }
    return cls(**options)


def sync_requests(base: str) -> None:
    with make(base) as client:
        assert client.verifications.get("a-1").id == "a-1"
        assert client.verifications.create(external_id="u-1").url
        assert client.verifications.get("flaky-sync").id == "flaky-sync"
        assert client.verifications.list(status=["pending", "approved"], limit=5).data
        client.verifications.upload_media("a-1", file=b"jpeg-bytes", type="selfie")
    try:
        make(base, secret_key="sk_wrong", retry_attempts=1).verifications.get("a-1")
        raise AssertionError("the stand-in accepted a wrong signature")
    except proofage.AuthenticationError:
        pass
    check("sync signed GET, POST and multipart; a wrong secret is refused", True)


def async_requests(base: str) -> None:
    async def run() -> None:
        async with make(base, AsyncProofAge) as client:
            assert (await client.verifications.get("b-1")).id == "b-1"
            assert (await client.verifications.create(external_id="u-2")).url
            await client.verifications.upload_media("b-1", file=b"jpeg-bytes", type="selfie")
            assert (await client.verifications.get("flaky-async")).id == "flaky-async"
            path = Path(tempfile.gettempdir()) / "proofage-smoke.bin"
            path.write_bytes(b"from-a-path")
            await client.verifications.upload_media("b-1", file=path, type="selfie")
            path.unlink()

    asyncio.run(run())
    check("async signed GET, POST and multipart (bytes and a path)", True)


def fork(base: str) -> None:
    if not hasattr(os, "fork"):
        print("- fork: no os.fork on this platform, skipped")
        return
    client = make(base)
    client.verifications.get("warm-up")
    children = []
    for index in range(3):
        read, write = os.pipe()
        pid = os.fork()
        if pid == 0:
            os.close(read)
            try:
                wrong = sum(
                    client.verifications.get(f"c{index}-{n}").id != f"c{index}-{n}"
                    for n in range(50)
                )
                os.write(write, str(wrong).encode())
            except BaseException as exc:
                os.write(write, repr(exc).encode())
            os._exit(0)
        os.close(write)
        children.append((pid, read))
    wrong_parent = sum(client.verifications.get(f"p-{n}").id != f"p-{n}" for n in range(150))
    answers = []
    for pid, read in children:
        answers.append(os.read(read, 500).decode())
        os.waitpid(pid, 0)
    client.close()
    check(
        "fork after a warm request: no wrong bodies",
        wrong_parent == 0 and answers == ["0"] * 3,
        str(answers),
    )


def loops(base: str) -> None:
    client = make(base, AsyncProofAge)

    async def one(n: int) -> str:
        return (await client.verifications.get(f"run-{n}")).id

    got = [asyncio.run(one(n)) for n in range(3)]
    check("one async client across three asyncio.run() calls", got == ["run-0", "run-1", "run-2"])


def trio_retry() -> None:
    try:
        import trio
    except ImportError:
        print("- trio: not installed, skipped")
        return
    calls = {"n": 0}
    import httpx

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(503) if calls["n"] == 1 else httpx.Response(200, json={"ok": True})

    client = AsyncProofAge(
        api_key="pk",
        secret_key="sk",
        base_url="https://api.test",
        retry_delay=0.01,
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )

    async def main():
        return await client._get("workspace")

    assert trio.run(main) == {"ok": True} and calls["n"] == 2
    check("retry sleeps under trio", True)


def main() -> None:
    gil = getattr(sys, "_is_gil_enabled", lambda: True)()
    print(
        f"proofage {proofage.__version__} on Python {sys.version.split()[0]} "
        f"({sys.platform}, GIL {'on' if gil else 'off'})"
    )
    running = server.start()
    base = f"http://127.0.0.1:{running.server_address[1]}"
    steps = [
        ("vectors", lambda: vectors(sys.argv[1])),
        ("webhook", webhook),
        ("sync", lambda: sync_requests(base)),
        ("async", lambda: async_requests(base)),
        ("fork", lambda: fork(base)),
        ("loops", lambda: loops(base)),
        ("trio", trio_retry),
    ]
    for name, step in steps:
        guarded(name)(step)()
    if failures:
        print(f"FAILED: {', '.join(failures)}")
        sys.exit(1)
    print("OK")


if __name__ == "__main__":
    main()
