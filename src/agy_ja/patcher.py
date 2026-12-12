"""Idempotent ASAR patching, backup protection, atomic replacement, and status diagnostics."""

from __future__ import annotations

import hashlib
import json
import os
import re
import uuid
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Final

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
from agy_ja.asar import AsarArchive, AsarError
from agy_ja.locator import (
    find_running_antigravity_pids,
    has_sibling_antigravity_exe,
    read_app_version,
)

__all__: Final[tuple[str, ...]] = (
    "ApplyResult",
    "DictValidationError",
    "FileLockedError",
    "PatchError",
    "PatchStatus",
    "ProcessRunningError",
    "RestoreResult",
    "apply_patch",
    "build_injected_script",
    "default_dict_path",
    "default_repo_root",
    "default_runtime_dir",
    "inspect_status",
    "load_and_validate_dictionary",
    "load_dictionary_bytes",
    "restore_backup",
    "strip_injected_block",
    "validate_dictionary_file",
)

_PATCH_VERSION_LINE_RE: Final[re.Pattern[str]] = re.compile(
    r"^//\s*agy-settings-ja-patch-version:\s*(\S+)\s*$",
    re.MULTILINE,
)
_PLACEHOLDER_INDEX_RE: Final[re.Pattern[str]] = re.compile(r"\$([1-9])")
_COPY_CHUNK_SIZE: Final[int] = 1024 * 1024
_MAIN_TARGET_PATH: Final[str] = "dist/main.js"
_PRELOAD_TARGET_PATH: Final[str] = "dist/preload.js"


class PatchError(Exception):
    """パッチ適用・復元・検査に関する基底エラー。"""


class ProcessRunningError(PatchError):
    """Antigravity プロセス稼働中によりパッチ適用または復元できないエラー。"""

    def __init__(self, pids: list[int], message: str | None = None) -> None:
        self.pids: list[int] = list(pids)
        if message is None:
            pid_list = ", ".join(str(pid) for pid in self.pids) if self.pids else "不明"
            message = (
                f"Antigravity.exe が稼働中のため処理を実行できません (PID: {pid_list})。\n"
                "システムトレイの Antigravity アイコンを右クリック → 「Quit」で"
                "完全終了してから再実行してください。"
            )
        super().__init__(message)


class FileLockedError(PatchError):
    """ファイルロックまたはアクセス権限不足により書き換えに失敗したエラー。"""


class DictValidationError(PatchError):
    """翻訳辞書ファイルの読み込みまたはスキーマ検証に失敗したエラー。"""


@dataclass(frozen=True, slots=True)
class PatchStatus:
    """対象 app.asar・バックアップ・メタデータ・辞書・稼働プロセスの診断状態。"""

    asar_path: Path
    app_version: str
    asar_sha256: str
    main_patched: bool
    preload_patched: bool
    is_patched: bool
    main_patch_version: str | None
    preload_patch_version: str | None
    patch_version: str | None
    backup_path: Path
    backup_exists: bool
    backup_valid: bool
    backup_sha256: str | None
    meta_path: Path
    meta_exists: bool
    meta: dict[str, object] | None
    fallback_dict_path: Path
    fallback_dict_exists: bool
    resolved_dict_path: Path | None
    dict_source: str | None
    dict_valid: bool
    dict_exact_count: int
    dict_pattern_count: int
    dict_error: str | None
    running_pids: list[int]
    warnings: list[str]

    def to_dict(self) -> dict[str, object]:
        """JSON シリアライズ可能な辞書形式へ変換する。"""
        raw = asdict(self)
        for key in (
            "asar_path",
            "backup_path",
            "meta_path",
            "fallback_dict_path",
            "resolved_dict_path",
        ):
            val = raw.get(key)
            if isinstance(val, Path):
                raw[key] = str(val)
        return raw


@dataclass(frozen=True, slots=True)
class ApplyResult:
    """apply_patch の実行結果。"""

    asar_path: Path
    backup_path: Path
    meta_path: Path
    dict_path: Path
    fallback_dict_path: Path
    app_version: str
    patch_version: str
    orig_sha256: str
    patched_sha256: str
    already_patched: bool
    backup_created: bool
    backup_updated: bool
    previous_orig_sha256: str | None
    previous_app_version: str | None
    dict_exact_count: int
    dict_pattern_count: int
    dry_run: bool
    warnings: list[str]

    def to_dict(self) -> dict[str, object]:
        """JSON シリアライズ可能な辞書形式へ変換する。"""
        raw = asdict(self)
        for key in (
            "asar_path",
            "backup_path",
            "meta_path",
            "dict_path",
            "fallback_dict_path",
        ):
            val = raw.get(key)
            if isinstance(val, Path):
                raw[key] = str(val)
        return raw


