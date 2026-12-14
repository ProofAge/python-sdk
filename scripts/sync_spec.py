"""Copy the published OpenAPI spec and the ProofAge SDK standard's files into the repository.

The spec: https://docs.proofage.net/openapi.json by default; PROOFAGE_OPENAPI_SRC overrides it with
another URL or a local file, for example the docs repo's openapi.json before it is published.

The standard: `fixtures/`, `schemas/`, `shared/` and `manifest.json` of ProofAge/sdk-standard at
the tag in STANDARD_TAG, into tests/sdk-standard/. PROOFAGE_STANDARD_SRC overrides the source with
a local checkout (a directory) or another URL base.

    python3 scripts/sync_spec.py           sync the spec, then the standard
    python3 scripts/sync_spec.py --check   weekly drift job: print every difference, exit 1 if any

Standard library only.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
SOURCE = os.environ.get("PROOFAGE_OPENAPI_SRC", "https://docs.proofage.net/openapi.json")
DESTINATION = ROOT / "src" / "proofage" / "openapi.json"
STANDARD_TAG = "v1"
STANDARD_VERSION = STANDARD_TAG.removeprefix("v")
STANDARD_REPO_RAW = "https://raw.githubusercontent.com/ProofAge/sdk-standard"
STANDARD_REPO_GIT = "https://github.com/ProofAge/sdk-standard.git"
STANDARD_DIR = ROOT / "tests" / "sdk-standard"
# The docs host answers 403 to urllib's default "Python-urllib/x.y" User-Agent.
USER_AGENT = "proofage-python-sdk/sync_spec"

_MANIFEST_PATH = re.compile(r"(?:fixtures|schemas|shared)/[A-Za-z0-9._-]+")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_TAG_LINE = re.compile(r"refs/tags/v([0-9]+)$")
_VENDORED_DIRECTORIES = ("fixtures", "schemas", "shared")


def read_bytes(source: str) -> bytes:
    if source.startswith(("http://", "https://")):
        request = urllib.request.Request(source, headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(request, timeout=30) as response:
            data: bytes = response.read()
            return data
    path = Path(source)
    if not path.exists():
        raise FileNotFoundError(source)
    return path.read_bytes()


def join(base: str, name: str) -> str:
    """`name` under a directory or a URL base."""
    if base.startswith(("http://", "https://")):
        return f"{base.rstrip('/')}/{name}"
    return str(Path(base) / name)


def read_manifest(raw: bytes) -> dict[str, str]:
    """The manifest's path to sha256 map, after checking its version and every path."""
    manifest = json.loads(raw)
    if not isinstance(manifest, dict) or manifest.get("standard") != STANDARD_VERSION:
        raise ValueError(
            f"This SDK vendors standard {STANDARD_VERSION}: the manifest says "
            f"{manifest.get('standard') if isinstance(manifest, dict) else manifest!r}"
        )
    files = manifest.get("files")
    if not isinstance(files, dict) or not files:
        raise ValueError("The manifest lists no files")
    hashes: dict[str, str] = {}
    for name, entry in files.items():
        if not _MANIFEST_PATH.fullmatch(name) or name.endswith(("/.", "/..")):
            raise ValueError(
                f"The manifest names {name!r}, outside fixtures/, schemas/ and shared/"
            )
        digest = entry.get("sha256") if isinstance(entry, dict) else None
        if not isinstance(digest, str) or not _SHA256.fullmatch(digest):
            raise ValueError(f"The manifest has no valid sha256 for {name}")
        hashes[name] = digest
    return hashes


def fetch_standard(source: str) -> tuple[bytes, dict[str, bytes]]:
    """Read the manifest and every file it lists from `source` (a directory or a URL base),
    checking each file's sha256, and return them without writing anything."""
    manifest_bytes = read_bytes(join(source, "manifest.json"))
    hashes = read_manifest(manifest_bytes)
    contents: dict[str, bytes] = {}
    for name, digest in hashes.items():
        data = read_bytes(join(source, name))
        if hashlib.sha256(data).hexdigest() != digest:
            raise ValueError(f"{name} does not match the sha256 in the manifest")
        contents[name] = data
    return manifest_bytes, contents


def write_standard(
    manifest_bytes: bytes, contents: dict[str, bytes], destination: Path
) -> list[str]:
    """Write what `fetch_standard` returned, byte for byte, and remove the files under
    fixtures/, schemas/ and shared/ that the manifest does not list. Returns the written paths,
    `manifest.json` included."""
    for name, data in contents.items():
        target = destination / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    (destination / "manifest.json").write_bytes(manifest_bytes)
    for directory in _VENDORED_DIRECTORIES:
        folder = destination / directory
        if not folder.is_dir():
            continue
        for path in folder.rglob("*"):
            if path.is_file() and path.relative_to(destination).as_posix() not in contents:
                path.unlink()
    return [*contents, "manifest.json"]


