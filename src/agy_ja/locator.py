"""Antigravity 2.0 installation locator, version reader, and process detector."""

from __future__ import annotations

import csv
import json
import os
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from agy_ja.asar import AsarArchive, AsarError

__all__: Final[tuple[str, ...]] = (
    "AntigravityInstallation",
    "default_asar_candidates",
    "find_running_antigravity_pids",
    "has_sibling_antigravity_exe",
    "read_app_version",
    "resolve_asar_for_language_server",
    "resolve_asar_path",
    "resolve_language_server_path",
)


@dataclass(frozen=True, slots=True)
class AntigravityInstallation:
    """Antigravity 2.0 インストール先の主要パス情報。"""

    asar_path: Path
    resources_dir: Path
    app_root_dir: Path
    language_server_exe: Path | None = None


def default_asar_candidates() -> list[Path]:
    """既定の app.asar 探索候補パス一覧（優先順・重複除去済み）を返す。"""
    raw_candidates: list[Path] = []
    local_appdata = os.environ.get("LOCALAPPDATA", "").strip()
    if local_appdata:
        raw_candidates.append(
            Path(local_appdata) / "Programs" / "antigravity" / "resources" / "app.asar"
        )

    try:
        home_dir: Path | None = Path.home()
    except RuntimeError:
        home_dir = None

    if home_dir is not None:
        raw_candidates.append(
            home_dir / "AppData" / "Local" / "Programs" / "antigravity" / "resources" / "app.asar"
        )

    deduped: list[Path] = []
    seen: set[str] = set()
    for candidate in raw_candidates:
        norm_key = os.path.normcase(os.path.normpath(str(candidate)))
        if norm_key not in seen:
            seen.add(norm_key)
            deduped.append(candidate)
    return deduped


def resolve_asar_path(explicit: Path | None = None) -> Path:
    """app.asar のパスを解決する。不在時は FileNotFoundError を送出する。"""
    if explicit is not None:
        target = Path(explicit)
        if not target.is_file():
            raise FileNotFoundError(f"指定された app.asar が見つかりません: {target}")
        return target

    candidates = default_asar_candidates()
    for candidate in candidates:
        if candidate.is_file():
            return candidate

    checked = ", ".join(str(candidate) for candidate in candidates) if candidates else "(候補なし)"
    raise FileNotFoundError(
        f"Antigravity の app.asar が見つかりませんでした。確認した候補: {checked}"
    )


def resolve_language_server_path(
    explicit: Path | None = None,
    asar_path: Path | None = None,
) -> Path:
    """language_server.exe のパスを解決する。不在時は FileNotFoundError を送出する。"""
    if explicit is not None:
        target = Path(explicit)
        if not target.is_file():
            raise FileNotFoundError(
                f"指定された language_server.exe が見つかりません: {target}"
            )
        return target

    base_asar = Path(asar_path) if asar_path is not None else resolve_asar_path()
    candidate = base_asar.parent / "bin" / "language_server.exe"
    if not candidate.is_file():
        raise FileNotFoundError(f"language_server.exe が見つかりません: {candidate}")
    return candidate


def resolve_asar_for_language_server(ls_exe_path: Path) -> Path | None:
    """language_server.exe と同階層 (../app.asar) の app.asar を返す。不在時は None。"""
    candidate = Path(ls_exe_path).resolve().parent.parent / "app.asar"
    return candidate if candidate.is_file() else None


def read_app_version(asar_path: Path) -> str:
    """ASAR アーカイブ内 package.json の version を読み取る。取得不能時は 'unknown'。"""
    try:
        archive = AsarArchive.from_file(Path(asar_path))
        package_text = archive.read_text("package.json")
        payload: object = json.loads(package_text)
    except (OSError, AsarError, UnicodeDecodeError, json.JSONDecodeError):
        return "unknown"

    if not isinstance(payload, dict):
        return "unknown"

    version: object = payload.get("version")
    if isinstance(version, str):
        stripped = version.strip()
        if stripped:
            return stripped
    return "unknown"


def has_sibling_antigravity_exe(asar_path: Path) -> bool:
    """app.asar の上位アプリルートに Antigravity.exe が存在するかを返す。"""
    return (Path(asar_path).resolve().parent.parent / "Antigravity.exe").is_file()


def find_running_antigravity_pids(image_name: str = "Antigravity.exe") -> list[int]:
    """Windows 上で実行中の対象イメージ名の PID 一覧を返す。非 Windows 環境では空リスト。"""
    if sys.platform != "win32":
        return []

    expected_name = image_name.strip().lower()
    if not expected_name:
        return []

    completed = subprocess.run(
        ["tasklist", "/FI", f"IMAGENAME eq {image_name}", "/FO", "CSV", "/NH"],
        capture_output=True,
        text=True,
        encoding="mbcs",
        errors="replace",
        check=False,
    )
    stdout = (completed.stdout or "").replace("\x00", "")
    pids: list[int] = []
    for row in csv.reader(stdout.splitlines()):
        if len(row) < 2:
            continue
        if row[0].strip().lower() != expected_name:
            continue
        pid_text = row[1].strip()
        if not pid_text:
            continue
        try:
            pid = int(pid_text)
        except ValueError:
            continue
        if pid >= 0:
            pids.append(pid)
    return pids