@dataclass(frozen=True, slots=True)
class RestoreResult:
    """restore_backup の実行結果。"""

    asar_path: Path
    backup_path: Path
    meta_path: Path
    app_version: str
    orig_sha256: str
    restored_sha256: str
    backup_retained: bool
    warnings: list[str]

    def to_dict(self) -> dict[str, object]:
        """JSON シリアライズ可能な辞書形式へ変換する。"""
        raw = asdict(self)
        for key in ("asar_path", "backup_path", "meta_path"):
            val = raw.get(key)
            if isinstance(val, Path):
                raw[key] = str(val)
        return raw


def default_repo_root() -> Path:
    """agy-ja リポジトリルートパスを返す。"""
    return Path(__file__).resolve().parents[2]


def default_dict_path() -> Path:
    """既定の一次翻訳辞書ファイルパスを返す。"""
    return default_repo_root() / "dict" / "settings-ja.json"


def default_runtime_dir() -> Path:
    """既定のランタイム JS ディレクトリパスを返す。"""
    return default_repo_root() / "runtime"


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as fp:
        while chunk := fp.read(_COPY_CHUNK_SIZE):
            digest.update(chunk)
    return digest.hexdigest()


def _make_temp_path(dest: Path, suffix: str | None = None) -> Path:
    if suffix is not None:
        return dest.with_name(dest.name + suffix)
    return dest.with_name(f".{dest.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")


def _atomic_replace(src_tmp: Path, dest: Path) -> None:
    try:
        os.replace(src_tmp, dest)
    except PermissionError as exc:
        raise FileLockedError(
            f"ファイルがロックされているかアクセス権限がありません: {dest} ({exc})\n"
            "Antigravity が起動中の場合は、システムトレイアイコンを右クリック → 「Quit」で"
            "完全終了してから再実行してください。"
        ) from exc


def _atomic_write_bytes(dest: Path, data: bytes, *, tmp_path: Path | None = None) -> None:
    dest_path = Path(dest)
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    temp = tmp_path if tmp_path is not None else _make_temp_path(dest_path)
    try:
        try:
            with temp.open("wb") as fp:
                fp.write(data)
                fp.flush()
                os.fsync(fp.fileno())
        except PermissionError as exc:
            raise FileLockedError(
                f"一時ファイルへの書き込み権限がありません: {temp} ({exc})"
            ) from exc
        _atomic_replace(temp, dest_path)
    finally:
        temp.unlink(missing_ok=True)


def _write_copy_to_temp(src: Path, temp: Path) -> None:
    temp.parent.mkdir(parents=True, exist_ok=True)
    try:
        with Path(src).open("rb") as src_fp, temp.open("wb") as dst_fp:
            while chunk := src_fp.read(_COPY_CHUNK_SIZE):
                dst_fp.write(chunk)
            dst_fp.flush()
            os.fsync(dst_fp.fileno())
    except PermissionError as exc:
        raise FileLockedError(
            f"コピー先一時ファイルへの書き込み権限がありません: {temp} ({exc})"
        ) from exc


def _atomic_copy(src: Path, dest: Path, *, tmp_path: Path | None = None) -> None:
    dest_path = Path(dest)
    temp = tmp_path if tmp_path is not None else _make_temp_path(dest_path)
    try:
        _write_copy_to_temp(src, temp)
        _atomic_replace(temp, dest_path)
    finally:
        temp.unlink(missing_ok=True)


def _reject_duplicate_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    """JSON オブジェクト内の重複キーを検出し、重複時は DictValidationError を送出する。"""
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise DictValidationError(f"翻訳辞書 JSON に重複キーがあります: {key!r}")
        result[key] = value
    return result