def sync_standard(source: str, destination: Path) -> list[str]:
    """Vendor the standard from `source` into `destination`: everything is read and verified
    first, so a failure writes nothing."""
    manifest_bytes, contents = fetch_standard(source)
    return write_standard(manifest_bytes, contents, destination)


def latest_standard_tag(lines: str) -> str | None:
    """The highest `v<N>` among the `refs/tags/v<N>` lines of `git ls-remote --tags` output,
    compared as a number (v10 is above v9). Other tags are ignored."""
    highest: int | None = None
    for line in lines.splitlines():
        match = _TAG_LINE.search(line.strip())
        if match and (highest is None or int(match.group(1)) > highest):
            highest = int(match.group(1))
    return None if highest is None else f"v{highest}"


def spec_differences(spec_source: str, spec_path: Path | None = None) -> list[str]:
    path = DESTINATION if spec_path is None else spec_path
    if path.read_bytes() != read_bytes(spec_source):
        return [f"The bundled openapi.json differs from {spec_source}"]
    return []


def standard_differences(
    standard_source: str | None,
    latest_tag: str | None = None,
    standard_dir: Path | None = None,
) -> list[str]:
    """`standard_source` None skips the manifest comparison (no released tag to compare with)."""
    folder = STANDARD_DIR if standard_dir is None else standard_dir
    problems: list[str] = []
    if latest_tag is not None and latest_tag != STANDARD_TAG:
        problems.append(
            f"The standard is at {latest_tag}, this SDK vendors {STANDARD_TAG}: "
            "move to the new standard"
        )
    if standard_source is not None:
        live = read_bytes(join(standard_source, "manifest.json"))
        vendored = folder / "manifest.json"
        if not vendored.exists() or vendored.read_bytes() != live:
            problems.append(f"The vendored manifest.json differs from {standard_source}")
    return problems


def check(
    spec_source: str,
    standard_source: str | None,
    latest_tag: str | None = None,
    *,
    spec_path: Path | None = None,
    standard_dir: Path | None = None,
) -> list[str]:
    """The differences between what is bundled and what is live; empty when there are none."""
    return spec_differences(spec_source, spec_path) + standard_differences(
        standard_source, latest_tag, standard_dir
    )


def remote_tags() -> str:
    result = subprocess.run(
        ["git", "ls-remote", "--tags", "--refs", STANDARD_REPO_GIT, "v*"],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    if result.returncode != 0:
        raise OSError(f"git ls-remote failed: {result.stderr.strip()}")
    return result.stdout


def run_check() -> int:
    """The spec is compared first and its result printed whatever happens to the standard, so a
    failing run still says whether the spec drifted. A standard that cannot be reached (a missing
    repository included) is a failure."""
    failed = False
    try:
        for problem in spec_differences(SOURCE):
            print(problem)
            failed = True
    except (OSError, ValueError) as error:
        print(f"Could not compare the spec with {SOURCE}: {error}", file=sys.stderr)
        failed = True

    local = os.environ.get("PROOFAGE_STANDARD_SRC")
    latest: str | None = None
    standard_source = local
    try:
        if local is None:
            latest = latest_standard_tag(remote_tags())
            if latest is None:
                print("No released standard tag yet (no v<N> tag): the standard is skipped.")
            else:
                standard_source = f"{STANDARD_REPO_RAW}/{latest}"
        for problem in standard_differences(standard_source, latest):
            print(problem)
            failed = True
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        print(f"Could not compare the standard: {error}", file=sys.stderr)
        failed = True
    return 1 if failed else 0


def main() -> int:
    if sys.argv[1:] == ["--check"]:
        return run_check()
    if sys.argv[1:]:
        print("usage: sync_spec.py [--check]", file=sys.stderr)
        return 2
    standard = os.environ.get("PROOFAGE_STANDARD_SRC") or f"{STANDARD_REPO_RAW}/{STANDARD_TAG}"
    # Fetch and verify everything first: a failure leaves the tree untouched.
    try:
        body = read_bytes(SOURCE)
        json.loads(body)
    except (OSError, ValueError) as error:
        print(f"Could not read the spec from {SOURCE}: {error}", file=sys.stderr)
        return 1
    try:
        manifest_bytes, contents = fetch_standard(standard)
    except (OSError, ValueError) as error:
        print(f"Could not fetch the standard from {standard}: {error}", file=sys.stderr)
        return 1
    DESTINATION.write_bytes(body)
    print(f"Synced spec: {SOURCE} -> {DESTINATION}")
    written = write_standard(manifest_bytes, contents, STANDARD_DIR)
    print(f"Synced standard {STANDARD_TAG}: {standard} -> {STANDARD_DIR} ({len(written)} files)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
