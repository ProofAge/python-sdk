from __future__ import annotations

import hashlib
import importlib.util
import json
from pathlib import Path
from types import ModuleType

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "sync_spec.py"


def load_script() -> ModuleType:
    spec = importlib.util.spec_from_file_location("sync_spec", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


sync = load_script()

FILES = {
    "fixtures/a.json": b'{"version":1}\r\n',
    "schemas/a.schema.json": b'{"type":"object"}\n',
    "shared/b.md": b"Line one\nLine two\n",
}


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def build_standard(
    root: Path,
    files: dict[str, bytes] | None = None,
    *,
    standard: str = "1",
    extra: dict[str, str] | None = None,
) -> Path:
    """A small standard tree in `root`: the files and a manifest listing them."""
    files = FILES if files is None else files
    listed: dict[str, dict[str, object]] = {}
    for name, data in files.items():
        target = root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        listed[name] = {"sha256": sha(data)}
    for name, digest in (extra or {}).items():
        listed[name] = {"sha256": digest}
    (root / "manifest.json").write_text(
        json.dumps({"standard": standard, "files": listed}), encoding="utf-8"
    )
    return root


def test_sync_copies_the_listed_files_byte_for_byte(tmp_path: Path) -> None:
    source = build_standard(tmp_path / "src")
    destination = tmp_path / "dst"
    written = sync.sync_standard(str(source), destination)
    assert sorted(written) == sorted([*FILES, "manifest.json"])
    for name, data in FILES.items():
        assert (destination / name).read_bytes() == data
    assert (destination / "manifest.json").read_bytes() == (source / "manifest.json").read_bytes()


def test_sync_refuses_a_file_whose_hash_differs_and_writes_nothing(tmp_path: Path) -> None:
    source = build_standard(tmp_path / "src")
    (source / "shared/b.md").write_bytes(b"tampered\n")
    destination = tmp_path / "dst"
    with pytest.raises(ValueError, match=r"shared/b\.md"):
        sync.sync_standard(str(source), destination)
    assert not destination.exists()


@pytest.mark.parametrize(
    "path",
    ["../x.json", "/etc/x", "fixtures/sub/x.json", "fixtures/..", "fixtures/", "other/x.json"],
)
def test_sync_refuses_a_path_outside_fixtures_schemas_and_shared(tmp_path: Path, path: str) -> None:
    source = build_standard(tmp_path / "src", extra={path: sha(b"x")})
    destination = tmp_path / "dst"
    with pytest.raises(ValueError, match="outside"):
        sync.sync_standard(str(source), destination)
    assert not destination.exists()
    assert not (tmp_path / "x.json").exists()


def test_sync_refuses_another_standard_version(tmp_path: Path) -> None:
    source = build_standard(tmp_path / "src", standard="2")
    destination = tmp_path / "dst"
    with pytest.raises(ValueError, match="standard"):
        sync.sync_standard(str(source), destination)
    assert not destination.exists()


def test_sync_removes_a_vendored_file_the_manifest_dropped(tmp_path: Path) -> None:
    source = build_standard(tmp_path / "src")
    destination = tmp_path / "dst"
    (destination / "fixtures").mkdir(parents=True)
    (destination / "fixtures" / "old.json").write_text("{}", encoding="utf-8")
    (destination / "shared").mkdir()
    (destination / "shared" / "old.md").write_text("x", encoding="utf-8")
    sync.sync_standard(str(source), destination)
    assert not (destination / "fixtures" / "old.json").exists()
    assert not (destination / "shared" / "old.md").exists()
    assert (destination / "fixtures" / "a.json").exists()


def test_check_reports_a_changed_spec_and_a_changed_manifest(tmp_path: Path) -> None:
    source = build_standard(tmp_path / "src")
    destination = tmp_path / "dst"
    sync.sync_standard(str(source), destination)
    spec_source = tmp_path / "live.json"
    spec_source.write_text('{"openapi":"3.1.0"}', encoding="utf-8")
    bundled = tmp_path / "bundled.json"
    bundled.write_text('{"openapi":"3.0.0"}', encoding="utf-8")
    (destination / "manifest.json").write_text("{}", encoding="utf-8")
    problems = sync.check(
        str(spec_source),
        str(source),
        spec_path=bundled,
        standard_dir=destination,
    )
    assert len(problems) == 2
    assert "openapi.json" in problems[0]
    assert "manifest.json" in problems[1]


def test_check_is_empty_when_nothing_differs(tmp_path: Path) -> None:
    source = build_standard(tmp_path / "src")
    destination = tmp_path / "dst"
    sync.sync_standard(str(source), destination)
    spec = tmp_path / "spec.json"
    spec.write_text('{"openapi":"3.1.0"}', encoding="utf-8")
    assert (
        sync.check(
            str(spec), str(source), latest_tag="v1", spec_path=spec, standard_dir=destination
        )
        == []
    )


def test_check_without_a_standard_source_compares_only_the_spec(tmp_path: Path) -> None:
    spec = tmp_path / "spec.json"
    spec.write_text("{}", encoding="utf-8")
    assert sync.check(str(spec), None, spec_path=spec, standard_dir=tmp_path / "none") == []


def test_check_reports_a_newer_standard_tag(tmp_path: Path) -> None:
    source = build_standard(tmp_path / "src")
    destination = tmp_path / "dst"
    sync.sync_standard(str(source), destination)
    spec = tmp_path / "spec.json"
    spec.write_text("{}", encoding="utf-8")
    problems = sync.check(
        str(spec), str(source), latest_tag="v2", spec_path=spec, standard_dir=destination
    )
    assert len(problems) == 1
    assert "v2" in problems[0] and "v1" in problems[0]


def test_latest_standard_tag_is_the_highest_number() -> None:
    lines = "\n".join(
        f"{'a' * 40}\trefs/tags/{tag}" for tag in ["v1", "v2", "v10", "v9", "v1.1", "nightly"]
    )
    assert sync.latest_standard_tag(lines) == "v10"
    assert sync.latest_standard_tag("") is None
    assert sync.latest_standard_tag(f"{'a' * 40}\trefs/tags/nightly\n") is None


def test_the_check_skips_the_standard_while_no_tag_exists(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    spec = tmp_path / "spec.json"
    spec.write_bytes(sync.DESTINATION.read_bytes())
    monkeypatch.delenv("PROOFAGE_STANDARD_SRC", raising=False)
    monkeypatch.setattr(sync, "SOURCE", str(spec))
    monkeypatch.setattr(sync, "remote_tags", lambda: "")
    assert sync.run_check() == 0
    assert "No released standard tag yet" in capsys.readouterr().out


def test_the_check_fails_when_the_tags_cannot_be_listed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def broken() -> str:
        raise OSError("offline")

    monkeypatch.delenv("PROOFAGE_STANDARD_SRC", raising=False)
    monkeypatch.setattr(sync, "remote_tags", broken)
    assert sync.run_check() == 1


def test_the_check_reports_the_spec_before_a_standard_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    live = tmp_path / "live.json"
    live.write_text('{"changed":true}', encoding="utf-8")
    bundled = tmp_path / "bundled.json"
    bundled.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(sync, "SOURCE", str(live))
    monkeypatch.setattr(sync, "DESTINATION", bundled)
    monkeypatch.setenv("PROOFAGE_STANDARD_SRC", str(tmp_path / "missing-standard"))
    assert sync.run_check() == 1
    captured = capsys.readouterr()
    assert "openapi.json differs" in captured.out
    assert "Could not compare the standard" in captured.err


def test_the_check_still_fails_when_the_standard_repository_is_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    spec = tmp_path / "spec.json"
    spec.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(sync, "SOURCE", str(spec))
    monkeypatch.setattr(sync, "DESTINATION", spec)
    monkeypatch.delenv("PROOFAGE_STANDARD_SRC", raising=False)

    def missing() -> str:
        raise OSError("repository not found")

    monkeypatch.setattr(sync, "remote_tags", missing)
    assert sync.run_check() == 1
    assert "repository not found" in capsys.readouterr().err


def test_a_failed_standard_fetch_leaves_the_tree_untouched(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    live = tmp_path / "live.json"
    live.write_text('{"new":true}', encoding="utf-8")
    bundled = tmp_path / "bundled.json"
    bundled.write_text('{"old":true}', encoding="utf-8")
    vendored = tmp_path / "vendored"
    monkeypatch.setattr(sync, "SOURCE", str(live))
    monkeypatch.setattr(sync, "DESTINATION", bundled)
    monkeypatch.setattr(sync, "STANDARD_DIR", vendored)
    monkeypatch.setenv("PROOFAGE_STANDARD_SRC", str(tmp_path / "missing-standard"))
    monkeypatch.setattr(sync.sys, "argv", ["sync_spec.py"])
    assert sync.main() == 1
    assert bundled.read_text(encoding="utf-8") == '{"old":true}'
    assert not vendored.exists()


def test_a_successful_sync_writes_the_spec_and_the_standard(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    live = tmp_path / "live.json"
    live.write_text('{"new":true}', encoding="utf-8")
    bundled = tmp_path / "bundled.json"
    source = build_standard(tmp_path / "src")
    vendored = tmp_path / "vendored"
    monkeypatch.setattr(sync, "SOURCE", str(live))
    monkeypatch.setattr(sync, "DESTINATION", bundled)
    monkeypatch.setattr(sync, "STANDARD_DIR", vendored)
    monkeypatch.setenv("PROOFAGE_STANDARD_SRC", str(source))
    monkeypatch.setattr(sync.sys, "argv", ["sync_spec.py"])
    assert sync.main() == 0
    assert bundled.read_text(encoding="utf-8") == '{"new":true}'
    assert (vendored / "manifest.json").exists()