def load_dictionary_bytes(raw_bytes: bytes, source_label: str = "<memory>") -> dict[str, object]:
    """翻訳辞書バイト列の構文・重複キー・スキーマを厳密検証し、パース済み辞書を返す。"""
    if raw_bytes.startswith(b"\xef\xbb\xbf"):
        raise DictValidationError(
            f"UTF-8 BOM 付き JSON はサポートされていません: {source_label}"
        )

    try:
        text = raw_bytes.decode("utf-8")
        parsed: object = json.loads(text, object_pairs_hook=_reject_duplicate_keys)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise DictValidationError(
            f"翻訳辞書 JSON の構文が不正です: {source_label} ({exc})"
        ) from exc

    if not isinstance(parsed, dict):
        raise DictValidationError(
            f"翻訳辞書のルート要素は JSON オブジェクトである必要があります: {source_label}"
        )

    exact_obj = parsed.get("exact")
    if not isinstance(exact_obj, dict):
        raise DictValidationError(
            f"翻訳辞書に 'exact' オブジェクトが存在しません: {source_label}"
        )

    for key, value in exact_obj.items():
        if not isinstance(key, str) or not isinstance(value, str):
            raise DictValidationError(
                f"翻訳辞書 'exact' のエントリは文字列ペアである必要があります: {key!r}"
            )
        if not key.strip() or not value.strip():
            raise DictValidationError(
                f"翻訳辞書 'exact' に空のキーまたは空の訳語は許可されません: {key!r}"
            )

    if "patterns" in parsed:
        patterns_obj = parsed["patterns"]
        if not isinstance(patterns_obj, list):
            raise DictValidationError(
                f"翻訳辞書の 'patterns' は配列である必要があります: {source_label}"
            )
        seen_ids: set[str] = set()
        for idx, item in enumerate(patterns_obj):
            if not isinstance(item, dict):
                raise DictValidationError(
                    f"翻訳辞書 'patterns[{idx}]' はオブジェクトである必要があります"
                )
            id_val = item.get("id")
            if not isinstance(id_val, str) or not id_val.strip():
                raise DictValidationError(
                    f"翻訳辞書 'patterns[{idx}].id' は非空文字列である必要があります"
                )
            if id_val in seen_ids:
                raise DictValidationError(
                    f"翻訳辞書 'patterns[{idx}].id' が重複しています: {id_val!r}"
                )
            seen_ids.add(id_val)

            regex_val = item.get("regex")
            replace_val = item.get("replace")
            if not isinstance(regex_val, str) or regex_val == "":
                raise DictValidationError(
                    f"翻訳辞書 'patterns[{idx}].regex' は非空文字列である必要があります"
                )
            if not isinstance(replace_val, str):
                raise DictValidationError(
                    f"翻訳辞書 'patterns[{idx}].replace' は文字列である必要があります"
                )
            try:
                compiled = re.compile(regex_val)
            except re.error as exc:
                raise DictValidationError(
                    f"翻訳辞書 'patterns[{idx}].regex' の正規表現が不正です: {exc}"
                ) from exc

            for match in _PLACEHOLDER_INDEX_RE.finditer(replace_val):
                group_num = int(match.group(1))
                if group_num < 1 or group_num > compiled.groups:
                    raise DictValidationError(
                        f"翻訳辞書 'patterns[{idx}].replace' のグループ参照 ${group_num} が "
                        f"正規表現のキャプチャグループ数 ({compiled.groups}) を超えています"
                    )

            if "translateGroups" in item:
                groups_val = item["translateGroups"]
                if not isinstance(groups_val, list):
                    raise DictValidationError(
                        f"翻訳辞書 'patterns[{idx}].translateGroups' は配列である必要があります"
                    )
                for group_idx in groups_val:
                    if (
                        not isinstance(group_idx, int)
                        or isinstance(group_idx, bool)
                        or group_idx < 1
                        or group_idx > compiled.groups
                    ):
                        raise DictValidationError(
                            f"翻訳辞書 'patterns[{idx}].translateGroups' は "
                            f"1..{compiled.groups} の正整数配列である必要があります: {group_idx!r}"
                        )

    return parsed


def load_and_validate_dictionary(dict_path: Path) -> dict[str, object]:
    """翻訳辞書ファイルを読み込み、厳密検証したパース済み辞書を返す。"""
    target = Path(dict_path)
    try:
        raw_bytes = target.read_bytes()
    except OSError as exc:
        raise DictValidationError(
            f"翻訳辞書ファイルを読み込めません: {target} ({exc})"
        ) from exc
    return load_dictionary_bytes(raw_bytes, source_label=str(target))


def validate_dictionary_file(dict_path: Path) -> tuple[int, int]:
    """翻訳辞書 JSON の構文とスキーマを検証し、(exact件数, patterns件数) を返す。"""
    parsed = load_and_validate_dictionary(dict_path)
    exact_obj = parsed["exact"]
    assert isinstance(exact_obj, dict)
    patterns_obj = parsed.get("patterns")
    patterns_count = len(patterns_obj) if isinstance(patterns_obj, list) else 0
    return len(exact_obj), patterns_count


def strip_injected_block(source: str, start_marker: str, end_marker: str) -> tuple[str, bool]:
    """注入済みマーカーブロック（先行 \\n; と末尾 \\n を含む）を除去し、(cleaned, found) を返す。"""
    start_count = source.count(start_marker)
    end_count = source.count(end_marker)

    if start_count == 0 and end_count == 0:
        return source, False
    if start_count != 1 or end_count != 1:
        raise PatchError(
            "パッチマーカーの対応が破損しています: "
            f"start={start_count}, end={end_count} ({start_marker})"
        )

    start_idx = source.index(start_marker)
    end_idx = source.index(end_marker)
    if end_idx < start_idx + len(start_marker):
        raise PatchError(
            f"終了マーカーが開始マーカーより前に位置しています: {start_marker}"
        )

    if start_idx >= 3 and source[start_idx - 3 : start_idx] == "\r\n;":
        cut_start = start_idx - 3
    elif start_idx >= 2 and source[start_idx - 2 : start_idx] == "\n;":
        cut_start = start_idx - 2
    elif start_idx == 1 and source[0] == ";":
        cut_start = 0
    elif start_idx >= 2 and source[start_idx - 2 : start_idx] == "\r\n":
        cut_start = start_idx - 2
    elif start_idx >= 1 and source[start_idx - 1 : start_idx] == "\n":
        cut_start = start_idx - 1
    else:
        cut_start = start_idx

    end_after = end_idx + len(end_marker)
    if source[end_after : end_after + 2] == "\r\n":
        cut_end = end_after + 2
    elif source[end_after : end_after + 1] == "\n":
        cut_end = end_after + 1
    else:
        cut_end = end_after

    cleaned = source[:cut_start] + source[cut_end:]
    return cleaned, True


