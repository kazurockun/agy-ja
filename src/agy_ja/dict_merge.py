"""Safe additive merge of translated template JSON into settings-ja.json."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Final

from agy_ja.patcher import (
    DictValidationError,
    _atomic_write_bytes,
    _reject_duplicate_keys,
    load_and_validate_dictionary,
    load_dictionary_bytes,
)

__all__: Final[tuple[str, ...]] = (
    "MergeResult",
    "merge_dictionary_file",
)


@dataclass(frozen=True, slots=True)
class MergeResult:
    """merge_dictionary_file の実行結果。"""

    dict_path: Path
    template_path: Path
    applied: bool
    added_count: int
    unchanged_count: int
    skipped_empty_count: int
    added_keys: list[str]
    unchanged_keys: list[str]
    skipped_empty_keys: list[str]
    meta_updated: bool

    def to_dict(self) -> dict[str, object]:
        """JSON シリアライズ可能な辞書形式へ変換する。"""
        raw = asdict(self)
        for key in ("dict_path", "template_path"):
            val = raw.get(key)
            if isinstance(val, Path):
                raw[key] = str(val)
        return raw


def _validate_optional_version(value: str | None, field_name: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field_name} に空文字列は指定できません。")
    return value


def _load_template_exact(template_path: Path) -> dict[str, str]:
    """翻訳済みテンプレート JSON を厳密検証し、{原文: 訳文} マッピングを返す。"""
    try:
        raw_bytes = template_path.read_bytes()
    except OSError as exc:
        raise DictValidationError(
            f"翻訳テンプレートファイルを読み込めません: {template_path} ({exc})"
        ) from exc

    if raw_bytes.startswith(b"\xef\xbb\xbf"):
        raise DictValidationError(
            f"UTF-8 BOM 付き JSON はサポートされていません: {template_path}"
        )

    try:
        text = raw_bytes.decode("utf-8")
        parsed: object = json.loads(text, object_pairs_hook=_reject_duplicate_keys)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise DictValidationError(
            f"翻訳テンプレート JSON の構文が不正です: {template_path} ({exc})"
        ) from exc

    if not isinstance(parsed, dict):
        raise DictValidationError(
            f"翻訳テンプレートのルート要素は JSON オブジェクトである必要があります: {template_path}"
        )

    if "exact" in parsed:
        raw_mapping = parsed["exact"]
        if not isinstance(raw_mapping, dict):
            raise DictValidationError(
                "翻訳テンプレートの 'exact' は JSON オブジェクトである必要があります: "
                f"{template_path}"
            )
    else:
        raw_mapping = parsed

    entries: dict[str, str] = {}
    for key, value in raw_mapping.items():
        if not isinstance(key, str) or not isinstance(value, str):
            raise DictValidationError(
                f"翻訳テンプレートのエントリは文字列ペアである必要があります: {key!r}"
            )
        if not key.strip():
            raise DictValidationError(
                f"翻訳テンプレートに空のキーは許可されません: {key!r}"
            )
        entries[key] = value

    return entries


def merge_dictionary_file(
    template_path: Path,
    dict_path: Path,
    *,
    apply: bool = False,
    target_app_version: str | None = None,
    dict_version: str | None = None,
) -> MergeResult:
    """翻訳済みテンプレート JSON を対象辞書の exact へ安全に追加マージする。"""
    template_file = Path(template_path)
    dict_file = Path(dict_path)

    validated_app_version = _validate_optional_version(
        target_app_version, "target_app_version"
    )
    validated_dict_version = _validate_optional_version(dict_version, "dict_version")

    if template_file.resolve() == dict_file.resolve():
        raise DictValidationError(
            f"テンプレートと対象辞書に同一ファイルは指定できません: {dict_file}"
        )

    target_dict = load_and_validate_dictionary(dict_file)
    template_entries = _load_template_exact(template_file)

    existing_exact_obj = target_dict["exact"]
    assert isinstance(existing_exact_obj, dict)
    existing_exact: dict[str, str] = {
        str(k): str(v) for k, v in existing_exact_obj.items()
    }
    merged_exact: dict[str, str] = dict(existing_exact)

    added_keys: list[str] = []
    unchanged_keys: list[str] = []
    skipped_empty_keys: list[str] = []
    conflicts: list[tuple[str, str, str]] = []

    for key, new_val in template_entries.items():
        if new_val.strip() == "":
            skipped_empty_keys.append(key)
            continue

        if key in existing_exact:
            existing_val = existing_exact[key]
            if existing_val == new_val:
                unchanged_keys.append(key)
            else:
                conflicts.append((key, existing_val, new_val))
        else:
            merged_exact[key] = new_val
            added_keys.append(key)

    if conflicts:
        conflict_lines = "\n".join(
            f"- {key!r}: 既存={existing_val!r}, テンプレート={new_val!r}"
            for key, existing_val, new_val in conflicts
        )
        raise DictValidationError(
            f"既存辞書の訳語と競合するエントリが {len(conflicts)} 件見つかりました:\n"
            f"{conflict_lines}"
        )

    updated_dict: dict[str, object] = dict(target_dict)
    updated_dict["exact"] = merged_exact

    meta_updated = False
    if validated_app_version is not None or validated_dict_version is not None:
        raw_meta = target_dict.get("meta")
        if raw_meta is None:
            meta_copy: dict[str, object] = {}
        elif isinstance(raw_meta, dict):
            meta_copy = dict(raw_meta)
        else:
            raise DictValidationError(
                f"対象辞書の 'meta' は JSON オブジェクトである必要があります: {dict_file}"
            )

        if validated_app_version is not None:
            if meta_copy.get("targetAppVersion") != validated_app_version:
                meta_updated = True
            meta_copy["targetAppVersion"] = validated_app_version

        if validated_dict_version is not None:
            if meta_copy.get("version") != validated_dict_version:
                meta_updated = True
            meta_copy["version"] = validated_dict_version

        updated_dict["meta"] = meta_copy

    serialized = json.dumps(updated_dict, ensure_ascii=False, indent=2) + "\n"
    encoded = serialized.encode("utf-8")
    load_dictionary_bytes(encoded, source_label=str(dict_file))

    if apply:
        _atomic_write_bytes(dict_file, encoded)

    return MergeResult(
        dict_path=dict_file,
        template_path=template_file,
        applied=apply,
        added_count=len(added_keys),
        unchanged_count=len(unchanged_keys),
        skipped_empty_count=len(skipped_empty_keys),
        added_keys=added_keys,
        unchanged_keys=unchanged_keys,
        skipped_empty_keys=skipped_empty_keys,
        meta_updated=meta_updated,
    )
