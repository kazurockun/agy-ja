"""Antigravity 2.0 Settings 日本語化ツールの CLI エントリポイント。"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Final

from agy_ja import DICT_ENV_VAR
from agy_ja.asar import AsarError
from agy_ja.dict_merge import merge_dictionary_file
from agy_ja.extractor import (
    ExtractionError,
    analyze_dictionary_coverage,
    build_translation_template,
)
from agy_ja.locator import (
    read_app_version,
    resolve_asar_for_language_server,
    resolve_asar_path,
    resolve_language_server_path,
)
from agy_ja.patcher import (
    FileLockedError,
    PatchError,
    ProcessRunningError,
    apply_patch,
    default_dict_path,
    inspect_status,
    restore_backup,
    validate_dictionary_file,
)

__all__: Final[tuple[str, ...]] = (
    "EXIT_OK",
    "EXIT_ERROR",
    "EXIT_LOCKED",
    "build_parser",
    "main",
)

EXIT_OK: Final[int] = 0
EXIT_ERROR: Final[int] = 1
EXIT_LOCKED: Final[int] = 2

_QUIT_GUIDANCE: Final[str] = (
    "対処方法: システムトレイの Antigravity アイコンを右クリック → 「Quit」で"
    "完全終了してから再実行してください。"
)


def build_parser() -> argparse.ArgumentParser:
    """CLI サブコマンドパーサーを構築して返す。"""
    parser = argparse.ArgumentParser(
        prog="agy-ja",
        description="Antigravity 2.0 Settings 日本語化パッチ管理 CLI",
    )
    subparsers = parser.add_subparsers(
        dest="command",
        required=True,
        title="サブコマンド",
        metavar="COMMAND",
    )

    status_parser = subparsers.add_parser(
        "status",
        help="パッチ適用状態・バックアップ整合性・辞書・プロセス稼働状態を表示します",
    )
    status_parser.add_argument(
        "--asar",
        type=Path,
        default=None,
        metavar="PATH",
        help="対象の app.asar パス（未指定時は自動検出）",
    )
    status_parser.add_argument(
        "--dict",
        type=Path,
        default=None,
        metavar="PATH",
        help="状態確認対象の翻訳辞書 JSON パス（未指定時は既定優先順で解決）",
    )
    status_parser.add_argument(
        "--json",
        action="store_true",
        help="診断結果を JSON 形式で標準出力へ出力します",
    )

    apply_parser = subparsers.add_parser(
        "apply",
        help="app.asar へ日本語化パッチを適用（または冪等に再適用）します",
    )
    apply_parser.add_argument(
        "--asar",
        type=Path,
        default=None,
        metavar="PATH",
        help="対象の app.asar パス（未指定時は自動検出）",
    )
    apply_parser.add_argument(
        "--dict",
        type=Path,
        default=None,
        metavar="PATH",
        help="使用する翻訳辞書 JSON パス（未指定時は既定辞書）",
    )
    apply_parser.add_argument(
        "--skip-process-check",
        action="store_true",
        help="Antigravity.exe の稼働プロセス確認をスキップします",
    )
    apply_parser.add_argument(
        "--dry-run",
        action="store_true",
        help="事前検証のみ実行し、ファイルを一切変更しません",
    )

    restore_parser = subparsers.add_parser(
        "restore",
        help="オリジナルバックアップ (.orig.bak) から app.asar を復元します",
    )
    restore_parser.add_argument(
        "--asar",
        type=Path,
        default=None,
        metavar="PATH",
        help="対象の app.asar パス（未指定時は自動検出）",
    )
    restore_parser.add_argument(
        "--skip-process-check",
        action="store_true",
        help="Antigravity.exe の稼働プロセス確認をスキップします",
    )

    extract_parser = subparsers.add_parser(
        "extract",
        help="language_server.exe から UI 文字列を抽出し、辞書カバレッジを解析します",
    )
    extract_parser.add_argument(
        "--ls-exe",
        type=Path,
        default=None,
        metavar="PATH",
        help="language_server.exe のパス",
    )
    extract_parser.add_argument(
        "--asar",
        type=Path,
        default=None,
        metavar="PATH",
        help="language_server.exe 検出の基準とする app.asar パス",
    )
    extract_parser.add_argument(
        "--dict",
        type=Path,
        default=None,
        metavar="PATH",
        help="比較対象の翻訳辞書 JSON パス（未指定時は既定辞書）",
    )
    extract_parser.add_argument(
        "--output",
        type=Path,
        default=None,
        metavar="PATH",
        help="解析レポートを保存する UTF-8 JSON ファイルパス",
    )
    extract_parser.add_argument(
        "--baseline",
        type=Path,
        default=None,
        metavar="PATH",
        help="差分解析に使用する前版抽出レポート JSON ファイルパス",
    )
    extract_parser.add_argument(
        "--emit-template",
        type=Path,
        default=None,
        metavar="PATH",
        help="未翻訳候補の翻訳テンプレート JSON を保存するファイルパス",
    )
    extract_parser.add_argument(
        "--limit",
        type=int,
        default=20,
        metavar="N",
        help="未検出キーおよび未翻訳候補の最大表示件数（既定: 20）",
    )

    validate_parser = subparsers.add_parser(
        "validate-dict",
        help="翻訳辞書 JSON の構文とスキーマを検証します",
    )
    validate_parser.add_argument(
        "--dict",
        type=Path,
        default=None,
        metavar="PATH",
        help="検証する翻訳辞書 JSON パス（未指定時は既定辞書）",
    )

    merge_parser = subparsers.add_parser(
        "merge-dict",
        help="翻訳済みテンプレート JSON を翻訳辞書へ安全に追加マージします",
    )
    merge_parser.add_argument(
        "--template",
        type=Path,
        required=True,
        metavar="PATH",
        help="翻訳済みテンプレート JSON パス",
    )
    merge_parser.add_argument(
        "--dict",
        type=Path,
        default=None,
        metavar="PATH",
        help="マージ対象の翻訳辞書 JSON パス（未指定時は既定辞書）",
    )
    merge_parser.add_argument(
        "--apply",
        action="store_true",
        help="変更を辞書ファイルへ書き込みます（未指定時はドライラン）",
    )
    merge_parser.add_argument(
        "--target-app-version",
        type=str,
        default=None,
        metavar="STR",
        help="meta.targetAppVersion に設定するアプリバージョン文字列",
    )
    merge_parser.add_argument(
        "--dict-version",
        type=str,
        default=None,
        metavar="STR",
        help="meta.version に設定する辞書バージョン文字列",
    )

    return parser


def _print_warnings(warnings: list[str]) -> None:
    if not warnings:
        return
    print("警告:")
    for item in warnings:
        print(f"  - {item}")


def _handle_status(args: argparse.Namespace) -> int:
    asar_arg: Path | None = args.asar
    dict_arg: Path | None = args.dict
    as_json: bool = bool(args.json)

    asar_path = resolve_asar_path(asar_arg)
    status = inspect_status(asar_path, dict_path=dict_arg)

    if as_json:
        print(json.dumps(status.to_dict(), ensure_ascii=False, indent=2))
        return EXIT_OK

    if status.is_patched:
        patch_state = f"適用済み (パッチバージョン: {status.patch_version or '不明'})"
    elif status.main_patched or status.preload_patched:
        patch_state = (
            f"不完全適用 (main={status.main_patched}, preload={status.preload_patched})"
        )
    else:
        patch_state = "未適用"

    if not status.backup_exists:
        backup_state = "未作成"
    elif status.backup_valid:
        backup_state = f"正常 (SHA-256: {status.backup_sha256})"
    else:
        backup_state = f"破損または不正 (SHA-256: {status.backup_sha256 or '不明'})"

    if status.running_pids:
        pid_text = ", ".join(str(pid) for pid in status.running_pids)
        process_state = f"稼働中 (PID: {pid_text})"
    else:
        process_state = "停止中"

    source_labels: dict[str, str] = {
        "explicit": "明示指定 (--dict)",
        "env": f"環境変数 ({DICT_ENV_VAR})",
        "default": "一次辞書 (既定)",
        "fallback": "フォールバック辞書",
    }
    dict_source_label = (
        source_labels.get(status.dict_source, status.dict_source)
        if status.dict_source is not None
        else "未解決"
    )
    if status.dict_valid:
        dict_state = (
            f"有効 (exact: {status.dict_exact_count} 件, "
            f"patterns: {status.dict_pattern_count} 件)"
        )
    else:
        dict_state = f"不正 ({status.dict_error or '検証失敗'})"

    print("=== Antigravity Settings 日本語化ステータス ===")
    print(f"インストール先 (app.asar): {status.asar_path}")
    print(f"Antigravity バージョン   : {status.app_version}")
    print(f"app.asar SHA-256         : {status.asar_sha256}")
    print(f"パッチ状態               : {patch_state}")
    print(f"バックアップパス         : {status.backup_path}")
    print(f"バックアップ整合性       : {backup_state}")
    print(
        f"メタデータ               : {'あり' if status.meta_exists else 'なし'} "
        f"({status.meta_path})"
    )
    print(f"Antigravity プロセス状態 : {process_state}")
    print(f"使用辞書 ({dict_source_label}): {status.resolved_dict_path or '(未設定)'}")
    print(f"辞書検証・エントリ数     : {dict_state}")
    print(
        f"フォールバック辞書       : "
        f"{'配置済み' if status.fallback_dict_exists else '未配置'} "
        f"({status.fallback_dict_path})"
    )
    print("辞書パス解決優先順位:")
    print(f"  1. 環境変数 {DICT_ENV_VAR}")
    print(f"  2. 一次辞書 ({default_dict_path()})")
    print(f"  3. フォールバック辞書 ({status.fallback_dict_path})")
    _print_warnings(status.warnings)
    return EXIT_OK


def _handle_apply(args: argparse.Namespace) -> int:
    asar_arg: Path | None = args.asar
    dict_arg: Path | None = args.dict
    skip_process_check: bool = bool(args.skip_process_check)
    dry_run: bool = bool(args.dry_run)

    asar_path = resolve_asar_path(asar_arg)
    result = apply_patch(
        asar_path,
        dict_path=dict_arg,
        check_process=not skip_process_check,
        dry_run=dry_run,
    )

    if result.backup_created:
        backup_note = "初回作成予定" if result.dry_run else "初回作成"
    elif result.backup_updated:
        prev_ver = result.previous_app_version or "不明"
        action = "更新予定" if result.dry_run else "更新"
        backup_note = f"公式アップデート検知により{action} ({prev_ver} -> {result.app_version})"
    else:
        backup_note = "既存オリジナルを保持"

    if result.dry_run:
        print("[DRY-RUN] パッチ適用の検証が完了しました（ファイルは変更されていません）。")
    elif result.already_patched:
        print("日本語化パッチを再適用しました（冪等更新完了）。")
    else:
        print("日本語化パッチを適用しました。")

    print(f"対象 app.asar          : {result.asar_path}")
    print(f"Antigravity バージョン : {result.app_version}")
    print(f"パッチバージョン       : {result.patch_version}")
    print(f"バックアップ           : {backup_note} ({result.backup_path})")
    print(f"使用辞書               : {result.dict_path}")
    print(
        f"辞書エントリ数         : exact={result.dict_exact_count} 件, "
        f"patterns={result.dict_pattern_count} 件"
    )
    print(f"フォールバック辞書     : {result.fallback_dict_path}")
    print(f"適用後 SHA-256         : {result.patched_sha256}")
    _print_warnings(result.warnings)

    if not result.dry_run:
        print("Antigravity を起動して Settings を開くと日本語化されます。")
    return EXIT_OK


def _handle_restore(args: argparse.Namespace) -> int:
    asar_arg: Path | None = args.asar
    skip_process_check: bool = bool(args.skip_process_check)

    asar_path = resolve_asar_path(asar_arg)
    result = restore_backup(asar_path, check_process=not skip_process_check)

    sha_matched = result.orig_sha256 == result.restored_sha256
    sha_status = "一致 (原本と同一)" if sha_matched else "不一致"

    print("オリジナルバックアップから app.asar を復元しました。")
    print(f"対象 app.asar          : {result.asar_path}")
    print(
        f"参照バックアップ       : {result.backup_path} "
        f"({'保持' if result.backup_retained else '削除'})"
    )
    print(f"Antigravity バージョン : {result.app_version}")
    print(f"SHA-256 一致確認       : {sha_status} ({result.restored_sha256})")
    _print_warnings(result.warnings)
    return EXIT_OK


def _print_limited_items(header: str, items: list[str], limit: int) -> None:
    print(f"{header} ({len(items)} 件):")
    if not items:
        print("  (なし)")
        return
    if limit == 0:
        print(f"  (表示上限 0 のため省略: 全 {len(items)} 件)")
        return
    shown = items[:limit]
    for item in shown:
        print(f"  - {item}")
    remaining = len(items) - len(shown)
    if remaining > 0:
        print(f"  ... 他 {remaining} 件")


def _print_baseline_diff(
    baseline_diff: dict[str, object],
    current_extractor_version: str,
    limit: int,
) -> None:
    baseline_app_ver = baseline_diff.get("baseline_app_version", "unknown")
    baseline_ext_ver = baseline_diff.get("baseline_extractor_version", "unknown")
    print("ベースライン差分:")
    print(f"  前版アプリバージョン : {baseline_app_ver}")
    print(f"  前版抽出器バージョン : {baseline_ext_ver}")
    if baseline_diff.get("extractor_version_changed"):
        print(
            "  注意: 抽出器バージョンが変化しています "
            f"({baseline_ext_ver} -> {current_extractor_version})。"
            "差分に抽出ロジック変更の影響が含まれる可能性があります。"
        )

    added_raw = baseline_diff.get("added_candidates")
    added = [str(item) for item in added_raw] if isinstance(added_raw, list) else []
    removed_raw = baseline_diff.get("removed_candidates")
    removed = [str(item) for item in removed_raw] if isinstance(removed_raw, list) else []
    _print_limited_items("ベースライン比 追加候補", added, limit)
    _print_limited_items("ベースライン比 削除候補", removed, limit)

    changed_raw = baseline_diff.get("changed_settings")
    changed = (
        [item for item in changed_raw if isinstance(item, dict)]
        if isinstance(changed_raw, list)
        else []
    )
    changed_lines: list[str] = []
    for item in changed:
        sid = str(item.get("setting_id", ""))
        screen = str(item.get("screen", ""))
        field_name = str(item.get("field", ""))
        old_text = str(item.get("old_text", ""))
        new_text = str(item.get("new_text", ""))
        old_trans = item.get("old_translation")
        old_trans_label = str(old_trans) if isinstance(old_trans, str) else "(未翻訳)"
        prefix = f"[{screen}] {sid}.{field_name}" if screen else f"{sid}.{field_name}"
        changed_lines.append(
            f"{prefix}: 旧原文={old_text!r} | 新原文={new_text!r} | 旧訳={old_trans_label!r}"
        )
    _print_limited_items("ベースライン比 設定 ID 変更", changed_lines, limit)


def _handle_extract(args: argparse.Namespace) -> int:
    ls_exe_arg: Path | None = args.ls_exe
    asar_arg: Path | None = args.asar
    dict_arg: Path | None = args.dict
    output_arg: Path | None = args.output
    baseline_arg: Path | None = args.baseline
    emit_template_arg: Path | None = args.emit_template
    limit: int = int(args.limit)

    if limit < 0:
        raise ValueError("--limit には 0 以上の整数を指定してください。")

    target_dict = dict_arg if dict_arg is not None else default_dict_path()
    resolved_dict = target_dict.resolve()
    if output_arg is not None and Path(output_arg).resolve() == resolved_dict:
        raise ValueError(f"--output に辞書ファイルと同一パスは指定できません: {output_arg}")
    if emit_template_arg is not None and Path(emit_template_arg).resolve() == resolved_dict:
        raise ValueError(
            f"--emit-template に辞書ファイルと同一パスは指定できません: {emit_template_arg}"
        )
    if (
        output_arg is not None
        and emit_template_arg is not None
        and Path(output_arg).resolve() == Path(emit_template_arg).resolve()
    ):
        raise ValueError(
            f"--output と --emit-template に同一パスは指定できません: {output_arg}"
        )

    ls_exe_path = resolve_language_server_path(explicit=ls_exe_arg, asar_path=asar_arg)
    asar_path = (
        resolve_asar_path(asar_arg)
        if asar_arg is not None
        else resolve_asar_for_language_server(ls_exe_path)
    )
    app_version = read_app_version(asar_path) if asar_path is not None else "unknown"

    report = analyze_dictionary_coverage(
        ls_exe_path,
        target_dict,
        app_version=app_version,
        baseline_path=baseline_arg,
    )

    coverage_pct = (
        (report.matched_count / report.total_exact_keys) * 100.0
        if report.total_exact_keys > 0
        else 0.0
    )

    print("=== UI 文字列抽出・辞書カバレッジ解析 ===")
    print(f"language_server.exe    : {report.ls_exe_path}")
    print(f"アプリバージョン       : {report.app_version}")
    print(f"比較対象辞書           : {report.dict_path}")
    print(f"使用辞書パス           : {report.resolved_dict_path}")
    print(f"辞書バージョン         : {report.dict_version}")
    print(f"辞書対象アプリ版       : {report.dict_target_app_version}")
    print(f"バンドル SHA-256       : {report.bundle_sha256}")
    print(f"抽出器バージョン       : {report.extractor_version}")
    print(f"抽出 main.js サイズ    : {report.main_js_chars:,} 文字")
    print(f"辞書 exact キー総数    : {report.total_exact_keys} 件")
    print(f"バンドル一致件数       : {report.matched_count} 件 ({coverage_pct:.1f}%)")
    print(f"バンドル未検出キー数   : {report.missing_in_bundle_count} 件")
    print(f"抽出 UI 候補総数       : {report.candidate_count} 件")
    print(f"未翻訳候補数           : {report.untranslated_count} 件")
    print(f"表記ゆれ既訳提案数     : {len(report.variant_suggestions)} 件")
    print(f"表記ゆれ競合数         : {len(report.variant_conflicts)} 件")
    _print_limited_items("未検出キー（変更・廃止候補）", report.missing_in_bundle_keys, limit)
    _print_limited_items("未翻訳候補", report.untranslated_candidates, limit)
    if report.baseline_diff is not None:
        _print_baseline_diff(report.baseline_diff, report.extractor_version, limit)

    if output_arg is not None:
        output_path = Path(output_arg)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(report.to_dict(), ensure_ascii=False, indent=2) + "\n"
        output_path.write_text(payload, encoding="utf-8")
        print(f"解析レポートを JSON ファイルに保存しました: {output_path}")

    if emit_template_arg is not None:
        template_path = Path(emit_template_arg)
        template_path.parent.mkdir(parents=True, exist_ok=True)
        template_payload = (
            json.dumps(build_translation_template(report), ensure_ascii=False, indent=2) + "\n"
        )
        template_path.write_text(template_payload, encoding="utf-8")
        print(f"翻訳テンプレートを JSON ファイルに保存しました: {template_path}")

    return EXIT_OK


def _handle_validate_dict(args: argparse.Namespace) -> int:
    dict_arg: Path | None = args.dict
    target_dict = dict_arg if dict_arg is not None else default_dict_path()
    exact_count, pattern_count = validate_dictionary_file(target_dict)

    print("翻訳辞書の検証に成功しました。")
    print(f"辞書ファイル     : {target_dict}")
    print(f"exact 件数       : {exact_count} 件")
    print(f"patterns 件数    : {pattern_count} 件")
    return EXIT_OK


def _handle_merge_dict(args: argparse.Namespace) -> int:
    template_arg: Path = args.template
    dict_arg: Path | None = args.dict
    apply_changes: bool = bool(args.apply)
    target_app_version: str | None = args.target_app_version
    dict_version: str | None = args.dict_version

    target_dict = dict_arg if dict_arg is not None else default_dict_path()
    result = merge_dictionary_file(
        template_arg,
        target_dict,
        apply=apply_changes,
        target_app_version=target_app_version,
        dict_version=dict_version,
    )

    if not result.applied:
        print("[DRY-RUN] 辞書マージの検証が完了しました（ファイルは変更されていません）。")
    else:
        print("翻訳辞書へマージを適用しました。")
    print(f"対象辞書       : {result.dict_path}")
    print(f"テンプレート   : {result.template_path}")
    print(f"追加件数       : {result.added_count} 件")
    print(f"無変更件数     : {result.unchanged_count} 件")
    print(f"スキップ件数   : {result.skipped_empty_count} 件")
    print(f"meta 更新      : {'あり' if result.meta_updated else 'なし'}")
    return EXIT_OK


def main(argv: list[str] | None = None) -> int:
    """CLI コマンドを実行し、規定の終了コードを返す。"""
    parser = build_parser()
    args = parser.parse_args(argv)
    command: str = args.command

    try:
        if command == "status":
            return _handle_status(args)
        if command == "apply":
            return _handle_apply(args)
        if command == "restore":
            return _handle_restore(args)
        if command == "extract":
            return _handle_extract(args)
        if command == "validate-dict":
            return _handle_validate_dict(args)
        if command == "merge-dict":
            return _handle_merge_dict(args)
        raise ValueError(f"未対応のサブコマンドです: {command}")
    except (ProcessRunningError, FileLockedError) as exc:
        message = str(exc)
        print(f"エラー: {message}", file=sys.stderr)
        if "Quit" not in message:
            print(_QUIT_GUIDANCE, file=sys.stderr)
        return EXIT_LOCKED
    except (
        PatchError,
        AsarError,
        ExtractionError,
        FileNotFoundError,
        OSError,
        ValueError,
    ) as exc:
        print(f"エラー: {exc}", file=sys.stderr)
        return EXIT_ERROR