def build_injected_script(
    template_text: str,
    start_marker: str,
    end_marker: str,
    replacements: dict[str, str],
) -> str:
    """プレースホルダーを安全置換し、ASI 安全なマーカー付き注入ブロックを生成する。"""
    body = template_text.strip("\r\n")
    if start_marker in body or end_marker in body:
        raise PatchError("注入テンプレート内にマーカー文字列が重複して含まれています。")

    for key, val in replacements.items():
        quoted_placeholder = f'"{key}"'
        if quoted_placeholder not in body:
            raise PatchError(
                f"テンプレート内にプレースホルダー {quoted_placeholder} が見つかりません。"
            )
        without_quoted = body.replace(quoted_placeholder, "")
        if key in without_quoted:
            raise PatchError(
                f"テンプレート内に引用符なしの不正プレースホルダー {key} が残存しています。"
            )
        body = body.replace(quoted_placeholder, json.dumps(val, ensure_ascii=False))

    patch_version = replacements.get("__AGY_PATCH_VERSION__", PATCH_VERSION)
    return (
        f"\n;{start_marker}\n"
        f"// agy-settings-ja-patch-version: {patch_version}\n"
        f"{body}\n"
        f"{end_marker}\n"
    )


def _inspect_script_markers(
    source: str,
    start_marker: str,
    end_marker: str,
) -> tuple[bool, str | None, str | None]:
    start_count = source.count(start_marker)
    end_count = source.count(end_marker)
    if start_count == 0 and end_count == 0:
        return False, None, None
    if start_count != 1 or end_count != 1:
        return (
            False,
            None,
            f"マーカーの個数が不正です ({start_marker}: start={start_count}, end={end_count})",
        )

    start_idx = source.index(start_marker)
    end_idx = source.index(end_marker)
    if end_idx < start_idx + len(start_marker):
        return False, None, f"マーカーの順序が不正です ({start_marker})"

    block = source[start_idx:end_idx]
    match = _PATCH_VERSION_LINE_RE.search(block)
    version = match.group(1) if match is not None else None
    return True, version, None


def _read_app_version_from_archive(archive: AsarArchive) -> str:
    try:
        if not archive.has_file("package.json") or archive.is_unpacked("package.json"):
            return "unknown"
        payload: object = json.loads(archive.read_text("package.json"))
    except (AsarError, UnicodeDecodeError, json.JSONDecodeError):
        return "unknown"

    if not isinstance(payload, dict):
        return "unknown"
    version_val = payload.get("version")
    if isinstance(version_val, str) and version_val.strip():
        return version_val.strip()
    return "unknown"


def _resolve_status_dict(
    dict_path: Path | None,
    fallback_dict_path: Path,
    warnings: list[str],
) -> tuple[Path | None, str | None, bool, int, int, str | None]:
    if dict_path is not None:
        resolved: Path | None = Path(dict_path)
        source: str | None = "explicit"
    else:
        env_raw = os.environ.get(DICT_ENV_VAR, "").strip()
        default_dict = default_dict_path()
        resolved = None
        source = None
        if env_raw:
            env_path = Path(env_raw)
            if env_path.is_file():
                resolved = env_path
                source = "env"
            else:
                warnings.append(
                    f"環境変数 {DICT_ENV_VAR} で指定された辞書が見つかりません: {env_path}"
                )

        if resolved is None:
            if default_dict.is_file():
                resolved = default_dict
                source = "default"
            elif fallback_dict_path.is_file():
                resolved = fallback_dict_path
                source = "fallback"
            else:
                resolved = default_dict
                source = "default"

    assert resolved is not None
    try:
        exact_count, pattern_count = validate_dictionary_file(resolved)
        return resolved, source, True, exact_count, pattern_count, None
    except DictValidationError as exc:
        return resolved, source, False, 0, 0, str(exc)


