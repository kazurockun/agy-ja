"""Windows バッチランチャー (agy-ja.bat) の動作検証テスト。"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import struct
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
BAT_PATH = REPO_ROOT / "agy-ja.bat"
ASAR_BLOCK_SIZE = 4 * 1024 * 1024

pytestmark = pytest.mark.skipif(
    sys.platform != "win32",
    reason="cmd.exe バッチランチャーのテストは Windows 環境専用です",
)


def _make_integrity(data: bytes) -> dict[str, object]:
    digest = hashlib.sha256(data).hexdigest()
    return {
        "algorithm": "SHA256",
        "hash": digest,
        "blockSize": ASAR_BLOCK_SIZE,
        "blocks": [digest],
    }


def _create_dummy_asar(dest_path: Path, *, version: str = "2.33.0") -> Path:
    """テスト用の最小 ASAR アーカイブを tmp_path 上に生成する。"""
    pkg_bytes = json.dumps({"name": "antigravity", "version": version}).encode("utf-8")
    main_bytes = b'"use strict";\n// dummy main.js\n'
    preload_bytes = b'"use strict";\n// dummy preload.js\n'

    payload = pkg_bytes + main_bytes + preload_bytes
    header = {
        "files": {
            "dist": {
                "files": {
                    "main.js": {
                        "size": len(main_bytes),
                        "offset": str(len(pkg_bytes)),
                        "integrity": _make_integrity(main_bytes),
                    },
                    "preload.js": {
                        "size": len(preload_bytes),
                        "offset": str(len(pkg_bytes) + len(main_bytes)),
                        "integrity": _make_integrity(preload_bytes),
                    },
                }
            },
            "package.json": {
                "size": len(pkg_bytes),
                "offset": "0",
                "integrity": _make_integrity(pkg_bytes),
            },
        }
    }

    header_bytes = json.dumps(header, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    str_len = len(header_bytes)
    align_pad = (4 - (str_len % 4)) % 4
    p3 = 4 + str_len + align_pad
    p2 = 4 + p3
    p1 = 4
    prefix = struct.pack("<IIII", p1, p2, p3, str_len)

    dest_path.parent.mkdir(parents=True, exist_ok=True)
    dest_path.write_bytes(prefix + header_bytes + (b"\x00" * align_pad) + payload)
    return dest_path


def _run_bat(
    args: list[str],
    *,
    stdin_bytes: bytes | None = None,
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
    timeout: float = 15.0,
) -> subprocess.CompletedProcess[bytes]:
    """cmd.exe /c 経由で agy-ja.bat を実行する。"""
    return subprocess.run(
        ["cmd.exe", "/c", str(BAT_PATH), *args],
        input=stdin_bytes,
        cwd=cwd or REPO_ROOT,
        env=env,
        capture_output=True,
        timeout=timeout,
        check=False,
    )


def test_launcher_encoding_crlf_bom_and_required_directives() -> None:
    """UTF-8 (BOM なし)・CRLF 改行であり、必須ラベルと設定を含むこと。"""
    assert BAT_PATH.is_file()
    raw = BAT_PATH.read_bytes()

    assert not raw.startswith(b"\xef\xbb\xbf"), "UTF-8 BOM が含まれていてはいけません"
    assert b"\r\n" in raw, "CRLF 改行が含まれていません"
    assert raw.replace(b"\r\n", b"").count(b"\n") == 0, "LF のみの行が存在します"

    text = raw.decode("utf-8")
    required_tokens = (
        "@echo off",
        "setlocal EnableExtensions",
        "chcp 65001 >nul",
        'set "PYTHONUTF8=1"',
        'set "PYTHONPATH=%~dp0src"',
        "where python >nul 2>&1",
        'if not "%~1"==""',
        "python -m agy_ja %*",
        ":menu",
        ":run_cmd",
        ":exit_error",
    )
    for token in required_tokens:
        assert token in text, f"必須トークンが見つかりません: {token}"


def test_launcher_help_lists_all_subcommands() -> None:
    """--help が終了コード 0 で全 5 サブコマンド一覧を UTF-8 出力すること。"""
    proc = _run_bat(["--help"])
    stdout = proc.stdout.decode("utf-8")
    stderr = proc.stderr.decode("utf-8")

    assert proc.returncode == 0, stderr
    assert "usage: agy-ja" in stdout
    for subcommand in ("status", "apply", "restore", "extract", "merge-dict", "validate-dict"):
        assert subcommand in stdout


def test_launcher_validate_dict_from_repo_and_external_cwd(tmp_path: Path) -> None:
    """validate-dict が終了コード 0 であり、別 cwd や既存 PYTHONPATH でも動作すること。"""
    proc_repo = _run_bat(["validate-dict"])
    stdout_repo = proc_repo.stdout.decode("utf-8")
    assert proc_repo.returncode == 0, proc_repo.stderr.decode("utf-8")
    assert "翻訳辞書の検証に成功しました" in stdout_repo

    polluted_env = os.environ.copy()
    polluted_env["PYTHONPATH"] = str(tmp_path / "nonexistent_pythonpath")
    proc_ext = _run_bat(["validate-dict"], cwd=tmp_path, env=polluted_env)
    assert proc_ext.returncode == 0, proc_ext.stderr.decode("utf-8")
    assert "翻訳辞書の検証に成功しました" in proc_ext.stdout.decode("utf-8")


def test_launcher_status_missing_asar_propagates_exit_code_1(tmp_path: Path) -> None:
    """存在しない --asar 指定時に終了コード 1 を正確に伝播すること。"""
    missing_asar = tmp_path / "missing dir" / "app.asar"
    proc = _run_bat(["status", "--asar", str(missing_asar)])

    assert proc.returncode == 1
    stderr = proc.stderr.decode("utf-8")
    assert "エラー:" in stderr


def test_launcher_status_and_dry_run_with_dummy_asar(tmp_path: Path) -> None:
    """スペースを含む tmp_path 上のダミー ASAR に対してパススルーで終了コード 0 になること。"""
    dummy_asar = _create_dummy_asar(tmp_path / "space path" / "resources" / "app.asar")
    before_bytes = dummy_asar.read_bytes()

    status_proc = _run_bat(["status", "--asar", str(dummy_asar), "--json"])
    assert status_proc.returncode == 0, status_proc.stderr.decode("utf-8")
    payload = json.loads(status_proc.stdout.decode("utf-8"))
    assert payload["asar_path"] == str(dummy_asar)
    assert payload["app_version"] == "2.33.0"
    assert payload["is_patched"] is False

    dry_proc = _run_bat(["apply", "--asar", str(dummy_asar), "--dry-run"])
    assert dry_proc.returncode == 0, dry_proc.stderr.decode("utf-8")
    assert "[DRY-RUN]" in dry_proc.stdout.decode("utf-8")
    assert dummy_asar.read_bytes() == before_bytes

    restore_proc = _run_bat(["restore", "--asar", str(dummy_asar)])
    assert restore_proc.returncode == 1
    assert "エラー:" in restore_proc.stderr.decode("utf-8")


def test_launcher_interactive_menu_exit_and_safe_validate() -> None:
    """引数なし起動の対話メニューで '0' 即終了と '4' (validate-dict) 安全実行を確認する。"""
    exit_proc = _run_bat([], stdin_bytes=b"0\r\n")
    exit_stdout = exit_proc.stdout.decode("utf-8")
    assert exit_proc.returncode == 0, exit_proc.stderr.decode("utf-8")
    for menu_label in (
        "1. 状態確認 (status)",
        "2. 日本語化パッチを適用 (apply)",
        "3. オリジナルへ復元 (restore)",
        "4. 翻訳辞書の構文チェック (validate-dict)",
        "5. 更新差分を確認 (extract)",
        "0. 終了",
        "番号を入力してください (0-5):",
    ):
        assert menu_label in exit_stdout

    # 実機に影響する番号 (1, 2, 3) は一切渡さず、辞書構文チェック (4) のみ確認する。
    validate_proc = _run_bat([], stdin_bytes=b"4\r\n")
    validate_stdout = validate_proc.stdout.decode("utf-8")
    assert validate_proc.returncode == 0, validate_proc.stderr.decode("utf-8")
    assert "翻訳辞書の検証に成功しました" in validate_stdout

    invalid_proc = _run_bat([], stdin_bytes=b"9\r\n")
    invalid_stdout = invalid_proc.stdout.decode("utf-8")
    assert invalid_proc.returncode == 0, invalid_proc.stderr.decode("utf-8")
    assert "無効な選択です" in invalid_stdout


def test_launcher_missing_python_jumps_to_exit_error() -> None:
    """PATH に python が存在しない場合は :exit_error で終了コード 1 を返すこと。"""
    system_root = os.environ.get("SystemRoot", r"C:\Windows")
    minimal_path = str(Path(system_root) / "System32")
    if shutil.which("python", path=minimal_path) is not None:
        pytest.skip("System32 配下に python が存在するためスキップ")

    env = os.environ.copy()
    env["PATH"] = minimal_path
    proc = _run_bat(["--help"], env=env)

    assert proc.returncode == 1
    stderr = proc.stderr.decode("utf-8")
    assert "Python" in stderr
