"""CLI エントリポイント (agy_ja.cli / __main__) のテストスイート。"""

from __future__ import annotations

import hashlib
import io
import json
import os
import struct
import subprocess
import sys
import zipfile
from pathlib import Path
from typing import NoReturn

import pytest

from agy_ja import BACKUP_SUFFIX, META_SUFFIX, PATCH_VERSION
from agy_ja.cli import EXIT_ERROR, EXIT_LOCKED, EXIT_OK, build_parser, main
from agy_ja.patcher import FileLockedError

REPO_ROOT = Path(__file__).resolve().parents[1]
REAL_DICT_PATH = REPO_ROOT / "dict" / "settings-ja.json"


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _build_dummy_asar(dest: Path, files: dict[str, bytes]) -> Path:
    data_parts: list[bytes] = []
    offset = 0
    root_files: dict[str, object] = {}

    for rel_path, content in sorted(files.items()):
        parts = rel_path.split("/")
        current = root_files
        for folder in parts[:-1]:
            node = current.setdefault(folder, {"files": {}})
            assert isinstance(node, dict)
            nested = node["files"]
            assert isinstance(nested, dict)
            current = nested
        digest = _sha256_bytes(content)
        current[parts[-1]] = {
            "size": len(content),
            "offset": str(offset),
            "integrity": {
                "algorithm": "SHA256",
                "hash": digest,
                "blockSize": 4 * 1024 * 1024,
                "blocks": [digest],
            },
        }
        data_parts.append(content)
        offset += len(content)

    header_bytes = json.dumps(
        {"files": root_files},
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")
    str_len = len(header_bytes)
    align_pad = (4 - (str_len % 4)) % 4
    p3 = 4 + str_len + align_pad
    p2 = 4 + p3
    p1 = 4
    prefix = struct.pack("<IIII", p1, p2, p3, str_len)

    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(prefix + header_bytes + (b"\x00" * align_pad) + b"".join(data_parts))
    return dest


def _create_dummy_app_tree(root: Path, *, with_exe: bool = False) -> Path:
    asar_path = root / "resources" / "app.asar"
    _build_dummy_asar(
        asar_path,
        {
            "package.json": json.dumps(
                {"name": "antigravity", "version": "2.33.0-test"}
            ).encode("utf-8"),
            "dist/main.js": b'"use strict";\nconsole.log("main");\n',
            "dist/preload.js": b'"use strict";\nconsole.log("preload");\n',
        },
    )
    if with_exe:
        exe_path = root / "Antigravity.exe"
        exe_path.write_bytes(b"MZ")
    return asar_path


def _build_dummy_language_server(dest: Path, main_js_text: str) -> Path:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("index.html", "<!doctype html><html><body></body></html>")
        zf.writestr("main.js", main_js_text.encode("utf-8"))
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(b"MZ_PREFIX_NOISE" + buf.getvalue() + b"TAIL_NOISE")
    return dest


def test_build_parser_defines_all_subcommands() -> None:
    parser = build_parser()
    assert parser.prog == "agy-ja"
    args_status = parser.parse_args(["status", "--json"])
    assert args_status.command == "status"
    assert args_status.json is True

    args_extract = parser.parse_args(
        [
            "extract",
            "--limit",
            "5",
            "--baseline",
            "prev.json",
            "--emit-template",
            "tmpl.json",
        ]
    )
    assert args_extract.command == "extract"
    assert args_extract.limit == 5
    assert args_extract.baseline == Path("prev.json")
    assert args_extract.emit_template == Path("tmpl.json")

    args_merge = parser.parse_args(
        [
            "merge-dict",
            "--template",
            "tmpl.json",
            "--dict",
            "dict.json",
            "--apply",
            "--target-app-version",
            "2.34.0",
            "--dict-version",
            "2.0.1",
        ]
    )
    assert args_merge.command == "merge-dict"
    assert args_merge.template == Path("tmpl.json")
    assert args_merge.dict == Path("dict.json")
    assert args_merge.apply is True
    assert args_merge.target_app_version == "2.34.0"
    assert args_merge.dict_version == "2.0.1"


def test_validate_dict_real_and_broken(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # 実 dict/settings-ja.json を指定した場合（デフォルト解決も含む）
    code_default = main(["validate-dict"])
    out_default = capsys.readouterr()
    assert code_default == EXIT_OK
    assert "翻訳辞書の検証に成功しました" in out_default.out
    assert "exact 件数" in out_default.out
    assert "patterns 件数" in out_default.out

    code_explicit = main(["validate-dict", "--dict", str(REAL_DICT_PATH)])
    out_explicit = capsys.readouterr()
    assert code_explicit == EXIT_OK
    assert str(REAL_DICT_PATH) in out_explicit.out

    # 破損 JSON 辞書
    broken_json = tmp_path / "broken.json"
    broken_json.write_text("{not valid json", encoding="utf-8")
    code_broken = main(["validate-dict", "--dict", str(broken_json)])
    out_broken = capsys.readouterr()
    assert code_broken == EXIT_ERROR
    assert "エラー:" in out_broken.err

    # スキーマ不正辞書 (exact 欠落)
    bad_schema = tmp_path / "bad_schema.json"
    bad_schema.write_text('{"patterns": []}', encoding="utf-8")
    code_schema = main(["validate-dict", "--dict", str(bad_schema)])
    out_schema = capsys.readouterr()
    assert code_schema == EXIT_ERROR
    assert "エラー:" in out_schema.err


def test_status_apply_dry_run_apply_and_restore_roundtrip(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    asar_path = _create_dummy_app_tree(tmp_path / "app")
    original_bytes = asar_path.read_bytes()
    original_sha = _sha256_bytes(original_bytes)
    backup_path = asar_path.with_name(asar_path.name + BACKUP_SUFFIX)
    meta_path = asar_path.with_name(asar_path.name + META_SUFFIX)

    # 1. 初回 status（通常表示）
    code = main(["status", "--asar", str(asar_path), "--dict", str(REAL_DICT_PATH)])
    captured = capsys.readouterr()
    assert code == EXIT_OK
    assert "2.33.0-test" in captured.out
    assert "未適用" in captured.out
    assert "未作成" in captured.out
    assert "辞書パス解決優先順位" in captured.out

    # 2. 初回 status（--json）
    code = main(["status", "--asar", str(asar_path), "--dict", str(REAL_DICT_PATH), "--json"])
    captured = capsys.readouterr()
    assert code == EXIT_OK
    status_before = json.loads(captured.out)
    assert status_before["app_version"] == "2.33.0-test"
    assert status_before["is_patched"] is False
    assert status_before["backup_exists"] is False
    assert status_before["dict_valid"] is True

    # 3. apply --dry-run（ファイル無変更）
    code = main(
        ["apply", "--asar", str(asar_path), "--dict", str(REAL_DICT_PATH), "--dry-run"]
    )
    captured = capsys.readouterr()
    assert code == EXIT_OK
    assert "[DRY-RUN]" in captured.out
    assert "ファイルは変更されていません" in captured.out
    assert asar_path.read_bytes() == original_bytes
    assert not backup_path.exists()
    assert not meta_path.exists()

    # 4. apply（本番適用）
    code = main(["apply", "--asar", str(asar_path), "--dict", str(REAL_DICT_PATH)])
    captured = capsys.readouterr()
    assert code == EXIT_OK
    assert "日本語化パッチを適用しました" in captured.out
    assert "Antigravity を起動して Settings を開くと日本語化されます。" in captured.out
    assert backup_path.is_file()
    assert meta_path.is_file()
    assert _sha256_bytes(backup_path.read_bytes()) == original_sha
    assert asar_path.read_bytes() != original_bytes

    # 5. 2回目 apply（冪等再適用）
    code = main(["apply", "--asar", str(asar_path), "--dict", str(REAL_DICT_PATH)])
    captured = capsys.readouterr()
    assert code == EXIT_OK
    assert "再適用しました" in captured.out
    assert "Antigravity を起動して Settings を開くと日本語化されます。" in captured.out

    # 6. 適用後 status
    code = main(["status", "--asar", str(asar_path), "--dict", str(REAL_DICT_PATH)])
    captured = capsys.readouterr()
    assert code == EXIT_OK
    assert "適用済み" in captured.out
    assert PATCH_VERSION in captured.out

    code = main(["status", "--asar", str(asar_path), "--dict", str(REAL_DICT_PATH), "--json"])
    captured = capsys.readouterr()
    assert code == EXIT_OK
    status_after = json.loads(captured.out)
    assert status_after["is_patched"] is True
    assert status_after["patch_version"] == PATCH_VERSION
    assert status_after["backup_exists"] is True
    assert status_after["backup_valid"] is True

    # 7. restore（原本復元）
    code = main(["restore", "--asar", str(asar_path)])
    captured = capsys.readouterr()
    assert code == EXIT_OK
    assert "オリジナルバックアップから app.asar を復元しました" in captured.out
    assert "一致" in captured.out
    assert original_sha in captured.out
    assert asar_path.read_bytes() == original_bytes
    assert backup_path.is_file()


def test_status_displays_warnings_when_env_dict_missing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    asar_path = _create_dummy_app_tree(tmp_path / "app_warn")
    missing_env_dict = tmp_path / "nonexistent_env_dict.json"
    monkeypatch.setenv("ANTIGRAVITY_SETTINGS_JA_DICT", str(missing_env_dict))

    code = main(["status", "--asar", str(asar_path)])
    captured = capsys.readouterr()
    assert code == EXIT_OK
    assert "警告:" in captured.out
    assert "ANTIGRAVITY_SETTINGS_JA_DICT" in captured.out


def test_locked_errors_return_exit_code_2_with_quit_guidance(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    asar_path = _create_dummy_app_tree(tmp_path / "app_locked", with_exe=True)
    original_bytes = asar_path.read_bytes()

    # 1. ProcessRunningError (実 Antigravity.exe 稼働検出モック)
    monkeypatch.setattr(
        "agy_ja.patcher.find_running_antigravity_pids",
        lambda image_name="Antigravity.exe": [4321],
    )
    code_apply_proc = main(["apply", "--asar", str(asar_path), "--dict", str(REAL_DICT_PATH)])
    cap_apply_proc = capsys.readouterr()
    assert code_apply_proc == EXIT_LOCKED
    assert "Quit" in cap_apply_proc.err
    assert "4321" in cap_apply_proc.err
    assert asar_path.read_bytes() == original_bytes

    # restore でもプロセス稼働時は EXIT_LOCKED (まず skip で適用しておく)
    code_apply_skip = main(
        [
            "apply",
            "--asar",
            str(asar_path),
            "--dict",
            str(REAL_DICT_PATH),
            "--skip-process-check",
        ]
    )
    capsys.readouterr()
    assert code_apply_skip == EXIT_OK

    code_restore_proc = main(["restore", "--asar", str(asar_path)])
    cap_restore_proc = capsys.readouterr()
    assert code_restore_proc == EXIT_LOCKED
    assert "Quit" in cap_restore_proc.err

    # 2. FileLockedError (os.replace が PermissionError の場合)
    monkeypatch.setattr(
        "agy_ja.patcher.find_running_antigravity_pids",
        lambda image_name="Antigravity.exe": [],
    )

    def _raise_permission(*_args: object, **_kwargs: object) -> NoReturn:
        raise PermissionError("Access is denied")

    monkeypatch.setattr("agy_ja.patcher.os.replace", _raise_permission)
    code_perm = main(["apply", "--asar", str(asar_path), "--dict", str(REAL_DICT_PATH)])
    cap_perm = capsys.readouterr()
    assert code_perm == EXIT_LOCKED
    assert "Quit" in cap_perm.err

    # 3. Quit 文言を含まない FileLockedError でも CLI が終了手順を補完して stderr に出力する
    def _raise_custom_locked(*_args: object, **_kwargs: object) -> NoReturn:
        raise FileLockedError("対象ファイルが他のプロセスに使用されています")

    monkeypatch.setattr("agy_ja.cli.apply_patch", _raise_custom_locked)
    code_custom = main(["apply", "--asar", str(asar_path), "--dict", str(REAL_DICT_PATH)])
    cap_custom = capsys.readouterr()
    assert code_custom == EXIT_LOCKED
    assert "Quit" in cap_custom.err
    assert "システムトレイ" in cap_custom.err


def test_general_error_cases_return_exit_code_1(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    missing_asar = tmp_path / "missing" / "app.asar"
    assert main(["status", "--asar", str(missing_asar)]) == EXIT_ERROR
    assert "エラー:" in capsys.readouterr().err

    # 破損 ASAR (AsarError)
    corrupt_asar = tmp_path / "corrupt.asar"
    corrupt_asar.write_bytes(b"NOT_AN_ASAR_ARCHIVE")
    assert main(["status", "--asar", str(corrupt_asar)]) == EXIT_ERROR
    assert "エラー:" in capsys.readouterr().err

    # バックアップ不在時の restore (PatchError)
    dummy_asar = _create_dummy_app_tree(tmp_path / "nobak")
    assert main(["restore", "--asar", str(dummy_asar)]) == EXIT_ERROR
    assert "エラー:" in capsys.readouterr().err

    # ZIP 不在バイナリでの extract (ExtractionError)
    bad_ls = tmp_path / "language_server.exe"
    bad_ls.write_bytes(b"MZ_NO_EMBEDDED_ZIP")
    assert main(["extract", "--ls-exe", str(bad_ls), "--dict", str(REAL_DICT_PATH)]) == EXIT_ERROR
    assert "エラー:" in capsys.readouterr().err

    # 負の --limit (ValueError)
    assert main(["extract", "--ls-exe", str(bad_ls), "--limit", "-1"]) == EXIT_ERROR
    assert "エラー:" in capsys.readouterr().err


def test_extract_subcommand_summary_limit_and_json_output(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    main_js_content = "\n".join(
        [
            'const a = { title: "General", label: "Appearance" };',
            'const b = { title: "Candidate Alpha", label: "Candidate Beta" };',
            'const c = { title: "Candidate Gamma", label: "Candidate Delta" };',
            'const d = { title: "Candidate Epsilon", label: "Candidate Zeta" };',
            'const e = { title: "Candidate Eta", label: "Candidate Theta" };',
        ]
    )
    app_dir = tmp_path / "ext_app"
    asar_path = _create_dummy_app_tree(app_dir)
    ls_exe_path = _build_dummy_language_server(
        app_dir / "resources" / "bin" / "language_server.exe",
        main_js_content,
    )

    test_dict = tmp_path / "test-dict.json"
    test_dict.write_text(
        json.dumps(
            {
                "exact": {
                    "General": "一般",
                    "Appearance": "外観",
                    "Obsolete Setting Key": "廃止された設定キー",
                },
                "patterns": [],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    output_json = tmp_path / "reports" / "nested" / "coverage.json"

    code = main(
        [
            "extract",
            "--ls-exe",
            str(ls_exe_path),
            "--dict",
            str(test_dict),
            "--output",
            str(output_json),
            "--limit",
            "5",
        ]
    )
    captured = capsys.readouterr()
    assert code == EXIT_OK
    assert "バンドル一致件数       : 2 件" in captured.out
    assert "バンドル未検出キー数   : 1 件" in captured.out
    assert "未翻訳候補数           : 8 件" in captured.out
    assert "Obsolete Setting Key" in captured.out
    assert "... 他 3 件" in captured.out
    assert output_json.is_file()

    saved = json.loads(output_json.read_text(encoding="utf-8"))
    assert saved["total_exact_keys"] == 3
    assert saved["matched_count"] == 2
    assert saved["missing_in_bundle_count"] == 1
    assert saved["untranslated_count"] == 8
    assert saved["missing_in_bundle_keys"] == ["Obsolete Setting Key"]

    # --asar 経由での language_server.exe 自動解決も確認
    code_via_asar = main(
        [
            "extract",
            "--asar",
            str(asar_path),
            "--dict",
            str(test_dict),
            "--limit",
            "0",
        ]
    )
    captured_via_asar = capsys.readouterr()
    assert code_via_asar == EXIT_OK
    assert "表示上限 0 のため省略" in captured_via_asar.out


def test_python_module_subprocess_help_and_error() -> None:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(REPO_ROOT / "src")

    completed_help = subprocess.run(
        [sys.executable, "-m", "agy_ja", "--help"],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    assert completed_help.returncode == 0
    assert "usage: agy-ja" in completed_help.stdout
    for subcmd in (
        "status",
        "apply",
        "restore",
        "extract",
        "validate-dict",
        "merge-dict",
    ):
        assert subcmd in completed_help.stdout

    completed_merge_help = subprocess.run(
        [sys.executable, "-m", "agy_ja", "merge-dict", "--help"],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    assert completed_merge_help.returncode == 0
    assert "--template" in completed_merge_help.stdout
    assert "--apply" in completed_merge_help.stdout

    missing_asar = REPO_ROOT / ".nonexistent_dummy_asar_for_test.asar"
    completed_err = subprocess.run(
        [sys.executable, "-m", "agy_ja", "status", "--asar", str(missing_asar)],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    assert completed_err.returncode == EXIT_ERROR


def test_extract_meta_baseline_emit_template_and_same_path_rejection(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    app_dir = tmp_path / "ext_meta_app"
    _create_dummy_app_tree(app_dir)
    ls_exe_path = _build_dummy_language_server(
        app_dir / "resources" / "bin" / "language_server.exe",
        "\n".join(
            [
                'const s1 = ["antigravity.setting.alpha", '
                '{ isProviderSetting: true, screen: "General", label: "General Settings" }];',
                'const s2 = { title: "general settings", label: "New Candidate" };',
                'const s3 = { title: "Conflict Label" };',
            ]
        ),
    )

    test_dict = tmp_path / "dict.json"
    test_dict.write_text(
        json.dumps(
            {
                "meta": {"version": "1.2.3", "targetAppVersion": "2.33.0-test"},
                "exact": {
                    "General Settings": "一般設定",
                    "Conflict Label ": "競合訳A",
                    "conflict label": "競合訳B",
                    "Old Label": "旧ラベル訳",
                },
                "patterns": [],
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )

    # --output / --emit-template が --dict と同一パスなら拒否 (EXIT_ERROR)
    assert (
        main(
            [
                "extract",
                "--ls-exe",
                str(ls_exe_path),
                "--dict",
                str(test_dict),
                "--output",
                str(test_dict),
            ]
        )
        == EXIT_ERROR
    )
    assert "エラー:" in capsys.readouterr().err

    assert (
        main(
            [
                "extract",
                "--ls-exe",
                str(ls_exe_path),
                "--dict",
                str(test_dict),
                "--emit-template",
                str(test_dict),
            ]
        )
        == EXIT_ERROR
    )
    assert "エラー:" in capsys.readouterr().err

    same_out = tmp_path / "same_extract_out.json"
    assert (
        main(
            [
                "extract",
                "--ls-exe",
                str(ls_exe_path),
                "--dict",
                str(test_dict),
                "--output",
                str(same_out),
                "--emit-template",
                str(same_out),
            ]
        )
        == EXIT_ERROR
    )
    same_out_err = capsys.readouterr().err
    assert "エラー:" in same_out_err
    assert "--output と --emit-template に同一パスは指定できません" in same_out_err
    assert not same_out.exists()

    baseline_path = tmp_path / "baseline.json"
    baseline_path.write_text(
        json.dumps(
            {
                "app_version": "2.32.0",
                "extractor_version": "1.0.0",
                "candidates": [
                    {"text": "Old Label"},
                    {"text": "Removed Candidate"},
                ],
                "setting_definitions": [
                    {
                        "setting_id": "antigravity.setting.alpha",
                        "screen": "General",
                        "label": "Old Label",
                        "description": "",
                    }
                ],
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )

    template_path = tmp_path / "out" / "template.json"
    code = main(
        [
            "extract",
            "--ls-exe",
            str(ls_exe_path),
            "--dict",
            str(test_dict),
            "--baseline",
            str(baseline_path),
            "--emit-template",
            str(template_path),
            "--limit",
            "10",
        ]
    )
    captured = capsys.readouterr()
    assert code == EXIT_OK
    assert "アプリバージョン       : 2.33.0-test" in captured.out
    assert "辞書バージョン         : 1.2.3" in captured.out
    assert "辞書対象アプリ版       : 2.33.0-test" in captured.out
    assert "使用辞書パス           :" in captured.out
    assert "バンドル SHA-256       :" in captured.out
    assert "抽出器バージョン       :" in captured.out
    assert "表記ゆれ既訳提案数     : 1 件" in captured.out
    assert "表記ゆれ競合数         : 1 件" in captured.out
    assert "抽出器バージョンが変化しています (1.0.0 ->" in captured.out
    assert "ベースライン比 追加候補" in captured.out
    assert "New Candidate" in captured.out
    assert "ベースライン比 削除候補" in captured.out
    assert "Removed Candidate" in captured.out
    assert "antigravity.setting.alpha.label" in captured.out
    assert "旧原文='Old Label' | 新原文='General Settings' | 旧訳='旧ラベル訳'" in captured.out

    assert template_path.is_file()
    raw_bytes = template_path.read_bytes()
    assert not raw_bytes.startswith(b"\xef\xbb\xbf")
    template_data = json.loads(raw_bytes.decode("utf-8"))
    assert "New Candidate" in template_data["exact"]
    assert template_data["exact"]["New Candidate"] == ""
    assert len(template_data["variant_suggestions"]) == 1
    assert len(template_data["variant_conflicts"]) == 1


def test_merge_dict_dry_run_apply_conflict_and_same_path(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    dict_path = tmp_path / "settings-ja.json"
    initial_dict = {
        "meta": {"version": "1.0.0", "targetAppVersion": "2.33.0"},
        "exact": {"General": "一般"},
        "patterns": [],
    }
    dict_path.write_text(json.dumps(initial_dict, ensure_ascii=False, indent=2), encoding="utf-8")
    before_text = dict_path.read_text(encoding="utf-8")

    template_path = tmp_path / "translated-template.json"
    template_path.write_text(
        json.dumps(
            {
                "exact": {
                    "General": "一般",
                    "New Setting": "新しい設定",
                    "Untranslated": "",
                }
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )

    # 1. ドライラン（既定）
    code_dry = main(
        [
            "merge-dict",
            "--template",
            str(template_path),
            "--dict",
            str(dict_path),
            "--target-app-version",
            "2.34.0",
            "--dict-version",
            "1.1.0",
        ]
    )
    cap_dry = capsys.readouterr()
    assert code_dry == EXIT_OK
    assert "[DRY-RUN]" in cap_dry.out
    assert "追加件数       : 1 件" in cap_dry.out
    assert "無変更件数     : 1 件" in cap_dry.out
    assert "スキップ件数   : 1 件" in cap_dry.out
    assert "meta 更新      : あり" in cap_dry.out
    assert dict_path.read_text(encoding="utf-8") == before_text

    # 2. 本番適用 (--apply)
    code_apply = main(
        [
            "merge-dict",
            "--template",
            str(template_path),
            "--dict",
            str(dict_path),
            "--apply",
            "--target-app-version",
            "2.34.0",
            "--dict-version",
            "1.1.0",
        ]
    )
    cap_apply = capsys.readouterr()
    assert code_apply == EXIT_OK
    assert "翻訳辞書へマージを適用しました。" in cap_apply.out
    assert "meta 更新      : あり" in cap_apply.out
    updated = json.loads(dict_path.read_text(encoding="utf-8"))
    assert updated["exact"]["New Setting"] == "新しい設定"
    assert "Untranslated" not in updated["exact"]
    assert updated["meta"]["targetAppVersion"] == "2.34.0"
    assert updated["meta"]["version"] == "1.1.0"

    # 3. 競合エラー
    conflict_template = tmp_path / "conflict.json"
    conflict_template.write_text(
        json.dumps({"exact": {"General": "別訳"}}, ensure_ascii=False),
        encoding="utf-8",
    )
    assert (
        main(
            [
                "merge-dict",
                "--template",
                str(conflict_template),
                "--dict",
                str(dict_path),
            ]
        )
        == EXIT_ERROR
    )
    assert "エラー:" in capsys.readouterr().err

    # 4. 同一パス拒否
    assert (
        main(
            [
                "merge-dict",
                "--template",
                str(dict_path),
                "--dict",
                str(dict_path),
            ]
        )
        == EXIT_ERROR
    )
    assert "エラー:" in capsys.readouterr().err