def _validate_unpatched_backup_archive(backup_path: Path) -> tuple[AsarArchive, str]:
    try:
        bak_archive = AsarArchive.from_file(backup_path)
        bak_archive.verify_integrity()
    except (OSError, AsarError) as exc:
        raise PatchError(
            f"オリジナルバックアップの ASAR 構造または整合性が不正です: {backup_path} ({exc})"
        ) from exc

    for rel_path, start_marker, end_marker in (
        (_MAIN_TARGET_PATH, MAIN_MARKER_START, MAIN_MARKER_END),
        (_PRELOAD_TARGET_PATH, PRELOAD_MARKER_START, PRELOAD_MARKER_END),
    ):
        if bak_archive.has_file(rel_path) and not bak_archive.is_unpacked(rel_path):
            content = bak_archive.read_text(rel_path)
            if start_marker in content or end_marker in content:
                raise PatchError(
                    f"バックアップにパッチマーカーが混入しています: {backup_path} ({rel_path})"
                )
    return bak_archive, _sha256_file(backup_path)


def inspect_status(asar_path: Path, dict_path: Path | None = None) -> PatchStatus:
    """app.asar・バックアップ・メタデータ・辞書・稼働プロセスの状態を診断して返す。"""
    target_asar = Path(asar_path)
    archive = AsarArchive.from_file(target_asar)
    app_version = _read_app_version_from_archive(archive)
    asar_sha256 = _sha256_file(target_asar)
    warnings: list[str] = []

    main_patched = False
    main_patch_version: str | None = None
    if archive.has_file(_MAIN_TARGET_PATH) and not archive.is_unpacked(_MAIN_TARGET_PATH):
        main_src = archive.read_text(_MAIN_TARGET_PATH)
        main_patched, main_patch_version, main_warn = _inspect_script_markers(
            main_src, MAIN_MARKER_START, MAIN_MARKER_END
        )
        if main_warn is not None:
            warnings.append(f"{_MAIN_TARGET_PATH}: {main_warn}")
    else:
        warnings.append(f"ASAR 内に {_MAIN_TARGET_PATH} が見つかりません。")

    preload_patched = False
    preload_patch_version: str | None = None
    if archive.has_file(_PRELOAD_TARGET_PATH) and not archive.is_unpacked(_PRELOAD_TARGET_PATH):
        preload_src = archive.read_text(_PRELOAD_TARGET_PATH)
        preload_patched, preload_patch_version, preload_warn = _inspect_script_markers(
            preload_src, PRELOAD_MARKER_START, PRELOAD_MARKER_END
        )
        if preload_warn is not None:
            warnings.append(f"{_PRELOAD_TARGET_PATH}: {preload_warn}")
    else:
        warnings.append(f"ASAR 内に {_PRELOAD_TARGET_PATH} が見つかりません。")

    if main_patched != preload_patched:
        warnings.append(
            "dist/main.js と dist/preload.js の片側のみにパッチマーカーが存在します。"
        )

    is_patched = main_patched and preload_patched
    if (
        is_patched
        and main_patch_version is not None
        and preload_patch_version is not None
        and main_patch_version != preload_patch_version
    ):
        warnings.append(
            f"パッチバージョンが不整合です (main={main_patch_version}, "
            f"preload={preload_patch_version})。"
        )
    patch_version = main_patch_version or preload_patch_version

    backup_path = target_asar.with_name(target_asar.name + BACKUP_SUFFIX)
    backup_exists = backup_path.is_file()
    backup_valid = False
    backup_sha256: str | None = None
    if backup_exists:
        try:
            _, backup_sha256 = _validate_unpatched_backup_archive(backup_path)
            backup_valid = True
        except PatchError as exc:
            backup_sha256 = _sha256_file(backup_path)
            warnings.append(str(exc))

    meta_path = target_asar.with_name(target_asar.name + META_SUFFIX)
    meta_exists = meta_path.is_file()
    meta_data: dict[str, object] | None = None
    if meta_exists:
        try:
            raw_meta: object = json.loads(meta_path.read_text(encoding="utf-8"))
            if isinstance(raw_meta, dict):
                meta_data = {str(k): v for k, v in raw_meta.items()}
            else:
                warnings.append(f"メタデータが JSON オブジェクトではありません: {meta_path}")
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            warnings.append(f"メタデータの読み込みに失敗しました: {meta_path} ({exc})")

    fallback_dict_path = target_asar.parent / FALLBACK_DICT_RELPATH[0] / FALLBACK_DICT_RELPATH[1]
    fallback_dict_exists = fallback_dict_path.is_file()

    (
        resolved_dict_path,
        dict_source,
        dict_valid,
        dict_exact_count,
        dict_pattern_count,
        dict_error,
    ) = _resolve_status_dict(dict_path, fallback_dict_path, warnings)

    running_pids = (
        find_running_antigravity_pids() if has_sibling_antigravity_exe(target_asar) else []
    )

    return PatchStatus(
        asar_path=target_asar,
        app_version=app_version,
        asar_sha256=asar_sha256,
        main_patched=main_patched,
        preload_patched=preload_patched,
        is_patched=is_patched,
        main_patch_version=main_patch_version,
        preload_patch_version=preload_patch_version,
        patch_version=patch_version,
        backup_path=backup_path,
        backup_exists=backup_exists,
        backup_valid=backup_valid,
        backup_sha256=backup_sha256,
        meta_path=meta_path,
        meta_exists=meta_exists,
        meta=meta_data,
        fallback_dict_path=fallback_dict_path,
        fallback_dict_exists=fallback_dict_exists,
        resolved_dict_path=resolved_dict_path,
        dict_source=dict_source,
        dict_valid=dict_valid,
        dict_exact_count=dict_exact_count,
        dict_pattern_count=dict_pattern_count,
        dict_error=dict_error,
        running_pids=running_pids,
        warnings=warnings,
    )


