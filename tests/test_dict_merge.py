from __future__ import annotations

import json
from pathlib import Path

import pytest

from agy_ja.dict_merge import MergeResult, merge_dictionary_file
from agy_ja.patcher import DictValidationError, load_and_validate_dictionary


def _write_json(path: Path, data: object) -> Path:
    path.write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return path


def _sample_dictionary() -> dict[str, object]:
    return {
        "meta": {
            "version": "1.0.0",
            "targetAppVersion": "1.100.0",
        },
        "exact": {
            "Second Key": "2番目",
            "First Key": "1番目",
        },
        "patterns": [
            {
                "id": "pat-b",
                "regex": r"^Open (.+)$",
                "replace": "$1 を開く",
                "translateGroups": [1],
            },
            {
                "id": "pat-a",
                "regex": r"^Close (.+)$",
                "replace": "$1 を閉じる",
            },
        ],
    }


def test_dry_run_does_not_modify_target_file(tmp_path: Path) -> None:
    dict_path = _write_json(tmp_path / "settings-ja.json", _sample_dictionary())
    template_path = _write_json(
        tmp_path / "template.json",
        {
            "exact": {
                "First Key": "1番目",
                "New Key": "新しいキー",
                "Blank Key": "   ",
            }
        },
    )
    before_bytes = dict_path.read_bytes()

    result = merge_dictionary_file(template_path, dict_path)

    assert isinstance(result, MergeResult)
    assert result.applied is False
    assert result.added_count == 1
    assert result.unchanged_count == 1
    assert result.skipped_empty_count == 1
    assert result.added_keys == ["New Key"]
    assert result.unchanged_keys == ["First Key"]
    assert result.skipped_empty_keys == ["Blank Key"]
    assert result.meta_updated is False
    assert dict_path.read_bytes() == before_bytes
    assert result.to_dict()["dict_path"] == str(dict_path)
    assert result.to_dict()["template_path"] == str(template_path)


def test_apply_merges_and_preserves_exact_and_patterns_order(tmp_path: Path) -> None:
    dict_path = _write_json(tmp_path / "settings-ja.json", _sample_dictionary())
    template_path = _write_json(
        tmp_path / "template.json",
        {
            "exact": {
                "Second Key": "2番目",
                "Alpha": "アルファ",
                "Empty": "",
                "Beta": "ベータ",
            }
        },
    )

    result = merge_dictionary_file(template_path, dict_path, apply=True)

    assert result.applied is True
    assert result.added_keys == ["Alpha", "Beta"]
    assert result.unchanged_keys == ["Second Key"]
    assert result.skipped_empty_keys == ["Empty"]
    assert result.meta_updated is False

    raw_bytes = dict_path.read_bytes()
    assert not raw_bytes.startswith(b"\xef\xbb\xbf")
    assert raw_bytes.endswith(b"\n")

    reloaded = load_and_validate_dictionary(dict_path)
    assert list(reloaded["exact"].items()) == [  # type: ignore[union-attr]
        ("Second Key", "2番目"),
        ("First Key", "1番目"),
        ("Alpha", "アルファ"),
        ("Beta", "ベータ"),
    ]
    assert reloaded["patterns"] == _sample_dictionary()["patterns"]


def test_flat_object_template_is_supported(tmp_path: Path) -> None:
    dict_path = _write_json(tmp_path / "settings-ja.json", _sample_dictionary())
    template_path = _write_json(
        tmp_path / "flat.json",
        {
            "First Key": "1番目",
            "Flat Key": "フラット",
            "Whitespace": "\t ",
        },
    )

    result = merge_dictionary_file(template_path, dict_path, apply=True)

    assert result.added_count == 1
    assert result.unchanged_count == 1
    assert result.skipped_empty_count == 1
    reloaded = load_and_validate_dictionary(dict_path)
    assert reloaded["exact"]["Flat Key"] == "フラット"  # type: ignore[index]


def test_conflict_raises_with_all_conflicts_and_does_not_write(tmp_path: Path) -> None:
    dict_path = _write_json(tmp_path / "settings-ja.json", _sample_dictionary())
    template_path = _write_json(
        tmp_path / "template.json",
        {
            "exact": {
                "First Key": "別の訳1",
                "Second Key": "別の訳2",
                "New Key": "新規",
            }
        },
    )
    before_bytes = dict_path.read_bytes()

    with pytest.raises(DictValidationError) as exc_info:
        merge_dictionary_file(template_path, dict_path, apply=True)

    msg = str(exc_info.value)
    assert "2 件" in msg
    assert "First Key" in msg
    assert "Second Key" in msg
    assert dict_path.read_bytes() == before_bytes


