"""extractor.py の単体テストおよび実機 language_server.exe 読み取り専用スモークテスト."""

import hashlib
import io
import json
import struct
import zipfile
from pathlib import Path

import pytest

from agy_ja.extractor import (
    EXTRACTOR_VERSION,
    ExtractionError,
    ExtractionReport,
    _normalize_variant_key,
    analyze_dictionary_coverage,
    build_translation_template,
    extract_frontend_main_js,
    extract_setting_definitions,
    extract_structured_candidates,
    extract_ui_string_candidates,
)
from agy_ja.locator import resolve_language_server_path

REAL_DICT_PATH = Path(__file__).resolve().parents[1] / "dict" / "settings-ja.json"


def _find_real_language_server_path() -> Path | None:
    try:
        return resolve_language_server_path()
    except FileNotFoundError:
        return None


def _build_zip_bytes(entries: dict[str, bytes | str]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, content in entries.items():
            raw = content.encode("utf-8") if isinstance(content, str) else content
            zf.writestr(name, raw)
    return buf.getvalue()


def _build_fake_eocd(cd_size: int, cd_off: int, comment_len: int = 0) -> bytes:
    return struct.pack("<4sHHHHIIH", b"PK\x05\x06", 0, 0, 1, 1, cd_size, cd_off, comment_len)


def test_extract_frontend_main_js_from_embedded_binary_with_noise(tmp_path: Path) -> None:
    tz_zip = _build_zip_bytes(
        {
            "tzdata/UTC": b"UTC0",
            "tzdata/Asia/Tokyo": b"JST-9",
        }
    )
    expected_main_js = (
        'const banner = "Antigravity Settings";\n'
        'export const ui = { title: "General", label: "日本語コメント確認" };\n'
    )
    frontend_zip = _build_zip_bytes(
        {
            "index.html": "<!doctype html><html><body><div id='root'></div></body></html>",
            "assets/style.css": "body { margin: 0; }",
            "main.js": expected_main_js,
        }
    )

    # 偽の EOCD 候補群（範囲外 / LFH 不一致 / 破損 ZIP）を混ぜて次候補継続を検証する
    noise_prefix = (
        b"PRE_ELF_OR_PE_HEADER" * 10
        + _build_fake_eocd(cd_size=999999, cd_off=999999)
        + b"PADDING_BETWEEN_NOISE"
        + b"PK\x03\x04NOT_A_VALID_ZIP_BODY"
        + _build_fake_eocd(cd_size=10, cd_off=14)
        + b"MID_PADDING"
    )
    combined = (
        noise_prefix
        + tz_zip
        + b"SEPARATOR_BYTES" * 8
        + frontend_zip
        + b"TRAILING_BINARY_DATA\x00\xff"
        + b"PK\x05\x06TRUNCATED"
    )

    exe_path = tmp_path / "dummy_language_server.exe"
    exe_path.write_bytes(combined)

    extracted = extract_frontend_main_js(exe_path)
    assert extracted == expected_main_js


def test_extract_frontend_main_js_error_cases(tmp_path: Path) -> None:
    missing_path = tmp_path / "missing.exe"
    with pytest.raises(ExtractionError):
        extract_frontend_main_js(missing_path)

    with pytest.raises(ExtractionError):
        extract_frontend_main_js(tmp_path)

    no_zip_path = tmp_path / "no_zip.bin"
    no_zip_path.write_bytes(b"plain binary without zip signatures" * 20)
    with pytest.raises(ExtractionError):
        extract_frontend_main_js(no_zip_path)

    fake_only_path = tmp_path / "fake_eocd_only.bin"
    fake_only_path.write_bytes(
        b"PK\x03\x04" + b"\x00" * 30 + _build_fake_eocd(cd_size=10, cd_off=24) + b"PK\x05\x06"
    )
    with pytest.raises(ExtractionError):
        extract_frontend_main_js(fake_only_path)

    only_index = tmp_path / "only_index.bin"
    only_index.write_bytes(_build_zip_bytes({"index.html": "<html></html>"}))
    with pytest.raises(ExtractionError):
        extract_frontend_main_js(only_index)

    only_main = tmp_path / "only_main.bin"
    only_main.write_bytes(_build_zip_bytes({"main.js": "console.log(1);"}))
    with pytest.raises(ExtractionError):
        extract_frontend_main_js(only_main)

    bad_utf8 = tmp_path / "bad_utf8.bin"
    bad_utf8.write_bytes(
        _build_zip_bytes({"index.html": "<html></html>", "main.js": b"\xff\xfe\xfd\x80"})
    )
    with pytest.raises(ExtractionError, match="UTF-8"):
        extract_frontend_main_js(bad_utf8)


def test_extract_ui_string_candidates_filters_and_properties() -> None:
    sample_js = r"""
    const screens = [
      {
        title: "Settings",
        label: "General",
        description: "Configure your workspace.",
        subtitle: "Execution & Permissions",
        placeholder: "Enter device name...",
        "aria-label": "Close settings dialog",
      },
      {
        label: "GitHub",
        title: "MCP",
        myLabel: "Ignored Prefix Property",
        description: "A",
        subtitle: "12345",
        placeholder: "---",
      },
      {
        title: "https://example.com/docs",
        label: "http://127.0.0.1:8080/api",
        description: "/path/to/file",
        subtitle: "./script.sh",
        placeholder: "../relative/path",
        "aria-label": "src/main.ts",
      },
      {
        title: "C:\\Users\\demo\\file.txt",
        label: "screenshot.png",
        description: "flex items-center gap-2",
        subtitle: "text-sm text-muted-foreground",
        placeholder: "hover:bg-primary",
        "aria-label": "run_command",
      },
      {
        title: "MAX_RETRY",
        label: "my-gcp-project",
        description: "camelCaseIdent",
        subtitle: "identifier",
        placeholder: "  Enable Terminal Sandbox  ",
      },
    ];
    """
    candidates = extract_ui_string_candidates(sample_js)
    assert candidates == {
        "Settings",
        "General",
        "Configure your workspace.",
        "Execution & Permissions",
        "Enter device name...",
        "Close settings dialog",
        "GitHub",
        "MCP",
        "Enable Terminal Sandbox",
    }


def test_analyze_dictionary_coverage_classification_and_report(tmp_path: Path) -> None:
    tz_zip = _build_zip_bytes({"tzdata/UTC": b"UTC"})
    main_js = (
        "// Deprecated should not match as a bare comment\n"
        'const app = {\n'
        '  title: "Settings",\n'
        "  screen: 'General',\n"
        '  example: "example:\\nsource ~/.jetski_shell_setup",\n'
        '  btn: "Change\\u2026",\n'
        "  whatsNew: 'What\\'s new',\n"
        '  partial: "Deprecated Option Wrapper",\n'
        '  extra1: { label: "Zebra Option", description: "Alpha Setting" },\n'
        '  ignored: { label: "flex items-center", placeholder: "my_internal_key" },\n'
        "};\n"
    )
    frontend_zip = _build_zip_bytes(
        {
            "index.html": "<!doctype html><html></html>",
            "main.js": main_js,
        }
    )

    exe_path = tmp_path / "language_server.exe"
    exe_path.write_bytes(b"HEADER" * 16 + tz_zip + b"MID" * 8 + frontend_zip + b"TAIL" * 8)

    dict_payload = {
        "meta": {"version": "1.0.0"},
        "exact": {
            "Settings": "設定",
            "General": "一般",
            "example:\nsource ~/.jetski_shell_setup": "例:\nsource ~/.jetski_shell_setup",
            "Change…": "変更…",
            "What's new": "新機能",
            "Deprecated": "非推奨",
            "Removed Feature": "削除済み機能",
        },
        "patterns": [],
    }
    dict_path = tmp_path / "settings-ja.json"
    dict_path.write_text(json.dumps(dict_payload, ensure_ascii=False), encoding="utf-8")

    report = analyze_dictionary_coverage(exe_path, dict_path)
    assert isinstance(report, ExtractionReport)
    assert report.ls_exe_path == str(exe_path)
    assert report.dict_path == str(dict_path)
    assert report.total_exact_keys == 7
    assert report.matched_keys == [
        "Settings",
        "General",
        "example:\nsource ~/.jetski_shell_setup",
        "Change…",
        "What's new",
    ]
    assert report.missing_in_bundle_keys == ["Deprecated", "Removed Feature"]
    assert report.untranslated_candidates == ["Alpha Setting", "Zebra Option"]
    assert report.candidate_count == 3  # Settings, Alpha Setting, Zebra Option
    assert report.matched_count == 5
    assert report.missing_in_bundle_count == 2
    assert report.untranslated_count == 2
    assert report.main_js_chars == len(main_js)

    as_dict = report.to_dict()
    serialized = json.dumps(as_dict, ensure_ascii=False)
    reloaded = json.loads(serialized)
    assert reloaded["total_exact_keys"] == 7
    assert reloaded["matched_count"] == 5
    assert reloaded["missing_in_bundle_count"] == 2
    assert reloaded["untranslated_count"] == 2
    assert reloaded["untranslated_candidates"] == ["Alpha Setting", "Zebra Option"]


def test_analyze_dictionary_coverage_dict_errors(tmp_path: Path) -> None:
    exe_path = tmp_path / "language_server.exe"
    exe_path.write_bytes(
        _build_zip_bytes({"index.html": "<html></html>", "main.js": 'const x = "Settings";'})
    )

    with pytest.raises(ExtractionError):
        analyze_dictionary_coverage(exe_path, tmp_path / "missing.json")

    bad_json = tmp_path / "bad.json"
    bad_json.write_text("{broken", encoding="utf-8")
    with pytest.raises(ExtractionError):
        analyze_dictionary_coverage(exe_path, bad_json)

    list_root = tmp_path / "list.json"
    list_root.write_text("[]", encoding="utf-8")
    with pytest.raises(ExtractionError):
        analyze_dictionary_coverage(exe_path, list_root)

    missing_exact = tmp_path / "no_exact.json"
    missing_exact.write_text('{"meta": {}}', encoding="utf-8")
    with pytest.raises(ExtractionError):
        analyze_dictionary_coverage(exe_path, missing_exact)

    bad_exact_val = tmp_path / "bad_val.json"
    bad_exact_val.write_text('{"exact": {"Settings": 123}}', encoding="utf-8")
    with pytest.raises(ExtractionError):
        analyze_dictionary_coverage(exe_path, bad_exact_val)


def test_real_language_server_exe_readonly_smoke() -> None:
    real_ls_exe = _find_real_language_server_path()
    if real_ls_exe is None:
        pytest.skip("Real language_server.exe not present")

    before_stat = real_ls_exe.stat()
    before_dict_bytes = REAL_DICT_PATH.read_bytes()

    main_js = extract_frontend_main_js(real_ls_exe)
    assert len(main_js) > 1_000_000
    assert "settings-modal-container" in main_js

    report = analyze_dictionary_coverage(real_ls_exe, REAL_DICT_PATH)
    assert len(report.matched_keys) >= 100
    assert report.total_exact_keys == len(report.matched_keys) + len(report.missing_in_bundle_keys)
    assert set(report.matched_keys).isdisjoint(set(report.missing_in_bundle_keys))
    assert report.untranslated_candidates == sorted(report.untranslated_candidates)
    assert report.candidate_count >= len(report.untranslated_candidates)
    assert json.dumps(report.to_dict(), ensure_ascii=False)

    after_stat = real_ls_exe.stat()
    after_dict_bytes = REAL_DICT_PATH.read_bytes()
    assert after_stat.st_size == before_stat.st_size
    assert after_stat.st_mtime_ns == before_stat.st_mtime_ns
    assert after_dict_bytes == before_dict_bytes


def test_js_lexer_ignores_string_comment_regex_and_template_false_positives() -> None:
    sample_js = r"""
    // title: "Comment Title"
    /* label: "Block Comment Label" */
    const check = (
        b.startsWith("label: \"Fake Inside String\"")
        || /description: "Regex Fake"/.test(b)
    );
    const tmpl = `prefix label: "Template Body Fake" ${ { subtitle: "Inside Template Expr" } }`;
    const ratio = 100 / 2;
    const real = {
      'aria-label': 'Single Quoted Aria',
      "aria-label": "Double Quoted Aria",
      label: "Real UI Label",
    };
    """
    candidates = extract_ui_string_candidates(sample_js)
    assert candidates == {
        "Inside Template Expr",
        "Single Quoted Aria",
        "Double Quoted Aria",
        "Real UI Label",
    }


def test_extract_setting_definitions_and_structured_candidates() -> None:
    sample_js = """
    const settings = new Map([
      ["zebraSetting", {
        screen: "Editor",
        label: "Zebra Mode",
        description: "Enable zebra striping in editor.",
        isProviderSetting: !0,
      }],
      ["autoCheckForUpdates", {
        screen: "General",
        label: "Auto-check for updates",
        description: "Automatically check for updates in the background.",
        isProviderSetting: false,
      }],
      ["notASettingTuple", {
        label: "Regular Tuple Label",
        description: "No provider flag here.",
      }],
    ]);
    const extra = { title: "Standalone Title" };
    """
    defs = extract_setting_definitions(sample_js)
    assert [d["setting_id"] for d in defs] == ["autoCheckForUpdates", "zebraSetting"]
    assert defs[0]["screen"] == "General"
    assert defs[0]["label"] == "Auto-check for updates"
    assert defs[0]["description"] == "Automatically check for updates in the background."
    assert isinstance(defs[0]["offset"], int)

    structured = extract_structured_candidates(sample_js)
    by_text = {item["text"]: item for item in structured}

    assert by_text["Auto-check for updates"]["setting_ids"] == ["autoCheckForUpdates"]
    assert by_text["Auto-check for updates"]["screens"] == ["General"]
    assert by_text["Auto-check for updates"]["source_kinds"] == ["setting_definition"]
    assert by_text["Auto-check for updates"]["properties"] == ["label"]

    assert by_text["Standalone Title"]["setting_ids"] == []
    assert by_text["Standalone Title"]["screens"] == []
    assert by_text["Standalone Title"]["source_kinds"] == ["ui_property"]
    assert by_text["Standalone Title"]["properties"] == ["title"]


def test_trailing_space_key_split_node_and_update_metadata(tmp_path: Path) -> None:
    main_js = (
        'const node = { children: ["Project ID: ", projectId] };\n'
        'const cfg = ["autoCheckForUpdates", { screen: "General", label: "Auto-check for updates", '
        'description: "Check updates automatically.", isProviderSetting: false }];\n'
    )
    exe_path = tmp_path / "language_server.exe"
    exe_path.write_bytes(_build_zip_bytes({"index.html": "<html></html>", "main.js": main_js}))

    dict_payload = {
        "meta": {"version": "2026.12.01", "targetAppVersion": "1.2.3"},
        "exact": {
            "Project ID: ": "プロジェクト ID: ",
            "Auto-check for updates": "アップデートを自動確認",
        },
        "patterns": [],
    }
    dict_path = tmp_path / "settings-ja.json"
    dict_path.write_text(json.dumps(dict_payload, ensure_ascii=False), encoding="utf-8")

    report = analyze_dictionary_coverage(exe_path, dict_path, app_version="1.2.4")
    assert report.matched_keys == ["Project ID: ", "Auto-check for updates"]
    assert report.missing_in_bundle_keys == []
    assert report.app_version == "1.2.4"
    assert report.dict_version == "2026.12.01"
    assert report.dict_target_app_version == "1.2.3"
    assert report.resolved_dict_path == str(dict_path.resolve())
    assert report.extractor_version == EXTRACTOR_VERSION
    assert report.bundle_sha256 == hashlib.sha256(main_js.encode("utf-8")).hexdigest()
    assert len(report.setting_definitions) == 1
    assert report.setting_definitions[0]["setting_id"] == "autoCheckForUpdates"
    assert len(report.candidates) == 2

    as_dict = report.to_dict()
    assert as_dict["bundle_sha256"] == report.bundle_sha256
    assert as_dict["extractor_version"] == EXTRACTOR_VERSION
    assert as_dict["app_version"] == "1.2.4"
    assert as_dict["dict_version"] == "2026.12.01"
    assert as_dict["dict_target_app_version"] == "1.2.3"
    assert len(as_dict["candidates"]) == 2
    assert len(as_dict["setting_definitions"]) == 1


def test_analyze_dictionary_coverage_rejects_bom_and_duplicate_keys(tmp_path: Path) -> None:
    exe_path = tmp_path / "language_server.exe"
    exe_path.write_bytes(
        _build_zip_bytes(
            {"index.html": "<html></html>", "main.js": 'const x = { label: "Settings" };'}
        )
    )

    bom_dict = tmp_path / "bom.json"
    bom_dict.write_bytes(b"\xef\xbb\xbf" + b'{"exact": {"Settings": "\xe8\xa8\xad\xe5\xae\x9a"}}')
    with pytest.raises(ExtractionError, match="BOM"):
        analyze_dictionary_coverage(exe_path, bom_dict)

    dup_dict = tmp_path / "dup.json"
    dup_dict.write_text(
        '{"exact": {"Settings": "設定1", "Settings": "設定2"}}',
        encoding="utf-8",
    )
    with pytest.raises(ExtractionError, match="重複"):
        analyze_dictionary_coverage(exe_path, dup_dict)


def test_variant_suggestions_and_conflicts_and_template(tmp_path: Path) -> None:
    assert _normalize_variant_key("  Don\u2019t  \u201cstop\u201d\u2026  ") == 'don\'t "stop"...'
    assert _normalize_variant_key("\u2018Hello\u2019") == "'hello'"

    main_js = (
        'const a = { label: "Enable Auto Save..." };\n'
        'const b = { label: "Reset   Settings" };\n'
        'const c = { label: "Brand New Option" };\n'
    )
    exe_path = tmp_path / "language_server.exe"
    exe_path.write_bytes(_build_zip_bytes({"index.html": "<html></html>", "main.js": main_js}))

    dict_payload = {
        "meta": {"version": "2026.12.01", "targetAppVersion": "1.2.3"},
        "exact": {
            "enable auto save\u2026": "自動保存を有効化...",
            "Reset settings": "設定をリセット",
            "reset  settings": "設定を初期化",
        },
        "patterns": [],
    }
    dict_path = tmp_path / "settings-ja.json"
    dict_path.write_text(json.dumps(dict_payload, ensure_ascii=False), encoding="utf-8")

    report = analyze_dictionary_coverage(exe_path, dict_path, app_version="1.2.4")
    assert report.untranslated_candidates == [
        "Brand New Option",
        "Enable Auto Save...",
        "Reset   Settings",
    ]
    assert report.variant_suggestions == [
        {
            "candidate": "Enable Auto Save...",
            "matched_key": "enable auto save\u2026",
            "translation": "自動保存を有効化...",
            "normalized_key": "enable auto save...",
        }
    ]
    assert report.variant_conflicts == [
        {
            "candidate": "Reset   Settings",
            "normalized_key": "reset settings",
            "conflicting_entries": [
                {"key": "Reset settings", "translation": "設定をリセット"},
                {"key": "reset  settings", "translation": "設定を初期化"},
            ],
        }
    ]

    template = build_translation_template(report)
    assert template["meta"] == {
        "app_version": "1.2.4",
        "dict_version": "2026.12.01",
        "dict_target_app_version": "1.2.3",
        "extractor_version": EXTRACTOR_VERSION,
        "bundle_sha256": report.bundle_sha256,
    }
    assert template["exact"] == {
        "Brand New Option": "",
        "Reset   Settings": "",
    }
    assert template["variant_suggestions"] == report.variant_suggestions
    assert template["variant_conflicts"] == report.variant_conflicts


def test_baseline_diff_comparison_and_validation(tmp_path: Path) -> None:
    main_js = (
        'const s1 = ["autoSave", { screen: "Editor", label: "Auto Save", '
        'description: "Save files automatically after delay.", isProviderSetting: true }];\n'
        'const extra = { title: "New Panel" };\n'
    )
    exe_path = tmp_path / "language_server.exe"
    exe_path.write_bytes(_build_zip_bytes({"index.html": "<html></html>", "main.js": main_js}))

    dict_payload = {
        "exact": {
            "Save files automatically.": "ファイルを自動保存します。",
            "Auto Save": "自動保存",
        },
        "patterns": [],
    }
    dict_path = tmp_path / "settings-ja.json"
    dict_path.write_text(json.dumps(dict_payload, ensure_ascii=False), encoding="utf-8")

    baseline_payload = {
        "app_version": "1.2.3",
        "extractor_version": "1.0.0",
        "candidates": [
            {"text": "Auto Save"},
            {"text": "Save files automatically."},
            {"text": "Legacy Option"},
        ],
        "setting_definitions": [
            {
                "setting_id": "autoSave",
                "screen": "Editor",
                "label": "Auto Save",
                "description": "Save files automatically.",
            }
        ],
    }
    baseline_path = tmp_path / "baseline.json"
    baseline_path.write_text(json.dumps(baseline_payload, ensure_ascii=False), encoding="utf-8")

    report = analyze_dictionary_coverage(
        exe_path, dict_path, app_version="1.2.4", baseline_path=baseline_path
    )
    assert report.baseline_diff == {
        "baseline_app_version": "1.2.3",
        "baseline_extractor_version": "1.0.0",
        "extractor_version_changed": True,
        "added_candidates": ["New Panel", "Save files automatically after delay."],
        "removed_candidates": ["Legacy Option", "Save files automatically."],
        "changed_settings": [
            {
                "setting_id": "autoSave",
                "screen": "Editor",
                "field": "description",
                "old_text": "Save files automatically.",
                "new_text": "Save files automatically after delay.",
                "old_translation": "ファイルを自動保存します。",
            }
        ],
    }
    assert report.to_dict()["baseline_diff"] == report.baseline_diff

    same_ver_baseline = tmp_path / "baseline_same_ver.json"
    same_ver_baseline.write_text(
        json.dumps(
            {
                "app_version": "1.2.4",
                "extractor_version": EXTRACTOR_VERSION,
                "candidates": [],
            }
        ),
        encoding="utf-8",
    )
    same_ver_report = analyze_dictionary_coverage(
        exe_path, dict_path, baseline_path=same_ver_baseline
    )
    assert same_ver_report.baseline_diff is not None
    assert same_ver_report.baseline_diff["extractor_version_changed"] is False

    invalid_baseline = tmp_path / "missing_candidates.json"
    invalid_baseline.write_text(json.dumps({"app_version": "1.2.3"}), encoding="utf-8")
    with pytest.raises(ExtractionError, match="candidates"):
        analyze_dictionary_coverage(exe_path, dict_path, baseline_path=invalid_baseline)

    with pytest.raises(ExtractionError):
        analyze_dictionary_coverage(
            exe_path, dict_path, baseline_path=tmp_path / "does_not_exist.json"
        )