def _read_optional_meta(meta_path: Path) -> dict[str, object] | None:
    if not meta_path.is_file():
        return None
    try:
        parsed: object = json.loads(meta_path.read_text(encoding="utf-8"))
        if isinstance(parsed, dict):
            return {str(k): v for k, v in parsed.items()}
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    return None


def _verify_built_asar(
    new_tmp: Path,
    expected_stats: dict[str, int],
) -> tuple[AsarArchive, str]:
    verified = AsarArchive.from_file(new_tmp)
    verified.verify_integrity()

    actual_stats = verified.stats()
    for stat_key in ("unpacked_files", "executable_files", "total_files"):
        if actual_stats[stat_key] != expected_stats[stat_key]:
            raise PatchError(
                f"ビルド後 ASAR の {stat_key} が元アーカイブと一致しません: "
                f"expected={expected_stats[stat_key]}, actual={actual_stats[stat_key]}"
            )

    verified_main = verified.read_text(_MAIN_TARGET_PATH)
    verified_preload = verified.read_text(_PRELOAD_TARGET_PATH)
    _, main_found = strip_injected_block(verified_main, MAIN_MARKER_START, MAIN_MARKER_END)
    _, preload_found = strip_injected_block(
        verified_preload, PRELOAD_MARKER_START, PRELOAD_MARKER_END
    )
    if not main_found or not preload_found:
        raise PatchError("生成された ASAR 内に必要なパッチマーカーが存在しません。")

    return verified, _sha256_file(new_tmp)