def test_meta_update_only_when_specified(tmp_path: Path) -> None:
    dict_path = _write_json(tmp_path / "settings-ja.json", _sample_dictionary())
    template_path = _write_json(tmp_path / "template.json", {"exact": {}})

    # 指定なしは更新しない
    res_no_meta = merge_dictionary_file(template_path, dict_path, apply=True)
    assert res_no_meta.meta_updated is False
    assert load_and_validate_dictionary(dict_path)["meta"] == {
        "version": "1.0.0",
        "targetAppVersion": "1.100.0",
    }

    # 同値指定は meta_updated=False
    res_same = merge_dictionary_file(
        template_path,
        dict_path,
        apply=True,
        target_app_version="1.100.0",
        dict_version="1.0.0",
    )
    assert res_same.meta_updated is False

    # 異なる値で更新
    res_updated = merge_dictionary_file(
        template_path,
        dict_path,
        apply=True,
        target_app_version="1.101.0",
        dict_version="1.1.0",
    )
    assert res_updated.meta_updated is True
    assert load_and_validate_dictionary(dict_path)["meta"] == {
        "version": "1.1.0",
        "targetAppVersion": "1.101.0",
    }

    # meta が存在しない辞書でも新規作成される
    no_meta_dict = _write_json(
        tmp_path / "no-meta.json",
        {"exact": {"Hello": "こんにちは"}},
    )
    res_created = merge_dictionary_file(
        template_path,
        no_meta_dict,
        apply=True,
        dict_version="0.1.0",
    )
    assert res_created.meta_updated is True
    assert load_and_validate_dictionary(no_meta_dict)["meta"] == {"version": "0.1.0"}


def test_empty_version_strings_raise_value_error(tmp_path: Path) -> None:
    dict_path = _write_json(tmp_path / "settings-ja.json", _sample_dictionary())
    template_path = _write_json(tmp_path / "template.json", {"exact": {}})

    with pytest.raises(ValueError):
        merge_dictionary_file(template_path, dict_path, target_app_version="")

    with pytest.raises(ValueError):
        merge_dictionary_file(template_path, dict_path, dict_version="   ")


def test_same_path_is_rejected(tmp_path: Path) -> None:
    dict_path = _write_json(tmp_path / "settings-ja.json", _sample_dictionary())
    alias_path = tmp_path / "sub" / ".." / "settings-ja.json"
    (tmp_path / "sub").mkdir()

    with pytest.raises(DictValidationError, match="同一ファイル"):
        merge_dictionary_file(alias_path, dict_path)


def test_bom_and_duplicate_keys_are_rejected(tmp_path: Path) -> None:
    dict_path = _write_json(tmp_path / "settings-ja.json", _sample_dictionary())

    bom_template = tmp_path / "bom.json"
    bom_template.write_bytes(b"\xef\xbb\xbf" + b'{"exact": {"A": "a"}}')
    with pytest.raises(DictValidationError, match="BOM"):
        merge_dictionary_file(bom_template, dict_path)

    dup_template = tmp_path / "dup.json"
    dup_template.write_text('{"exact": {"A": "a", "A": "b"}}', encoding="utf-8")
    with pytest.raises(DictValidationError, match="重複キー"):
        merge_dictionary_file(dup_template, dict_path)

    bom_dict = tmp_path / "bom-dict.json"
    bom_dict.write_bytes(b"\xef\xbb\xbf" + b'{"exact": {"A": "a"}}')
    ok_template = _write_json(tmp_path / "ok.json", {"exact": {"B": "b"}})
    with pytest.raises(DictValidationError, match="BOM"):
        merge_dictionary_file(ok_template, bom_dict)


def test_invalid_template_inputs_are_rejected(tmp_path: Path) -> None:
    dict_path = _write_json(tmp_path / "settings-ja.json", _sample_dictionary())

    # 存在しないファイル
    with pytest.raises(DictValidationError):
        merge_dictionary_file(tmp_path / "missing.json", dict_path)

    # JSON 構文エラー
    bad_json = tmp_path / "bad.json"
    bad_json.write_text("{invalid", encoding="utf-8")
    with pytest.raises(DictValidationError):
        merge_dictionary_file(bad_json, dict_path)

    # ルートが配列
    arr_json = _write_json(tmp_path / "arr.json", ["a"])
    with pytest.raises(DictValidationError):
        merge_dictionary_file(arr_json, dict_path)

    # exact がオブジェクトでない
    bad_exact = _write_json(tmp_path / "bad_exact.json", {"exact": []})
    with pytest.raises(DictValidationError):
        merge_dictionary_file(bad_exact, dict_path)

    # 値が文字列でない
    non_str_val = _write_json(tmp_path / "non_str.json", {"exact": {"Key": 123}})
    with pytest.raises(DictValidationError):
        merge_dictionary_file(non_str_val, dict_path)

    # 空キー
    empty_key = _write_json(tmp_path / "empty_key.json", {"exact": {"  ": "値"}})
    with pytest.raises(DictValidationError):
        merge_dictionary_file(empty_key, dict_path)

    # 対象辞書の meta が不正型
    bad_meta_dict = _write_json(
        tmp_path / "bad_meta.json",
        {"meta": "invalid", "exact": {"A": "a"}},
    )
    ok_template = _write_json(tmp_path / "ok.json", {"exact": {}})
    with pytest.raises(DictValidationError):
        merge_dictionary_file(ok_template, bad_meta_dict, dict_version="1.0.0")
