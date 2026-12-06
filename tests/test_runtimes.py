"""Regressions for the runtimes the SDK has to survive: forked workers, one client reused across
event loops, and trio. They talk to the standard-library server in `runtimes/server.py`."""

from __future__ import annotations

import asyncio
import os
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "runtimes"))

import server as local

from proofage import AsyncProofAge, ConfigurationError, ProofAge


@pytest.fixture(scope="module")
def base_url() -> Iterator[str]:
    running = local.start()
    yield f"http://127.0.0.1:{running.server_address[1]}"
    running.shutdown()


def make(base_url: str, cls: Any = ProofAge, **kwargs: Any) -> Any:
    return cls(api_key=local.API_KEY, secret_key=local.SECRET, base_url=base_url, **kwargs)


@pytest.mark.skipif(not hasattr(os, "fork"), reason="needs fork()")
def test_a_forked_child_never_reads_the_parents_responses(base_url: str) -> None:
    client = make(base_url)
    client.verifications.get("warm-up")  # leaves a keep-alive socket in the pool
    children = []
    for index in range(4):
        read, write = os.pipe()
        pid = os.fork()
        if pid == 0:
            os.close(read)
            wrong = 0
            try:
                for n in range(60):
                    wanted = f"child{index}-{n}"
                    if client.verifications.get(wanted).id != wanted:
                        wrong += 1
                os.write(write, str(wrong).encode())
            except BaseException as exc:
                os.write(write, repr(exc).encode())
            os._exit(0)
        os.close(write)
        children.append((pid, read))
    wrong_in_parent = 0
    for n in range(240):
        wanted = f"parent-{n}"
        try:
            if client.verifications.get(wanted).id != wanted:
                wrong_in_parent += 1
        except Exception:
            wrong_in_parent += 1
    results = []
    for pid, read in children:
        results.append(os.read(read, 1000).decode())
        os.waitpid(pid, 0)
    assert wrong_in_parent == 0
    assert results == ["0"] * 4
    client.close()


@pytest.mark.skipif(not hasattr(os, "fork"), reason="needs fork()")
def test_a_forked_child_gets_its_own_http_client(base_url: str) -> None:
    client = make(base_url)
    parent_http = client._http
    client.verifications.get("warm-up")
    read, write = os.pipe()
    pid = os.fork()
    if pid == 0:
        client.verifications.get("in-child")
        os.write(write, b"1" if client._http is not parent_http else b"0")
        os._exit(0)
    os.waitpid(pid, 0)
    assert os.read(read, 1) == b"1"
    assert client._http is parent_http
    client.close()


def test_a_client_reused_across_asyncio_runs(base_url: str) -> None:
    client = make(base_url, AsyncProofAge)

    async def one(name: str) -> str:
        return str((await client.verifications.get(name)).id)

    for n in range(3):
        assert asyncio.run(one(f"run-{n}")) == f"run-{n}"


def test_a_supplied_async_client_on_another_loop_is_refused(base_url: str) -> None:
    supplied = httpx.AsyncClient()
    client = make(base_url, AsyncProofAge, http_client=supplied)

    async def one() -> str:
        return str((await client.verifications.get("x")).id)

    assert asyncio.run(one()) == "x"
    with pytest.raises(ConfigurationError, match="one client per event loop"):
        asyncio.run(one())


def test_retries_sleep_under_trio() -> None:
    trio = pytest.importorskip("trio")
    import importlib.metadata

    if int(importlib.metadata.version("anyio").split(".")[0]) < 4:
        pytest.skip("anyio 3 cannot drive a current trio (it imports trio.MultiError)")
    import respx

    with respx.mock(base_url="https://api.test") as router:
        route = router.get("/v1/workspace").mock(
            side_effect=[
                httpx.Response(503, json={"message": "down"}),
                httpx.Response(200, json={"ok": True}),
            ]
        )
        client = AsyncProofAge(
            api_key="pk", secret_key="sk", base_url="https://api.test", retry_delay=0.01
        )

        async def main() -> Any:
            return await client._get("workspace")

        assert trio.run(main) == {"ok": True}
        assert route.call_count == 2


def test_loop_changes_do_not_pile_up_open_connections(base_url: str) -> None:
    client = make(base_url, AsyncProofAge)

    async def one() -> None:
        await client.verifications.get("x")

    for _ in range(5):
        asyncio.run(one())
    assert client._abandoned == []


@pytest.mark.skipif(not hasattr(os, "fork"), reason="needs fork()")
def test_a_supplied_client_used_in_a_forked_child_is_refused(base_url: str) -> None:
    client = make(base_url, http_client=httpx.Client())
    client.verifications.get("warm-up")
    read, write = os.pipe()
    pid = os.fork()
    if pid == 0:
        try:
            client.verifications.get("child")
            os.write(write, b"served")
        except ConfigurationError:
            os.write(write, b"refused")
        os._exit(0)
    os.waitpid(pid, 0)
    assert os.read(read, 20) == b"refused"


def test_a_cancelled_download_leaves_no_file_or_descriptor(base_url: str, tmp_path: Path) -> None:
    import anyio

    client = make(base_url, AsyncProofAge)
    target = tmp_path / "media.bin"

    async def main() -> None:
        with anyio.move_on_after(0):
            await client.verifications.download_media_to("v-1", "m-1", target)

    asyncio.run(main())
    assert list(tmp_path.iterdir()) == []
