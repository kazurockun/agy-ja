"""Tests for agy_ja.locator."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from agy_ja.asar import AsarArchive, compute_integrity
from agy_ja.locator import (
    AntigravityInstallation,
    default_asar_candidates,
    find_running_antigravity_pids,
    has_sibling_antigravity_exe,
    read_app_version,
    resolve_asar_for_language_server,
    resolve_asar_path,
    resolve_language_server_path,
)


def _create_dummy_asar(dest: Path, files: dict[str, bytes]) -> Path:
    root_files: dict[str, object] = {}
    offset = 0
    for rel_path in sorted(files):
        data = files[rel_path]
        parts = rel_path.split("/")
        cursor = root_files
        for dir_name in parts[:-1]:
            child = cursor.setdefault(dir_name, {"files": {}})
            assert isinstance(child, dict)
            nested = child["files"]
            assert isinstance(nested, dict)
            cursor = nested
        cursor[parts[-1]] = {
            "size": len(data),
            "offset": str(offset),
            "integrity": compute_integrity(data),
        }
        offset += len(data)
    archive = AsarArchive(header={"files": root_files}, files=dict(files))
    archive.write_to(dest)
    return dest


def test_antigravity_installation_dataclass_fields(tmp_path: Path) -> None:
    app_root = tmp_path / "antigravity"
    resources = app_root / "resources"
    asar = resources / "app.asar"
    ls_exe = resources / "bin" / "language_server.exe"

    info = AntigravityInstallation(
        asar_path=asar,
        resources_dir=resources,
        app_root_dir=app_root,
        language_server_exe=ls_exe,
    )
    assert info.asar_path == asar
    assert info.resources_dir == resources
    assert info.app_root_dir == app_root
    assert info.language_server_exe == ls_exe


def test_default_asar_candidates_order_and_deduplication(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_home = tmp_path / "home"
    fake_local = fake_home / "AppData" / "Local"
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: fake_home))

    # Same location -> deduplicated to 1 entry
    monkeypatch.setenv("LOCALAPPDATA", str(fake_local))
    candidates_same = default_asar_candidates()
    assert len(candidates_same) == 1
    assert (
        candidates_same[0]
        == fake_local / "Programs" / "antigravity" / "resources" / "app.asar"
    )

    # Different LOCALAPPDATA -> LOCALAPPDATA first, home fallback second
    custom_local = tmp_path / "custom_local"
    monkeypatch.setenv("LOCALAPPDATA", str(custom_local))
    candidates_diff = default_asar_candidates()
    assert candidates_diff == [
        custom_local / "Programs" / "antigravity" / "resources" / "app.asar",
        fake_home / "AppData" / "Local" / "Programs" / "antigravity" / "resources" / "app.asar",
    ]

    # Empty LOCALAPPDATA -> only home candidate
    monkeypatch.setenv("LOCALAPPDATA", "")
    assert default_asar_candidates() == [
        fake_home / "AppData" / "Local" / "Programs" / "antigravity" / "resources" / "app.asar",
    ]


def test_resolve_asar_path_explicit_env_fallback_and_not_found(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    explicit_asar = tmp_path / "explicit" / "app.asar"
    explicit_asar.parent.mkdir(parents=True)
    explicit_asar.write_bytes(b"asar")
    assert resolve_asar_path(explicit_asar) == explicit_asar

    with pytest.raises(FileNotFoundError):
        resolve_asar_path(tmp_path / "missing" / "app.asar")

    # Passing a directory instead of a file must also fail
    with pytest.raises(FileNotFoundError):
        resolve_asar_path(explicit_asar.parent)

    fake_home = tmp_path / "home"
    fake_local = tmp_path / "local"
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: fake_home))
    monkeypatch.setenv("LOCALAPPDATA", str(fake_local))

    home_asar = (
        fake_home / "AppData" / "Local" / "Programs" / "antigravity" / "resources" / "app.asar"
    )
    local_asar = fake_local / "Programs" / "antigravity" / "resources" / "app.asar"

    # Neither exists -> FileNotFoundError listing candidates
    with pytest.raises(FileNotFoundError) as exc_info:
        resolve_asar_path()
    err_msg = str(exc_info.value)
    assert str(local_asar) in err_msg
    assert str(home_asar) in err_msg

    # Home fallback exists -> found when LOCALAPPDATA candidate is absent
    home_asar.parent.mkdir(parents=True)
    home_asar.write_bytes(b"home-asar")
    assert resolve_asar_path() == home_asar

    # LOCALAPPDATA candidate exists -> preferred over home fallback
    local_asar.parent.mkdir(parents=True)
    local_asar.write_bytes(b"local-asar")
    assert resolve_asar_path() == local_asar


def test_resolve_language_server_path(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    explicit_ls = tmp_path / "custom" / "language_server.exe"
    explicit_ls.parent.mkdir(parents=True)
    explicit_ls.write_bytes(b"ls")
    assert resolve_language_server_path(explicit=explicit_ls) == explicit_ls

    with pytest.raises(FileNotFoundError):
        resolve_language_server_path(explicit=tmp_path / "missing_ls.exe")

    # Relative to explicit asar_path
    resources_dir = tmp_path / "install" / "resources"
    asar_file = resources_dir / "app.asar"
    resources_dir.mkdir(parents=True)
    asar_file.write_bytes(b"asar")

    with pytest.raises(FileNotFoundError):
        resolve_language_server_path(asar_path=asar_file)

    ls_file = resources_dir / "bin" / "language_server.exe"
    ls_file.parent.mkdir(parents=True)
    ls_file.write_bytes(b"ls-bin")
    assert resolve_language_server_path(asar_path=asar_file) == ls_file

    # Auto-resolved via LOCALAPPDATA when asar_path is None
    fake_local = tmp_path / "appdata_local"
    fake_home = tmp_path / "home"
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: fake_home))
    monkeypatch.setenv("LOCALAPPDATA", str(fake_local))

    auto_resources = fake_local / "Programs" / "antigravity" / "resources"
    auto_asar = auto_resources / "app.asar"
    auto_ls = auto_resources / "bin" / "language_server.exe"
    auto_ls.parent.mkdir(parents=True)
    auto_asar.write_bytes(b"asar")
    auto_ls.write_bytes(b"ls-auto")
    assert resolve_language_server_path() == auto_ls


def test_read_app_version_valid_and_invalid_cases(tmp_path: Path) -> None:
    valid_asar = _create_dummy_asar(
        tmp_path / "valid.asar",
        {"package.json": b'{"name": "antigravity", "version": "2.33.0"}'},
    )
    assert read_app_version(valid_asar) == "2.33.0"

    missing_pkg_asar = _create_dummy_asar(
        tmp_path / "no_pkg.asar",
        {"dist/main.js": b"console.log(1);"},
    )
    assert read_app_version(missing_pkg_asar) == "unknown"

    invalid_json_asar = _create_dummy_asar(
        tmp_path / "bad_json.asar",
        {"package.json": b"{invalid json"},
    )
    assert read_app_version(invalid_json_asar) == "unknown"

    non_dict_json_asar = _create_dummy_asar(
        tmp_path / "array_json.asar",
        {"package.json": b'["2.33.0"]'},
    )
    assert read_app_version(non_dict_json_asar) == "unknown"

    non_str_version_asar = _create_dummy_asar(
        tmp_path / "int_ver.asar",
        {"package.json": b'{"version": 2330}'},
    )
    assert read_app_version(non_str_version_asar) == "unknown"

    empty_version_asar = _create_dummy_asar(
        tmp_path / "empty_ver.asar",
        {"package.json": b'{"version": "   "}'},
    )
    assert read_app_version(empty_version_asar) == "unknown"

    invalid_utf8_asar = _create_dummy_asar(
        tmp_path / "bad_utf8.asar",
        {"package.json": b"\xff\xfe\xfd"},
    )
    assert read_app_version(invalid_utf8_asar) == "unknown"

    corrupt_asar = tmp_path / "corrupt.asar"
    corrupt_asar.write_bytes(b"not-an-asar")
    assert read_app_version(corrupt_asar) == "unknown"

    assert read_app_version(tmp_path / "nonexistent.asar") == "unknown"


def test_has_sibling_antigravity_exe(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    app_root = tmp_path / "antigravity"
    resources = app_root / "resources"
    resources.mkdir(parents=True)
    asar_path = resources / "app.asar"
    asar_path.write_bytes(b"asar")

    assert has_sibling_antigravity_exe(asar_path) is False

    exe_path = app_root / "Antigravity.exe"
    exe_path.mkdir()
    assert has_sibling_antigravity_exe(asar_path) is False
    exe_path.rmdir()

    exe_path.write_bytes(b"MZ")
    assert has_sibling_antigravity_exe(asar_path) is True

    monkeypatch.chdir(tmp_path)
    assert has_sibling_antigravity_exe(Path("antigravity/resources/app.asar")) is True


def test_find_running_antigravity_pids_mocked(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[list[str], dict[str, object]]] = []

    def make_fake_run(stdout: str, returncode: int = 0) -> object:
        def fake_run(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
            calls.append((cmd, kwargs))
            return subprocess.CompletedProcess(cmd, returncode, stdout=stdout, stderr="")

        return fake_run

    monkeypatch.setattr(sys, "platform", "win32")

    # Running: multiple processes + case-insensitive match + unrelated/invalid lines ignored
    running_csv = (
        '"Antigravity.exe","1024","Console","1","120,000 K"\r\n'
        '"antigravity.exe","2048","Console","1","85,400 K"\r\n'
        '"OtherApp.exe","9999","Console","1","10,000 K"\r\n'
        '"Antigravity.exe","not_a_pid","Console","1","10,000 K"\r\n'
    )
    monkeypatch.setattr(subprocess, "run", make_fake_run(running_csv))
    pids = find_running_antigravity_pids()
    assert pids == [1024, 2048]
    assert len(calls) == 1
    assert calls[0][0] == ["tasklist", "/FI", "IMAGENAME eq Antigravity.exe", "/FO", "CSV", "/NH"]
    assert calls[0][1]["capture_output"] is True
    assert calls[0][1]["text"] is True
    assert calls[0][1]["encoding"] == "mbcs"
    assert calls[0][1]["errors"] == "replace"
    assert calls[0][1]["check"] is False

    # Not running: English Windows message
    monkeypatch.setattr(
        subprocess,
        "run",
        make_fake_run("INFO: No tasks are running which match the specified criteria.\r\n"),
    )
    assert find_running_antigravity_pids() == []

    # Not running: Japanese Windows message
    monkeypatch.setattr(
        subprocess,
        "run",
        make_fake_run("情報: 指定された条件に一致するタスクは実行されていません。\r\n"),
    )
    assert find_running_antigravity_pids() == []

    # Non-Windows platform: returns [] without invoking subprocess.run
    def fail_if_called(*args: object, **kwargs: object) -> object:
        raise AssertionError("subprocess.run must not be called on non-Windows")

    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(subprocess, "run", fail_if_called)
    assert find_running_antigravity_pids() == []


def test_resolve_asar_for_language_server(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    resources_dir = tmp_path / "custom" / "resources"
    ls_exe = resources_dir / "bin" / "language_server.exe"
    ls_exe.parent.mkdir(parents=True)
    ls_exe.write_bytes(b"ls")

    # Even if default candidates exist, missing sibling app.asar must return None
    fake_local = tmp_path / "local"
    fake_home = tmp_path / "home"
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: fake_home))
    monkeypatch.setenv("LOCALAPPDATA", str(fake_local))
    default_asar = fake_local / "Programs" / "antigravity" / "resources" / "app.asar"
    default_asar.parent.mkdir(parents=True)
    default_asar.write_bytes(b"default-asar")

    assert resolve_asar_for_language_server(ls_exe) is None

    # Directory named app.asar must not be treated as a file
    sibling_asar = resources_dir / "app.asar"
    sibling_asar.mkdir()
    assert resolve_asar_for_language_server(ls_exe) is None
    sibling_asar.rmdir()

    # Sibling app.asar file exists -> returns resolved Path
    sibling_asar.write_bytes(b"sibling-asar")
    assert resolve_asar_for_language_server(ls_exe) == sibling_asar.resolve()

    # Relative path input also resolves cleanly
    monkeypatch.chdir(tmp_path)
    assert (
        resolve_asar_for_language_server(Path("custom/resources/bin/language_server.exe"))
        == sibling_asar.resolve()
    )
