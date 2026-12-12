"""Unit and real-ASAR integration tests for agy_ja.patcher."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import struct
import subprocess
from pathlib import Path

import pytest

from agy_ja import (
    BACKUP_SUFFIX,
    DICT_ENV_VAR,
    FALLBACK_DICT_RELPATH,
    MAIN_MARKER_END,
    MAIN_MARKER_START,
    META_SUFFIX,
    PATCH_VERSION,
    PRELOAD_MARKER_END,
    PRELOAD_MARKER_START,
)
from agy_ja.asar import AsarArchive, AsarError, compute_integrity
from agy_ja.locator import resolve_asar_path
from agy_ja.patcher import (
    DictValidationError,
    FileLockedError,
    PatchError,
    ProcessRunningError,
    apply_patch,
    build_injected_script,
    default_dict_path,
    default_repo_root,
    default_runtime_dir,
    inspect_status,
    load_and_validate_dictionary,
    load_dictionary_bytes,
    restore_backup,
    strip_injected_block,
    validate_dictionary_file,
)


def _find_real_app_asar() -> Path | None:
    try:
        return resolve_asar_path()
    except FileNotFoundError:
        return None


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _build_asar_bytes(
    files: dict[str, bytes],
    *,
    unpacked: dict[str, int] | None = None,
    executable: set[str] | None = None,
) -> bytes:
    root: dict[str, object] = {"files": {}}
    chunks: list[bytes] = []
    offset = 0
    executable_set = executable or set()

    def ensure_dir(parts: list[str]) -> dict[str, object]:
        cur = root
        for part in parts:
            files_map = cur["files"]
            assert isinstance(files_map, dict)
            child = files_map.setdefault(part, {"files": {}})
            assert isinstance(child, dict)
            cur = child
        files_map = cur["files"]
        assert isinstance(files_map, dict)
        return files_map

    for rel_path in sorted(files):
        data = files[rel_path]
        parts = rel_path.split("/")
        parent_map = ensure_dir(parts[:-1])
        node: dict[str, object] = {
            "size": len(data),
            "offset": str(offset),
            "integrity": compute_integrity(data),
        }
        if rel_path in executable_set:
            node["executable"] = True
        parent_map[parts[-1]] = node
        chunks.append(data)
        offset += len(data)

    for rel_path, size in sorted((unpacked or {}).items()):
        parts = rel_path.split("/")
        parent_map = ensure_dir(parts[:-1])
        node = {
            "size": size,
            "unpacked": True,
            "integrity": compute_integrity(b"u" * size),
        }
        if rel_path in executable_set:
            node["executable"] = True
        parent_map[parts[-1]] = node

    header_bytes = json.dumps(root, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    str_len = len(header_bytes)
    align_pad = (4 - (str_len % 4)) % 4
    p3 = 4 + str_len + align_pad
    p2 = 4 + p3
    p1 = 4
    return (
        struct.pack("<IIII", p1, p2, p3, str_len)
        + header_bytes
        + (b"\x00" * align_pad)
        + b"".join(chunks)
    )


def _create_dummy_asar(
    dest: Path,
    *,
    version: str = "2.33.0",
    main_js: str = "const boot = () => 1",
    preload_js: str = "const preloadInit = () => 2",
) -> Path:
    files: dict[str, bytes] = {
        "package.json": json.dumps(
            {"name": "antigravity", "version": version, "main": "dist/main.js"}
        ).encode("utf-8"),
        "dist/main.js": main_js.encode("utf-8"),
        "dist/preload.js": preload_js.encode("utf-8"),
        "bin/helper.sh": b"#!/bin/sh\necho ok\n",
    }
    raw = _build_asar_bytes(
        files,
        unpacked={"node_modules/chrome-devtools-mcp/index.js": 42},
        executable={"bin/helper.sh"},
    )
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(raw)
    return dest


def _create_dummy_dict(
    dest: Path,
    *,
    exact: dict[str, str] | None = None,
    patterns: list[dict[str, object]] | None = None,
) -> Path:
    payload: dict[str, object] = {
        "meta": {"version": "1.0.0", "locale": "ja-JP"},
        "exact": exact if exact is not None else {"Settings": "設定", "General": "一般"},
    }
    if patterns is not None:
        payload["patterns"] = patterns
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return dest


def _assert_no_tmp_files(directory: Path) -> None:
    tmp_files = list(directory.rglob("*.tmp"))
    assert tmp_files == []


def test_default_path_helpers() -> None:
    root = default_repo_root()
    assert root.is_dir()
    assert default_dict_path() == root / "dict" / "settings-ja.json"
    assert default_dict_path().is_file()
    assert default_runtime_dir() == root / "runtime"
    assert (default_runtime_dir() / "main_hook.js").is_file()
    assert (default_runtime_dir() / "preload_runtime.js").is_file()


def test_validate_dictionary_file_valid_and_invalid_cases(tmp_path: Path) -> None:
    valid_path = _create_dummy_dict(
        tmp_path / "valid.json",
        exact={"Settings": "設定", "Close": "閉じる"},
        patterns=[
            {
                "id": "plan",
                "regex": r"^Your Plan:\s*(.+)$",
                "replace": "現在のプラン: $1",
                "translateGroups": [1],
            }
        ],
    )
    assert validate_dictionary_file(valid_path) == (2, 1)

    no_patterns_path = _create_dummy_dict(tmp_path / "no_patterns.json")
    assert validate_dictionary_file(no_patterns_path) == (2, 0)

    default_dict = json.loads(default_dict_path().read_text(encoding="utf-8"))
    expected_exact_count = len(default_dict["exact"])
    expected_pattern_count = len(default_dict["patterns"])
    assert expected_exact_count >= 605
    assert expected_pattern_count >= 9
    assert validate_dictionary_file(default_dict_path()) == (
        expected_exact_count,
        expected_pattern_count,
    )

    missing_path = tmp_path / "missing.json"
    with pytest.raises(DictValidationError):
        validate_dictionary_file(missing_path)

    bom_path = tmp_path / "bom.json"
    bom_path.write_bytes(b"\xef\xbb\xbf" + b'{"exact":{"Settings":"\xe8\xa8\xad\xe5\xae\x9a"}}')
    with pytest.raises(DictValidationError, match="BOM"):
        validate_dictionary_file(bom_path)

    bad_utf8 = tmp_path / "bad_utf8.json"
    bad_utf8.write_bytes(b"\xff\xfe\x00\x00")
    with pytest.raises(DictValidationError):
        validate_dictionary_file(bad_utf8)

    invalid_payloads: list[object] = [
        [],
        {"patterns": []},
        {"exact": []},
        {"exact": {"": "設定"}},
        {"exact": {"Settings": "   "}},
        {"exact": {"Settings": 123}},
        {"exact": {"Settings": "設定"}, "patterns": "not-list"},
        {"exact": {"Settings": "設定"}, "patterns": ["not-dict"]},
        {"exact": {"Settings": "設定"}, "patterns": [{"regex": "", "replace": "x"}]},
        {"exact": {"Settings": "設定"}, "patterns": [{"regex": "^a$", "replace": 1}]},
        {"exact": {"Settings": "設定"}, "patterns": [{"regex": "[unclosed", "replace": "x"}]},
        {
            "exact": {"Settings": "設定"},
            "patterns": [{"regex": "^(a)$", "replace": "$1", "translateGroups": "bad"}],
        },
        {
            "exact": {"Settings": "設定"},
            "patterns": [{"regex": "^(a)$", "replace": "$1", "translateGroups": [0]}],
        },
        {
            "exact": {"Settings": "設定"},
            "patterns": [{"regex": "^(a)$", "replace": "$1", "translateGroups": [True]}],
        },
    ]
    for idx, payload in enumerate(invalid_payloads):
        bad_file = tmp_path / f"bad_{idx}.json"
        bad_file.write_text(json.dumps(payload), encoding="utf-8")
        with pytest.raises(DictValidationError):
            validate_dictionary_file(bad_file)

    broken_json = tmp_path / "broken_syntax.json"
    broken_json.write_text('{"exact": {"a": ', encoding="utf-8")
    with pytest.raises(DictValidationError):
        validate_dictionary_file(broken_json)


def test_load_dictionary_bytes_and_strict_validation_rules(tmp_path: Path) -> None:
    valid_payload = {
        "meta": {"version": "1.0.0"},
        "exact": {"Settings": "設定", "Close": "閉じる"},
        "patterns": [
            {
                "id": "plan",
                "regex": r"^Your Plan:\s*(.+)$",
                "replace": "現在のプラン: $1",
                "translateGroups": [1],
            },
            {
                "id": "empty-replace-allowed",
                "regex": r"^Deprecated$",
                "replace": "",
            },
        ],
    }
    raw_bytes = json.dumps(valid_payload, ensure_ascii=False).encode("utf-8")
    parsed = load_dictionary_bytes(raw_bytes, source_label="memory-test.json")
    assert parsed["exact"] == {"Settings": "設定", "Close": "閉じる"}
    assert isinstance(parsed["patterns"], list)
    assert len(parsed["patterns"]) == 2

    valid_path = tmp_path / "valid_strict.json"
    valid_path.write_bytes(raw_bytes)
    loaded = load_and_validate_dictionary(valid_path)
    assert loaded == parsed

    # 重複 JSON キー拒否（exact 内 / ルート / ネスト）
    dup_exact = (
        '{"exact": {"Settings": "設定", "Settings": "再設定"}}'.encode()
    )
    with pytest.raises(DictValidationError, match="重複キー"):
        load_dictionary_bytes(dup_exact, source_label="dup.json")

    dup_root = (
        '{"exact": {"Settings": "設定"}, "exact": {"Close": "閉じる"}}'.encode()
    )
    with pytest.raises(DictValidationError, match="重複キー"):
        load_dictionary_bytes(dup_root)

    # patterns[].id 欠落・空文字・空白・重複拒否
    invalid_strict_payloads: list[dict[str, object]] = [
        {"exact": {"Settings": "設定"}, "patterns": [{"regex": "^a$", "replace": "A"}]},
        {"exact": {"Settings": "設定"}, "patterns": [{"id": "", "regex": "^a$", "replace": "A"}]},
        {
            "exact": {"Settings": "設定"},
            "patterns": [{"id": "   ", "regex": "^a$", "replace": "A"}],
        },
        {
            "exact": {"Settings": "設定"},
            "patterns": [
                {"id": "dup-id", "regex": "^a$", "replace": "A"},
                {"id": "dup-id", "regex": "^b$", "replace": "B"},
            ],
        },
        # $1〜$9 グループ番号超過拒否
        {
            "exact": {"Settings": "設定"},
            "patterns": [{"id": "g0", "regex": "^a$", "replace": "$1"}],
        },
        {
            "exact": {"Settings": "設定"},
            "patterns": [{"id": "g1", "regex": "^(a)$", "replace": "$2"}],
        },
        # translateGroups のグループ番号超過拒否
        {
            "exact": {"Settings": "設定"},
            "patterns": [
                {"id": "tg1", "regex": "^(a)$", "replace": "$1", "translateGroups": [2]}
            ],
        },
    ]
    for payload in invalid_strict_payloads:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        with pytest.raises(DictValidationError):
            load_dictionary_bytes(raw)


def test_build_injected_script_and_strip_injected_block_roundtrip_and_errors(
    tmp_path: Path,
) -> None:
    main_hook_src = (default_runtime_dir() / "main_hook.js").read_text(encoding="utf-8")
    win_dict_path = r'C:\Users\日本語ユーザー\dict\settings-ja "test".json'
    block = build_injected_script(
        main_hook_src,
        MAIN_MARKER_START,
        MAIN_MARKER_END,
        {
            "__AGY_PATCH_VERSION__": PATCH_VERSION,
            "__AGY_PRIMARY_DICT_PATH__": win_dict_path,
        },
    )

    assert f"// agy-settings-ja-patch-version: {PATCH_VERSION}" in block
    assert f'"{win_dict_path}"' not in block
    assert json.dumps(win_dict_path, ensure_ascii=False) in block

    eval_js = tmp_path / "check_block.js"
    eval_js.write_text(
        "globalThis.__AGY_SETTINGS_JA_NO_AUTO_INIT__ = true;\n"
        "globalThis.__AGY_SETTINGS_JA_TEST_EXPORTS__ = {};\n"
        f"{block}\n"
        "const paths = globalThis.__AGY_SETTINGS_JA_TEST_EXPORTS__.mainHook"
        ".resolveCandidatePaths({ env: {}, resourcesPath: '' });\n"
        "console.log(JSON.stringify(paths));\n",
        encoding="utf-8",
    )
    node_res = subprocess.run(
        ["node", str(eval_js)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert node_res.returncode == 0, node_res.stderr
    assert json.loads(node_res.stdout.strip()) == [win_dict_path]

    originals = [
        "",
        "const x = 1",
        "const x = 1;",
        "const x = 1;\n",
        "const x = 1;\r\n",
        "const x = 1\n//# sourceMappingURL=main.js.map",
        "(function(){return 42})()",
    ]
    for orig in originals:
        combined = orig + block
        check_js = tmp_path / "combined.js"
        check_js.write_text(combined, encoding="utf-8")
        syntax_res = subprocess.run(
            ["node", "--check", str(check_js)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        assert syntax_res.returncode == 0, f"failed for {orig!r}: {syntax_res.stderr}"

        cleaned, found = strip_injected_block(combined, MAIN_MARKER_START, MAIN_MARKER_END)
        assert found is True
        assert cleaned == orig

    unmarked_cleaned, unmarked_found = strip_injected_block(
        "const plain = true;\n", MAIN_MARKER_START, MAIN_MARKER_END
    )
    assert unmarked_found is False
    assert unmarked_cleaned == "const plain = true;\n"

    with pytest.raises(PatchError):
        strip_injected_block(f"a\n{MAIN_MARKER_START}\nb", MAIN_MARKER_START, MAIN_MARKER_END)
    with pytest.raises(PatchError):
        strip_injected_block(f"a\n{MAIN_MARKER_END}\nb", MAIN_MARKER_START, MAIN_MARKER_END)
    with pytest.raises(PatchError):
        strip_injected_block(
            f"{MAIN_MARKER_END}\n{MAIN_MARKER_START}\n", MAIN_MARKER_START, MAIN_MARKER_END
        )
    with pytest.raises(PatchError):
        strip_injected_block(block + block, MAIN_MARKER_START, MAIN_MARKER_END)

    with pytest.raises(PatchError):
        build_injected_script(
            'const v = "1.0.0";',
            MAIN_MARKER_START,
            MAIN_MARKER_END,
            {"__MISSING_KEY__": "1.0.0"},
        )
    with pytest.raises(PatchError):
        build_injected_script(
            'const a = "__KEY__"; const b = __KEY__;',
            MAIN_MARKER_START,
            MAIN_MARKER_END,
            {"__KEY__": "val"},
        )
    with pytest.raises(PatchError):
        build_injected_script(
            f"{MAIN_MARKER_START}\nconst a = 1;",
            MAIN_MARKER_START,
            MAIN_MARKER_END,
            {},
        )


def test_apply_status_idempotent_reapply_update_and_restore_dummy_asar(
    tmp_path: Path,
) -> None:
    resources_dir = tmp_path / "resources"
    asar_path = _create_dummy_asar(resources_dir / "app.asar", version="2.33.0")
    orig_v1_bytes = asar_path.read_bytes()
    orig_v1_sha = _sha256_bytes(orig_v1_bytes)
    dict_path = _create_dummy_dict(tmp_path / "custom-dict.json")

    status0 = inspect_status(asar_path, dict_path=dict_path)
    assert status0.is_patched is False
    assert status0.backup_exists is False
    assert status0.backup_valid is False
    assert status0.app_version == "2.33.0"
    assert status0.dict_valid is True
    assert status0.dict_source == "explicit"
    assert status0.dict_exact_count == 2

    res1 = apply_patch(asar_path, dict_path=dict_path)
    assert res1.already_patched is False
    assert res1.backup_created is True
    assert res1.backup_updated is False
    assert res1.orig_sha256 == orig_v1_sha
    assert res1.app_version == "2.33.0"
    assert res1.patch_version == PATCH_VERSION
    assert res1.backup_path.read_bytes() == orig_v1_bytes
    assert res1.fallback_dict_path == (
        resources_dir / FALLBACK_DICT_RELPATH[0] / FALLBACK_DICT_RELPATH[1]
    )
    assert res1.fallback_dict_path.read_bytes() == dict_path.read_bytes()

    meta1 = json.loads(res1.meta_path.read_text(encoding="utf-8"))
    assert meta1["applied"] is True
    assert meta1["orig_sha256"] == orig_v1_sha
    assert meta1["patched_sha256"] == res1.patched_sha256
    assert meta1["patch_version"] == PATCH_VERSION

    status1 = inspect_status(asar_path)
    assert status1.is_patched is True
    assert status1.main_patched is True
    assert status1.preload_patched is True
    assert status1.patch_version == PATCH_VERSION
    assert status1.backup_exists is True
    assert status1.backup_valid is True
    assert status1.backup_sha256 == orig_v1_sha
    assert status1.fallback_dict_exists is True
    assert status1.to_dict()["asar_path"] == str(asar_path)

    dict_path_2 = _create_dummy_dict(
        tmp_path / "custom-dict-2.json",
        exact={"Settings": "設定", "General": "一般", "Appearance": "外観"},
    )
    res2 = apply_patch(asar_path, dict_path=dict_path_2)
    assert res2.already_patched is True
    assert res2.backup_created is False
    assert res2.backup_updated is False
    assert res2.orig_sha256 == orig_v1_sha
    assert res2.backup_path.read_bytes() == orig_v1_bytes
    assert _sha256_bytes(res2.backup_path.read_bytes()) == orig_v1_sha

    patched_archive = AsarArchive.from_file(asar_path)
    patched_archive.verify_integrity()
    main_js = patched_archive.read_text("dist/main.js")
    preload_js = patched_archive.read_text("dist/preload.js")
    assert main_js.count(MAIN_MARKER_START) == 1
    assert main_js.count(MAIN_MARKER_END) == 1
    assert preload_js.count(PRELOAD_MARKER_START) == 1
    assert preload_js.count(PRELOAD_MARKER_END) == 1
    assert json.dumps(str(dict_path_2.resolve()), ensure_ascii=False) in main_js

    # Simulate official Antigravity update replacing app.asar with new unpatched v2.34.0
    _create_dummy_asar(
        asar_path,
        version="2.34.0",
        main_js="const bootV2 = () => 'new';",
        preload_js="const preloadV2 = () => 'new';",
    )
    orig_v2_bytes = asar_path.read_bytes()
    orig_v2_sha = _sha256_bytes(orig_v2_bytes)
    assert orig_v2_sha != orig_v1_sha

    res_update = apply_patch(asar_path, dict_path=dict_path_2)
    assert res_update.already_patched is False
    assert res_update.backup_created is False
    assert res_update.backup_updated is True
    assert res_update.previous_orig_sha256 == orig_v1_sha
    assert res_update.previous_app_version == "2.33.0"
    assert res_update.app_version == "2.34.0"
    assert res_update.orig_sha256 == orig_v2_sha
    assert res_update.backup_path.read_bytes() == orig_v2_bytes
    assert len(res_update.warnings) >= 1

    restore_res = restore_backup(asar_path)
    assert restore_res.orig_sha256 == orig_v2_sha
    assert restore_res.restored_sha256 == orig_v2_sha
    assert restore_res.backup_retained is True
    assert asar_path.read_bytes() == orig_v2_bytes
    assert restore_res.backup_path.is_file()

    meta_after_restore = json.loads(restore_res.meta_path.read_text(encoding="utf-8"))
    assert meta_after_restore["applied"] is False
    assert meta_after_restore["orig_sha256"] == orig_v2_sha

    status_after_restore = inspect_status(asar_path)
    assert status_after_restore.is_patched is False
    assert status_after_restore.backup_exists is True
    assert status_after_restore.backup_valid is True
    _assert_no_tmp_files(resources_dir)


def test_apply_and_restore_backup_edge_cases(tmp_path: Path) -> None:
    resources_dir = tmp_path / "resources"
    asar_path = _create_dummy_asar(resources_dir / "app.asar")
    dict_path = _create_dummy_dict(tmp_path / "dict.json")

    res = apply_patch(asar_path, dict_path=dict_path)
    res.backup_path.unlink()

    reapply_without_bak = apply_patch(asar_path, dict_path=dict_path)
    assert reapply_without_bak.already_patched is True
    assert len(reapply_without_bak.warnings) >= 1

    with pytest.raises(PatchError, match="オリジナルバックアップが見つかりません"):
        restore_backup(asar_path)

    # Restore rejects backup containing markers
    shutil.copy2(asar_path, res.backup_path)
    meta_path = asar_path.with_name(asar_path.name + META_SUFFIX)
    meta_path.unlink()
    with pytest.raises(PatchError, match="パッチマーカー"):
        restore_backup(asar_path)

    # Restore rejects backup/meta SHA-256 mismatch
    clean_asar = _create_dummy_asar(resources_dir / "clean.asar", version="1.0.0")
    clean_bak = clean_asar.with_name(clean_asar.name + BACKUP_SUFFIX)
    shutil.copy2(clean_asar, clean_bak)
    clean_meta = clean_asar.with_name(clean_asar.name + META_SUFFIX)
    clean_meta.write_text(json.dumps({"orig_sha256": "0" * 64}), encoding="utf-8")
    with pytest.raises(PatchError, match="SHA-256"):
        restore_backup(clean_asar)


def test_apply_patch_broken_dict_leaves_files_untouched(tmp_path: Path) -> None:
    resources_dir = tmp_path / "resources"
    asar_path = _create_dummy_asar(resources_dir / "app.asar")
    orig_bytes = asar_path.read_bytes()

    broken_dict = tmp_path / "broken-dict.json"
    broken_dict.write_text("{invalid json", encoding="utf-8")

    with pytest.raises(DictValidationError):
        apply_patch(asar_path, dict_path=broken_dict)

    assert asar_path.read_bytes() == orig_bytes
    assert not asar_path.with_name(asar_path.name + BACKUP_SUFFIX).exists()
    assert not asar_path.with_name(asar_path.name + META_SUFFIX).exists()
    assert not (resources_dir / FALLBACK_DICT_RELPATH[0]).exists()
    _assert_no_tmp_files(resources_dir)


def test_process_running_error_with_sibling_exe_and_skip_flag(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app_root = tmp_path / "antigravity"
    resources_dir = app_root / "resources"
    asar_path = _create_dummy_asar(resources_dir / "app.asar")
    orig_bytes = asar_path.read_bytes()
    dict_path = _create_dummy_dict(tmp_path / "dict.json")
    (app_root / "Antigravity.exe").write_bytes(b"MZ")

    monkeypatch.setattr(
        "agy_ja.patcher.find_running_antigravity_pids",
        lambda: [4321, 8765],
    )

    status = inspect_status(asar_path, dict_path=dict_path)
    assert status.running_pids == [4321, 8765]

    with pytest.raises(ProcessRunningError) as exc_info:
        apply_patch(asar_path, dict_path=dict_path)
    assert exc_info.value.pids == [4321, 8765]
    assert "Quit" in str(exc_info.value)
    assert asar_path.read_bytes() == orig_bytes
    assert not asar_path.with_name(asar_path.name + BACKUP_SUFFIX).exists()

    applied = apply_patch(asar_path, dict_path=dict_path, check_process=False)
    assert applied.backup_created is True

    with pytest.raises(ProcessRunningError) as restore_exc:
        restore_backup(asar_path)
    assert restore_exc.value.pids == [4321, 8765]

    restored = restore_backup(asar_path, check_process=False)
    assert restored.restored_sha256 == _sha256_bytes(orig_bytes)

    # Without sibling Antigravity.exe, PID check is not triggered
    isolated_asar = _create_dummy_asar(tmp_path / "isolated" / "resources" / "app.asar")
    isolated_res = apply_patch(isolated_asar, dict_path=dict_path)
    assert isolated_res.backup_created is True


def test_file_locked_error_on_os_replace_leaves_original_intact_and_no_tmp(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    resources_dir = tmp_path / "resources"
    asar_path = _create_dummy_asar(resources_dir / "app.asar")
    orig_bytes = asar_path.read_bytes()
    dict_path = _create_dummy_dict(tmp_path / "dict.json")

    real_replace = os.replace

    def fail_on_asar_replace(src: str | os.PathLike[str], dst: str | os.PathLike[str]) -> None:
        if Path(dst) == asar_path:
            raise PermissionError(32, "The process cannot access the file")
        real_replace(src, dst)

    monkeypatch.setattr(os, "replace", fail_on_asar_replace)
    with pytest.raises(FileLockedError):
        apply_patch(asar_path, dict_path=dict_path)

    assert asar_path.read_bytes() == orig_bytes
    _assert_no_tmp_files(resources_dir)

    # Now allow apply to succeed, then simulate PermissionError during restore_backup
    monkeypatch.setattr(os, "replace", real_replace)
    apply_res = apply_patch(asar_path, dict_path=dict_path)
    patched_bytes = asar_path.read_bytes()
    assert patched_bytes != orig_bytes
    assert apply_res.backup_path.read_bytes() == orig_bytes

    monkeypatch.setattr(os, "replace", fail_on_asar_replace)
    with pytest.raises(FileLockedError):
        restore_backup(asar_path)

    assert asar_path.read_bytes() == patched_bytes
    _assert_no_tmp_files(resources_dir)


def test_dry_run_leaves_everything_unchanged(tmp_path: Path) -> None:
    resources_dir = tmp_path / "resources"
    asar_path = _create_dummy_asar(resources_dir / "app.asar")
    orig_bytes = asar_path.read_bytes()
    orig_sha = _sha256_bytes(orig_bytes)
    dict_path = _create_dummy_dict(tmp_path / "dict.json")

    dry1 = apply_patch(asar_path, dict_path=dict_path, dry_run=True)
    assert dry1.dry_run is True
    assert dry1.already_patched is False
    assert dry1.backup_created is True
    assert dry1.orig_sha256 == orig_sha
    assert dry1.patched_sha256 != orig_sha
    assert asar_path.read_bytes() == orig_bytes
    assert not dry1.backup_path.exists()
    assert not dry1.meta_path.exists()
    assert not dry1.fallback_dict_path.exists()
    _assert_no_tmp_files(resources_dir)

    # Apply for real, then verify dry_run on already patched state leaves everything unchanged
    real_res = apply_patch(asar_path, dict_path=dict_path)
    patched_bytes = asar_path.read_bytes()
    meta_bytes = real_res.meta_path.read_bytes()
    fallback_bytes = real_res.fallback_dict_path.read_bytes()
    other_dict = _create_dummy_dict(tmp_path / "other.json", exact={"Close": "閉じる"})

    dry2 = apply_patch(asar_path, dict_path=other_dict, dry_run=True)
    assert dry2.dry_run is True
    assert dry2.already_patched is True
    assert asar_path.read_bytes() == patched_bytes
    assert real_res.backup_path.read_bytes() == orig_bytes
    assert real_res.meta_path.read_bytes() == meta_bytes
    assert real_res.fallback_dict_path.read_bytes() == fallback_bytes
    _assert_no_tmp_files(resources_dir)


def test_inspect_status_dict_resolution_priority(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    resources_dir = tmp_path / "resources"
    asar_path = _create_dummy_asar(resources_dir / "app.asar")
    fallback_dict = _create_dummy_dict(
        resources_dir / FALLBACK_DICT_RELPATH[0] / FALLBACK_DICT_RELPATH[1],
        exact={"Fallback": "フォールバック"},
    )
    default_fake = _create_dummy_dict(
        tmp_path / "fake_default.json", exact={"Default": "既定"}
    )
    env_dict = _create_dummy_dict(tmp_path / "env_dict.json", exact={"Env": "環境変数"})
    explicit_dict = _create_dummy_dict(tmp_path / "explicit.json", exact={"Explicit": "明示"})

    monkeypatch.setenv(DICT_ENV_VAR, str(env_dict))
    monkeypatch.setattr("agy_ja.patcher.default_dict_path", lambda: default_fake)

    st_explicit = inspect_status(asar_path, dict_path=explicit_dict)
    assert st_explicit.dict_source == "explicit"
    assert st_explicit.resolved_dict_path == explicit_dict

    st_env = inspect_status(asar_path)
    assert st_env.dict_source == "env"
    assert st_env.resolved_dict_path == env_dict

    monkeypatch.delenv(DICT_ENV_VAR, raising=False)
    st_default = inspect_status(asar_path)
    assert st_default.dict_source == "default"
    assert st_default.resolved_dict_path == default_fake

    default_fake.unlink()
    st_fallback = inspect_status(asar_path)
    assert st_fallback.dict_source == "fallback"
    assert st_fallback.resolved_dict_path == fallback_dict


def _assert_patched_and_reapply_valid(
    tmp_path: Path,
    copied_asar: Path,
    orig_stats: dict[str, int],
    orig_main_js: str,
    orig_preload_js: str,
    *,
    expect_backup: bool,
    orig_sha256: str | None,
) -> None:
    status = inspect_status(copied_asar)
    assert status.is_patched is True
    assert status.patch_version == PATCH_VERSION
    assert status.backup_exists is expect_backup
    assert status.backup_valid is expect_backup
    assert status.backup_sha256 == (orig_sha256 if expect_backup else None)

    patched_archive = AsarArchive.from_file(copied_asar)
    patched_archive.verify_integrity()
    patched_stats = patched_archive.stats()
    assert patched_stats["unpacked_files"] == orig_stats["unpacked_files"]
    assert patched_stats["executable_files"] == orig_stats["executable_files"]
    assert patched_stats["total_files"] == orig_stats["total_files"]

    main_js_out = tmp_path / "extracted_main.js"
    preload_js_out = tmp_path / "extracted_preload.js"
    main_js_text = patched_archive.read_text("dist/main.js")
    preload_js_text = patched_archive.read_text("dist/preload.js")
    main_js_out.write_text(main_js_text, encoding="utf-8")
    preload_js_out.write_text(preload_js_text, encoding="utf-8")

    for js_file in (main_js_out, preload_js_out):
        chk = subprocess.run(
            ["node", "--check", str(js_file)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        assert chk.returncode == 0, f"node --check failed on {js_file.name}: {chk.stderr}"

    res2 = apply_patch(copied_asar, dict_path=default_dict_path())
    assert res2.already_patched is True
    assert res2.backup_created is False
    assert res2.backup_updated is False
    if expect_backup:
        assert orig_sha256 is not None
        assert _sha256_bytes(res2.backup_path.read_bytes()) == orig_sha256

    re_archive = AsarArchive.from_file(copied_asar)
    re_archive.verify_integrity()
    re_main = re_archive.read_text("dist/main.js")
    re_preload = re_archive.read_text("dist/preload.js")
    assert re_main.count(MAIN_MARKER_START) == 1
    assert re_main.count(MAIN_MARKER_END) == 1
    assert re_preload.count(PRELOAD_MARKER_START) == 1
    assert re_preload.count(PRELOAD_MARKER_END) == 1
    assert json.dumps(str(default_dict_path().resolve()), ensure_ascii=False) in re_main
    assert strip_injected_block(re_main, MAIN_MARKER_START, MAIN_MARKER_END) == (
        orig_main_js,
        True,
    )
    assert strip_injected_block(re_preload, PRELOAD_MARKER_START, PRELOAD_MARKER_END) == (
        orig_preload_js,
        True,
    )


def test_real_antigravity_app_asar_readonly_copy_end_to_end(tmp_path: Path) -> None:
    real_app_asar = _find_real_app_asar()
    if real_app_asar is None:
        pytest.skip("Real Antigravity app.asar not found")
    real_backup_asar = real_app_asar.with_name(real_app_asar.name + BACKUP_SUFFIX)

    real_stat_before = real_app_asar.stat()
    real_bak_stat_before = real_backup_asar.stat() if real_backup_asar.is_file() else None

    copied_asar = tmp_path / "resources" / "app.asar"
    copied_asar.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(real_app_asar, copied_asar)

    copied_archive = AsarArchive.from_file(copied_asar)
    stripped_main, main_patched = strip_injected_block(
        copied_archive.read_text("dist/main.js"),
        MAIN_MARKER_START,
        MAIN_MARKER_END,
    )
    stripped_preload, preload_patched = strip_injected_block(
        copied_archive.read_text("dist/preload.js"),
        PRELOAD_MARKER_START,
        PRELOAD_MARKER_END,
    )
    real_already_patched = main_patched or preload_patched

    if not real_already_patched:
        orig_bytes = copied_asar.read_bytes()
        orig_sha256 = _sha256_bytes(orig_bytes)
        orig_stats = copied_archive.stats()
        orig_main_js = copied_archive.read_text("dist/main.js")
        orig_preload_js = copied_archive.read_text("dist/preload.js")
        assert orig_stats["unpacked_files"] > 0
        assert orig_stats["executable_files"] > 0

        res1 = apply_patch(copied_asar, dict_path=default_dict_path())
        assert res1.already_patched is False
        assert res1.backup_created is True
        assert res1.orig_sha256 == orig_sha256

        _assert_patched_and_reapply_valid(
            tmp_path,
            copied_asar,
            orig_stats,
            orig_main_js,
            orig_preload_js,
            expect_backup=True,
            orig_sha256=orig_sha256,
        )

        restore_res = restore_backup(copied_asar)
        assert restore_res.orig_sha256 == orig_sha256
        assert restore_res.restored_sha256 == orig_sha256
        assert copied_asar.read_bytes() == orig_bytes
    else:
        copied_bak = copied_asar.with_name(copied_asar.name + BACKUP_SUFFIX)
        has_valid_backup = False
        orig_bytes = b""
        orig_sha256 = ""
        orig_stats: dict[str, int] = {}
        orig_main_js = ""
        orig_preload_js = ""

        if real_backup_asar.is_file():
            shutil.copy2(real_backup_asar, copied_bak)
            try:
                bak_archive = AsarArchive.from_file(copied_bak)
                bak_archive.verify_integrity()
                bak_main = bak_archive.read_text("dist/main.js")
                bak_preload = bak_archive.read_text("dist/preload.js")
                _, bak_main_patched = strip_injected_block(
                    bak_main, MAIN_MARKER_START, MAIN_MARKER_END
                )
                _, bak_preload_patched = strip_injected_block(
                    bak_preload, PRELOAD_MARKER_START, PRELOAD_MARKER_END
                )
                if not bak_main_patched and not bak_preload_patched:
                    has_valid_backup = True
                    orig_bytes = copied_bak.read_bytes()
                    orig_sha256 = _sha256_bytes(orig_bytes)
                    orig_stats = bak_archive.stats()
                    orig_main_js = bak_main
                    orig_preload_js = bak_preload
            except AsarError:
                has_valid_backup = False

        if has_valid_backup:
            assert orig_stats["unpacked_files"] > 0
            assert orig_stats["executable_files"] > 0

            res1 = apply_patch(copied_asar, dict_path=default_dict_path())
            assert res1.already_patched is True
            assert res1.backup_created is False
            assert res1.backup_updated is False
            assert res1.orig_sha256 == orig_sha256

            _assert_patched_and_reapply_valid(
                tmp_path,
                copied_asar,
                orig_stats,
                orig_main_js,
                orig_preload_js,
                expect_backup=True,
                orig_sha256=orig_sha256,
            )

            restore_res = restore_backup(copied_asar)
            assert restore_res.orig_sha256 == orig_sha256
            assert restore_res.restored_sha256 == orig_sha256
            assert copied_asar.read_bytes() == orig_bytes

            copied_bak.unlink(missing_ok=True)
            copied_asar.with_name(copied_asar.name + META_SUFFIX).unlink(missing_ok=True)

            res_fresh = apply_patch(copied_asar, dict_path=default_dict_path())
            assert res_fresh.already_patched is False
            assert res_fresh.backup_created is True
            assert res_fresh.orig_sha256 == orig_sha256
            assert copied_bak.read_bytes() == orig_bytes
        else:
            copied_bak.unlink(missing_ok=True)
            orig_stats = copied_archive.stats()
            assert orig_stats["unpacked_files"] > 0
            assert orig_stats["executable_files"] > 0

            res1 = apply_patch(copied_asar, dict_path=default_dict_path())
            assert res1.already_patched is True
            assert res1.backup_created is False
            assert res1.backup_updated is False
            assert res1.orig_sha256 == ""
            assert any(".orig.bak" in w for w in res1.warnings)

            _assert_patched_and_reapply_valid(
                tmp_path,
                copied_asar,
                orig_stats,
                orig_main_js=stripped_main,
                orig_preload_js=stripped_preload,
                expect_backup=False,
                orig_sha256=None,
            )

            with pytest.raises(PatchError, match="オリジナルバックアップが見つかりません"):
                restore_backup(copied_asar)

    real_stat_after = real_app_asar.stat()
    assert real_stat_after.st_size == real_stat_before.st_size
    assert real_stat_after.st_mtime_ns == real_stat_before.st_mtime_ns
    if real_bak_stat_before is not None:
        real_bak_stat_after = real_backup_asar.stat()
        assert real_bak_stat_after.st_size == real_bak_stat_before.st_size
        assert real_bak_stat_after.st_mtime_ns == real_bak_stat_before.st_mtime_ns