def apply_patch(
    asar_path: Path,
    dict_path: Path | None = None,
    *,
    check_process: bool = True,
    dry_run: bool = False,
) -> ApplyResult:
    """app.asar へ冪等に日本語化パッチを適用する（初回原本バックアップ保護・原子置換）。"""
    resolved_dict = (Path(dict_path) if dict_path is not None else default_dict_path()).resolve()
    exact_count, pattern_count = validate_dictionary_file(resolved_dict)

    runtime_dir = default_runtime_dir()
    main_hook_path = runtime_dir / "main_hook.js"
    preload_runtime_path = runtime_dir / "preload_runtime.js"
    for rt_path in (main_hook_path, preload_runtime_path):
        if not rt_path.is_file():
            raise PatchError(f"ランタイム JS ファイルが見つかりません: {rt_path}")

    main_hook_template = main_hook_path.read_text(encoding="utf-8")
    preload_template = preload_runtime_path.read_text(encoding="utf-8")

    target_asar = Path(asar_path)
    if check_process and has_sibling_antigravity_exe(target_asar):
        pids = find_running_antigravity_pids()
        if pids:
            raise ProcessRunningError(pids)

    if not target_asar.is_file():
        raise FileNotFoundError(f"app.asar が見つかりません: {target_asar}")

    current_archive = AsarArchive.from_file(target_asar)
    for required in (_MAIN_TARGET_PATH, _PRELOAD_TARGET_PATH):
        if not current_archive.has_file(required) or current_archive.is_unpacked(required):
            raise PatchError(f"ASAR 内にパッチ対象ファイルが見つかりません: {required}")

    current_main_src = current_archive.read_text(_MAIN_TARGET_PATH)
    current_preload_src = current_archive.read_text(_PRELOAD_TARGET_PATH)
    current_main_stripped, main_had_markers = strip_injected_block(
        current_main_src, MAIN_MARKER_START, MAIN_MARKER_END
    )
    current_preload_stripped, preload_had_markers = strip_injected_block(
        current_preload_src, PRELOAD_MARKER_START, PRELOAD_MARKER_END
    )
    any_patched = main_had_markers or preload_had_markers

    backup_path = target_asar.with_name(target_asar.name + BACKUP_SUFFIX)
    meta_path = target_asar.with_name(target_asar.name + META_SUFFIX)
    fallback_dict_path = target_asar.parent / FALLBACK_DICT_RELPATH[0] / FALLBACK_DICT_RELPATH[1]
    current_sha256 = _sha256_file(target_asar)

    warnings: list[str] = []
    backup_created = False
    backup_updated = False
    previous_orig_sha256: str | None = None
    previous_app_version: str | None = None

    if not any_patched:
        base_archive = current_archive
        orig_sha256 = current_sha256
        if not backup_path.is_file():
            backup_created = True
        else:
            existing_bak_sha256 = _sha256_file(backup_path)
            if existing_bak_sha256 != current_sha256:
                previous_orig_sha256 = existing_bak_sha256
                previous_app_version = read_app_version(backup_path)
                new_app_version = _read_app_version_from_archive(current_archive)
                warnings.append(
                    "Antigravity の公式アップデートを検知したためオリジナルバックアップを"
                    f"更新しました ({previous_app_version} -> {new_app_version})。"
                )
                backup_updated = True
    else:
        if main_had_markers != preload_had_markers:
            warnings.append(
                "既存の app.asar に片側のみパッチマーカーが検出されました。"
            )
        base_from_backup: AsarArchive | None = None
        if backup_path.is_file():
            try:
                base_from_backup, orig_sha256 = _validate_unpatched_backup_archive(backup_path)
            except PatchError as exc:
                warnings.append(
                    f"既存のオリジナルバックアップが破損しているため使用できません: {exc}"
                )
        if base_from_backup is not None:
            base_archive = base_from_backup
        else:
            if not backup_path.is_file():
                warnings.append(
                    "オリジナルバックアップ (.orig.bak) が不在のため、現在の app.asar から"
                    "既存パッチを除去した状態をベースに再注入します。"
                )
            base_archive = current_archive
            base_archive.set_text(_MAIN_TARGET_PATH, current_main_stripped)
            base_archive.set_text(_PRELOAD_TARGET_PATH, current_preload_stripped)
            existing_meta = _read_optional_meta(meta_path)
            meta_orig = existing_meta.get("orig_sha256") if existing_meta else None
            orig_sha256 = meta_orig if isinstance(meta_orig, str) else ""

    base_main_src = base_archive.read_text(_MAIN_TARGET_PATH)
    base_preload_src = base_archive.read_text(_PRELOAD_TARGET_PATH)
    _, base_main_marked = strip_injected_block(base_main_src, MAIN_MARKER_START, MAIN_MARKER_END)
    _, base_preload_marked = strip_injected_block(
        base_preload_src, PRELOAD_MARKER_START, PRELOAD_MARKER_END
    )
    if base_main_marked or base_preload_marked:
        raise PatchError("ベースアーカイブ内に未除去のパッチマーカーが残存しています。")

    main_block = build_injected_script(
        main_hook_template,
        MAIN_MARKER_START,
        MAIN_MARKER_END,
        {
            "__AGY_PATCH_VERSION__": PATCH_VERSION,
            "__AGY_PRIMARY_DICT_PATH__": str(resolved_dict),
        },
    )
    preload_block = build_injected_script(
        preload_template,
        PRELOAD_MARKER_START,
        PRELOAD_MARKER_END,
        {},
    )

    expected_stats = base_archive.stats()
    base_archive.set_text(_MAIN_TARGET_PATH, base_main_src + main_block)
    base_archive.set_text(_PRELOAD_TARGET_PATH, base_preload_src + preload_block)

    new_tmp = _make_temp_path(target_asar, ".agy-ja.new.tmp")
    try:
        try:
            base_archive.write_to(new_tmp)
        except PermissionError as exc:
            raise FileLockedError(
                f"一時 ASAR ファイルへ書き込めません: {new_tmp} ({exc})"
            ) from exc

        verified_archive, patched_sha256 = _verify_built_asar(new_tmp, expected_stats)
        app_version = _read_app_version_from_archive(verified_archive)

        if dry_run:
            return ApplyResult(
                asar_path=target_asar,
                backup_path=backup_path,
                meta_path=meta_path,
                dict_path=resolved_dict,
                fallback_dict_path=fallback_dict_path,
                app_version=app_version,
                patch_version=PATCH_VERSION,
                orig_sha256=orig_sha256,
                patched_sha256=patched_sha256,
                already_patched=any_patched,
                backup_created=backup_created,
                backup_updated=backup_updated,
                previous_orig_sha256=previous_orig_sha256,
                previous_app_version=previous_app_version,
                dict_exact_count=exact_count,
                dict_pattern_count=pattern_count,
                dry_run=True,
                warnings=warnings,
            )

        if not any_patched and (backup_created or backup_updated):
            _atomic_copy(target_asar, backup_path)
            orig_sha256 = _sha256_file(backup_path)

        _atomic_copy(resolved_dict, fallback_dict_path)
        _atomic_replace(new_tmp, target_asar)
    finally:
        new_tmp.unlink(missing_ok=True)

    meta_payload: dict[str, object] = {
        "orig_sha256": orig_sha256,
        "patched_sha256": patched_sha256,
        "app_version": app_version,
        "patch_version": PATCH_VERSION,
        "primary_dict_path": str(resolved_dict),
        "fallback_dict_path": str(fallback_dict_path),
        "applied": True,
        "updated_at": datetime.now(UTC).isoformat(),
    }
    _atomic_write_bytes(
        meta_path,
        (json.dumps(meta_payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8"),
    )

    return ApplyResult(
        asar_path=target_asar,
        backup_path=backup_path,
        meta_path=meta_path,
        dict_path=resolved_dict,
        fallback_dict_path=fallback_dict_path,
        app_version=app_version,
        patch_version=PATCH_VERSION,
        orig_sha256=orig_sha256,
        patched_sha256=patched_sha256,
        already_patched=any_patched,
        backup_created=backup_created,
        backup_updated=backup_updated,
        previous_orig_sha256=previous_orig_sha256,
        previous_app_version=previous_app_version,
        dict_exact_count=exact_count,
        dict_pattern_count=pattern_count,
        dry_run=False,
        warnings=warnings,
    )


def restore_backup(asar_path: Path, *, check_process: bool = True) -> RestoreResult:
    """オリジナルバックアップ (.orig.bak) から app.asar をバイト完全一致で原子復元する。"""
    target_asar = Path(asar_path)
    backup_path = target_asar.with_name(target_asar.name + BACKUP_SUFFIX)
    meta_path = target_asar.with_name(target_asar.name + META_SUFFIX)

    if not backup_path.is_file():
        raise PatchError(f"オリジナルバックアップが見つかりません: {backup_path}")

    bak_archive, orig_sha256 = _validate_unpatched_backup_archive(backup_path)
    app_version = _read_app_version_from_archive(bak_archive)

    warnings: list[str] = []
    meta_data: dict[str, object] | None = None
    if meta_path.is_file():
        try:
            raw_meta: object = json.loads(meta_path.read_text(encoding="utf-8"))
            if isinstance(raw_meta, dict):
                meta_data = {str(k): v for k, v in raw_meta.items()}
            else:
                warnings.append(f"メタデータが JSON オブジェクトではありません: {meta_path}")
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            warnings.append(f"メタデータの読み込みに失敗しました: {meta_path} ({exc})")

    if meta_data is not None:
        expected_orig_sha = meta_data.get("orig_sha256")
        if (
            isinstance(expected_orig_sha, str)
            and expected_orig_sha
            and expected_orig_sha != orig_sha256
        ):
            raise PatchError(
                "オリジナルバックアップの SHA-256 がメタデータと一致しません: "
                f"backup={orig_sha256}, meta={expected_orig_sha}"
            )

    if check_process and has_sibling_antigravity_exe(target_asar):
        pids = find_running_antigravity_pids()
        if pids:
            raise ProcessRunningError(pids)

    restore_tmp = _make_temp_path(target_asar, ".agy-ja.restore.tmp")
    try:
        _write_copy_to_temp(backup_path, restore_tmp)
        temp_sha256 = _sha256_file(restore_tmp)
        if temp_sha256 != orig_sha256:
            raise PatchError(
                f"復元用一時ファイルの SHA-256 が一致しません: {temp_sha256} != {orig_sha256}"
            )
        try:
            AsarArchive.from_file(restore_tmp).verify_integrity()
        except AsarError as exc:
            raise PatchError(f"復元用一時ファイルの ASAR 検証に失敗しました: {exc}") from exc

        _atomic_replace(restore_tmp, target_asar)
    finally:
        restore_tmp.unlink(missing_ok=True)

    restored_sha256 = _sha256_file(target_asar)
    if restored_sha256 != orig_sha256:
        raise PatchError(
            "復元後の app.asar の SHA-256 がバックアップと一致しません: "
            f"restored={restored_sha256}, orig={orig_sha256}"
        )

    new_meta: dict[str, object] = dict(meta_data) if meta_data is not None else {}
    new_meta.setdefault("orig_sha256", orig_sha256)
    new_meta.setdefault("app_version", app_version)
    new_meta["applied"] = False
    new_meta["updated_at"] = datetime.now(UTC).isoformat()

    _atomic_write_bytes(
        meta_path,
        (json.dumps(new_meta, ensure_ascii=False, indent=2) + "\n").encode("utf-8"),
    )

    return RestoreResult(
        asar_path=target_asar,
        backup_path=backup_path,
        meta_path=meta_path,
        app_version=app_version,
        orig_sha256=orig_sha256,
        restored_sha256=restored_sha256,
        backup_retained=True,
        warnings=warnings,
    )
