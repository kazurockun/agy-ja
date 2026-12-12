"""Tests for dict/settings-ja.json schema, coverage (A)-(L), and JS runtime compatibility."""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
DICT_PATH = REPO_ROOT / "dict" / "settings-ja.json"
PRELOAD_RUNTIME_PATH = REPO_ROOT / "runtime" / "preload_runtime.js"

JAPANESE_CHAR_RE = re.compile(r"[\u3040-\u309F\u30A0-\u30FF\u4E00-\u9FFF]")
NUMERIC_ONLY_RE = re.compile(r"^[+-]?\d+(?:[.,]\d+)?$")
PLACEHOLDER_INDEX_RE = re.compile(r"\$([1-9])")
URL_OR_PATH_RE = re.compile(r"^(?:https?://|/|\\|[A-Za-z]:\\)")
SEMVER_RE = re.compile(r"^\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.-]+)?$")

REQUIRED_PATTERN_IDS: tuple[str, ...] = (
    "manage-app-settings",
    "your-plan-value",
    "available-ai-credits-value",
    "project-id-value",
    "send-feedback-as",
    "low-contrast-ratio",
    "terminal-sandbox-unavailable",
    "delete-entity",
    "delete-confirm-prefix",
    "queued-sends-immediately",
    "queued-after-turn",
    "queued-empty-prompt",
    "disabled-by-admin",
    "sidebar-version",
    "exited-with-code",
    "browser-cookie-count",
    "browser-deleted-cookies",
    "browser-delete-cookies-aria",
    "project-edit-name",
    "project-active-conversations",
    "project-archived-conversations",
    "project-manage-resources-full",
    "project-manage-resources-short",
    "project-outside-agent-settings",
    "project-outside-settings",
    "voice-choose-title",
    "dictation-no-matching-languages",
    "settings-search-no-match",
    "settings-search-result-count",
    "credentials-replace-env-var",
    "credentials-replace-secret",
    "credentials-add-entity-label",
    "credentials-project-label",
    "credentials-configure-aria",
    "credentials-replace-aria",
    "credentials-delete-aria",
    "credentials-basic-user",
    "credentials-reserved-env-var-key",
    "credentials-reserved-env-var-name",
    "credentials-duplicate-env-var-delete",
    "credentials-duplicate-env-var-replace",
    "api-key-restart-required",
    "api-key-saved-ending-in",
    "banked-resets-available",
    "banked-resets-remaining-left",
    "banked-reset-expires",
    "computer-use-permission-for-app",
    "computer-use-last-used",
    "computer-use-couldnt-save",
    "customizations-upload-all-local",
    "customizations-uploading-skill",
    "browser-cookies-for-site",
    "remote-env-secrets-and-vars",
    "remote-env-secrets-only",
    "remote-local-and-surface-conversations",
    "remote-controls-permissions",
    "computer-use-couldnt-save-choice",
    "account-permanently-delete",
    "voice-delete-recordings-confirm",
    "shortcuts-recording-aria",
    "plugins-build-with-title",
    "plugins-no-build-with-available",
    "customizations-filter-skills-rules",
    "plugin-reconnect-aria",
    "plugin-sign-in-to-aria",
    "plugin-auth-code-for",
    "plugin-label-for",
    "api-key-relaunch-failed",
    "banked-resets-count",
    "banked-reset-coverage-expires",
    "banked-reset-redeemed",
    "banked-reset-confirm-expires",
    "browser-no-sites-match",
    "browser-update-cookies-aria",
    "browser-import-cookies-aria",
    "browser-no-cookies-for-site",
    "browser-couldnt-delete-cookies",
    "browser-couldnt-import-cookies",
    "browser-imported-cookies-from",
    "browser-imported-cookies-partial",
    "mcp-no-servers-found-for",
)

REQUIRED_CATEGORY_KEYS: dict[str, tuple[str, ...]] = {
    "A_navigation_common": (
        "Settings",
        "Settings Unavailable",
        "Close",
        "Back",
        "Open settings menu",
        "Advanced Settings",
        "Workspaces",
        "Projects",
        "Not in Project",
        "Conversations",
        "General",
        "Appearance",
        "Application",
        "Browser",
        "Account",
        "Notifications",
        "Models",
        "Customizations",
        "Shortcuts",
        "Give Feedback",
        "Developer",
        "Running",
        "Allow",
        "Ask",
        "Deny",
        "Save",
        "Cancel",
        "Delete",
        "Edit",
        "Remove",
        "Add",
        "Dismiss",
        "Select...",
        "Search...",
        "Saving…",
        "Saved",
        "Apply",
        "Done",
    ),
    "B_general": (
        "Configure agent execution, queued message delivery, and permissions.",
        "Execution",
        "Queued Messages",
        "Queue",
        "Send Immediately",
        "Enter to Send",
        "Command Setup Script",
        "Enable Terminal Sandbox",
        "Terminal Command Auto Execution",
        "Always Proceed",
        "Proceed in Sandbox",
        "Auto",
        "Request Review",
        "Require Review",
        "Inherit Global",
        "New Conversation Button",
        "New Workspace",
        "No Project",
        "Last Workspace",
        "Labs",
        "Permissions",
        "Global Permissions",
        "Permission Preset",
        "Security Preset",
        "Outside of folders file access policy",
        "Enable Sandbox Mode",
        "File Access Rules",
        "Network Access Rules",
        "Terminal Commands",
        "Commands Outside Sandbox",
        "MCP Tools",
        "Tool Permissions",
        "GitHub Permissions",
        "Voice",
        "Microphone",
        "Recordings",
        "Knowledge Work",
        "Simplified interface for research, writing, and everyday tasks.",
        "Software Engineering",
        "Full interface for coding, developer tools, and managing agents.",
        "Input Box",
        "Queued messages",
        "Enter to send",
        "Send message",
        "Command setup script",
        "Enable terminal sandbox",
        "Terminal command auto execution",
        "Best of N",
        "Dictation languages",
        "Plugin permissions",
        "File access rules",
        "Network access rules",
    ),
    "C_appearance": (
        "Configure the agent's visual theme and display preferences.",
        "Conversation Steps",
        "Theme",
        "System",
        "Light",
        "Dark",
        "Contrast",
        "Strong",
        "Font",
        "Font Size",
        "Light Theme",
        "Dark Theme",
        "Preset",
        "Reset to preset",
        "Background",
        "Foreground",
        "Accent",
        "Code Preview",
        "Conversation Width",
        "Markdown Artifact Width",
        "Context and Quota Indicator",
        "Terminal Placement",
        "Side Panel",
        "Bottom Panel",
        "Custom Context Menus",
        "Screen Reader Mode",
        "Conversation steps",
        "Conversation width",
        "Markdown artifact width",
        "Context and quota indicator",
        "Terminal placement",
        "Custom context menus",
        "Screen reader mode",
        "Font size",
    ),
    "D_application": (
        "Manage Antigravity app settings.",
        "Prevent Sleep",
        "Keep In Menu Bar",
        "Remote Control",
        "Enable Remote Control",
        "Device Name",
        "Open in Remote Control",
        "Copy link",
        "Notification Settings",
        "Open System Preferences",
        "Windows Subsystem for Linux",
        "Connected",
        "Connect",
        "Reopen Locally",
        "Version",
        "App version",
        "Automatic Check for Updates",
        "Prevent sleep",
        "Keep in menu bar",
        "Automatic check for updates",
        "Notification settings",
        "Device name",
        "copy link",
    ),
    "E_browser": (
        "Built-in Browser",
        "Open Links In",
        "External Browser",
        "Download Location",
        "Browsing Data",
        "Browsing History",
        "Clear Browsing Data?",
        "Cookies and other site data",
        "Cookies by Site",
        "Browser Subagent",
        "Enable Browser Agent",
        "Browser Javascript Execution Policy",
        "Browser Actuation Rules",
        "Browser Actuation Permissions",
        "Execute URLs",
        "Download files",
        "Organization Allowed Domains (Read-Only)",
        "Open links in",
        "Download location",
        "Browsing data",
        "Enable browser agent",
        "Browser JavaScript execution policy",
        "Browser actuation rules",
        "Sites with cookies",
    ),
    "F_account": (
        "Manage your plan, credentials, and general preferences.",
        "Enable Telemetry",
        "Marketing Emails",
        "Your Plan",
        "Your Plan:",
        "Project ID:",
        "Upgrade",
        "Google One Referral",
        "Invite a Friend",
        "Project Required",
        "License Required",
        "Select Project",
        "Manage License",
        "Sign Out",
        "Signing Out...",
        "Not Signed In",
        "Sign In",
        "Remote Agents Data",
        "Delete All Remote Agents Data",
        "Select your license",
        "Provide Google Cloud Project",
        "Select Billing Model",
        "Subscription",
        "Pay As You Go",
        "Enable telemetry",
        "Marketing emails",
        "Your plan",
        "Your plan:",
        "Google One referral",
        "Project required",
        "License required",
        "Not signed in",
        "Delete all Remote Agents data",
        "Select License",
        "Confirm Selection",
    ),
    "G_notifications": (
        "Manage your notification preferences.",
        "Enable Notifications for Agent",
        "Enable Sounds for Agent",
        "Sound",
        "Volume",
        "Set the volume of agent sounds.",
        "Enable notifications for agent",
        "Enable sounds for agent",
        "Chime volume",
    ),
    "H_models": (
        "Models & Usage",
        "Manage your model quota and credits.",
        "Model Credits",
        "Enable AI Credit Overages",
        "Available AI Credits:",
        "See Activity",
        "Get More AI Credits",
        "Model Quota",
        "No quota information available.",
        "Enable AI credit overages",
        "Orchestrator Settings",
        "Orchestrator Model",
        "Executor Model",
        "Model selection",
    ),
    "I_customizations": (
        "Configure default behaviors, skills, and MCP servers.",
        "Default Customizations",
        "Include Jetski Default Customizations",
        "Token Usage",
        "System Prompt",
        "Rules",
        "Customize Global Skills",
        "Custom Agents",
        "MCP Servers",
        "Installed MCP Servers",
        "Add MCP",
        "Open MCP Config",
        "Plugins",
        "Build With Google Plugins",
        "Hooks",
        "Manage Hooks",
        "Agent Hooks Configuration",
        "+ Add Hook",
        "Save Configuration",
        "Include Jetski default customizations",
        "Build With Google plugins",
        "Manage hooks",
        "Signed-in accounts",
        "There are no customizations enabled.",
    ),
    "J_shortcuts": (
        "Keyboard shortcuts for quick navigation and control.",
        "Keybinding Scheme",
        "Customize Shortcuts",
        "Search shortcuts...",
        "Reset All to Defaults",
        "Edit Shortcut",
        "Add Shortcut",
        "Remove Shortcut",
        "Reset to Default",
        "Navigation",
        "Conversation",
        "Layout Controls",
        "Accept Step",
        "Reject Step",
        "Toggle Model Selector",
        "Toggle Terminal",
        "Open Settings",
        "Open Command Palette",
        "Toggle Sidebar",
        "Pin / Unpin Conversation",
        "Open File Search",
        "VS Code Default",
        "Antigravity (AGY) Style",
        "Press keys...",
        "Stop Editing",
    ),
    "K_project_workspace": (
        "Workspace Settings",
        "Project Settings",
        "Project",
        "Workspace",
        "project",
        "workspace",
        "Skills",
        "Environment",
        "Setup Script",
        "Resources",
        "Folders",
        "Add Resource",
        "Add Folder",
        "Upload Files",
        "Google3 Configuration",
        "Danger Zone",
        "Delete Project",
        "Delete Workspace",
        "Permanently delete",
        "Setup script",
        "Delete project",
        "Delete workspace",
        "Files and resources in cloud workspaces",
        "resources",
        "folders",
        "projects",
        "workspaces",
    ),
    "L_feedback_developer_running": (
        "Feedback Type",
        "Bug Report",
        "Feature Request",
        "Auth and Billing",
        "Remote Control Issue",
        "General Feedback",
        "Description",
        "Steps to Reproduce",
        "Attach a screenshot (optional)",
        "Attach Antigravity server logs",
        "Send feedback as",
        "Thank you! Your feedback has been submitted successfully.",
        "Console Telemetry",
        "Override feature environment",
        "Operating System",
        "Host Environment",
        "Voice engine",
        "Running (Dev only)",
        "Stop",
        "Operating system",
        "Host environment",
        "Custom Flags",
        "Nothing is running right now",
        "Stopping…",
    ),
}


def _reject_duplicate_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise AssertionError(f"Duplicate JSON key detected: {key!r}")
        result[key] = value
    return result


def _load_dict_strict() -> dict[str, object]:
    raw_bytes = DICT_PATH.read_bytes()
    assert not raw_bytes.startswith(b"\xef\xbb\xbf"), "UTF-8 BOM must not be present"
    text = raw_bytes.decode("utf-8")
    loaded = json.loads(text, object_pairs_hook=_reject_duplicate_keys)
    assert isinstance(loaded, dict)
    return loaded


def test_dict_file_schema_and_meta() -> None:
    data = _load_dict_strict()
    assert set(data.keys()) >= {"meta", "exact", "patterns"}

    meta = data["meta"]
    assert isinstance(meta, dict)
    version = meta.get("version")
    assert isinstance(version, str) and SEMVER_RE.fullmatch(version)
    target_app_version = meta.get("targetAppVersion")
    assert isinstance(target_app_version, str) and SEMVER_RE.fullmatch(target_app_version)
    assert meta.get("locale") == "ja-JP"
    description = meta.get("description")
    assert isinstance(description, str) and description.strip() != ""

    exact = data["exact"]
    patterns = data["patterns"]
    assert isinstance(exact, dict)
    assert isinstance(patterns, list)


def test_exact_entries_are_valid_and_safe() -> None:
    data = _load_dict_strict()
    exact = data["exact"]
    assert isinstance(exact, dict)
    assert len(exact) > 0

    for key, value in exact.items():
        assert isinstance(key, str) and key.strip() != "", f"Empty exact key: {key!r}"
        assert isinstance(value, str) and value.strip() != "", f"Empty exact value for {key!r}"

        trimmed = key.strip()
        assert len(trimmed) > 1, f"Single-char key is too broad and forbidden: {key!r}"
        assert len(trimmed) <= 600, f"Key exceeds runtime MAX_TEXT_LENGTH (600): {key!r}"
        assert not NUMERIC_ONLY_RE.fullmatch(trimmed), (
            f"Numeric-only key is too broad and forbidden: {key!r}"
        )
        assert not URL_OR_PATH_RE.match(trimmed), f"Raw URL/path key forbidden: {key!r}"
        assert JAPANESE_CHAR_RE.search(value), (
            f"Translation value does not contain Japanese characters: {key!r} -> {value!r}"
        )


def test_patterns_schema_python_regex_and_capture_groups() -> None:
    data = _load_dict_strict()
    exact = data["exact"]
    patterns = data["patterns"]
    assert isinstance(exact, dict)
    assert isinstance(patterns, list)

    seen_ids: set[str] = set()
    for index, entry in enumerate(patterns):
        assert isinstance(entry, dict), f"patterns[{index}] must be object"
        pid = entry.get("id")
        regex = entry.get("regex")
        replace = entry.get("replace")

        assert isinstance(pid, str) and pid.strip() != "", f"Invalid id at patterns[{index}]"
        assert pid not in seen_ids, f"Duplicate pattern id: {pid!r}"
        seen_ids.add(pid)

        assert isinstance(regex, str) and regex != "", f"Invalid regex for {pid}"
        assert isinstance(replace, str) and replace != "", f"Invalid replace for {pid}"

        compiled = re.compile(regex)
        for ref in PLACEHOLDER_INDEX_RE.findall(replace):
            group_num = int(ref)
            assert group_num <= compiled.groups, (
                f"Pattern {pid!r} references ${group_num} but only has {compiled.groups} groups"
            )

        if "translateGroups" in entry:
            translate_groups = entry["translateGroups"]
            assert isinstance(translate_groups, list), f"{pid!r} translateGroups must be list"
            for grp in translate_groups:
                assert isinstance(grp, int) and not isinstance(grp, bool)
                assert 1 <= grp <= compiled.groups, (
                    f"{pid!r} translateGroups entry {grp} out of range (1..{compiled.groups})"
                )

    for required_id in REQUIRED_PATTERN_IDS:
        assert required_id in seen_ids, f"Missing required pattern id: {required_id}"

    for entity_key in (
        "Project",
        "Workspace",
        "project",
        "workspace",
        "resources",
        "folders",
        "projects",
        "workspaces",
        "environment variable",
        "network secret",
    ):
        assert entity_key in exact, (
            f"Missing exact key required for translateGroups: {entity_key!r}"
        )


def test_required_coverage_across_categories_a_to_l() -> None:
    data = _load_dict_strict()
    exact = data["exact"]
    assert isinstance(exact, dict)

    all_required = [key for keys in REQUIRED_CATEGORY_KEYS.values() for key in keys]
    assert len(all_required) >= 120

    missing_by_category: dict[str, list[str]] = {}
    for category, keys in REQUIRED_CATEGORY_KEYS.items():
        missing = [key for key in keys if key not in exact]
        if missing:
            missing_by_category[category] = missing

    assert not missing_by_category, f"Missing required keys by category: {missing_by_category}"
    assert len(exact) >= 350


@pytest.mark.parametrize("sample_key", ["Settings", "Terminal Command Auto Execution", "Stop"])
def test_representative_exact_keys_have_non_empty_japanese_values(sample_key: str) -> None:
    data = _load_dict_strict()
    exact = data["exact"]
    assert isinstance(exact, dict)
    translated = exact[sample_key]
    assert isinstance(translated, str)
    assert JAPANESE_CHAR_RE.search(translated)


def test_js_runtime_create_translator_with_real_dict() -> None:
    assert PRELOAD_RUNTIME_PATH.is_file()
    node_script = r"""
const fs = require("node:fs");
const assert = require("node:assert/strict");

const runtimePath = process.argv[1];
const dictPath = process.argv[2];

const dict = JSON.parse(fs.readFileSync(dictPath, "utf8"));

for (const entry of dict.patterns) {
  assert.doesNotThrow(() => new RegExp(entry.regex), `Invalid JS RegExp for ${entry.id}`);
}

globalThis.__AGY_SETTINGS_JA_NO_AUTO_INIT__ = true;
globalThis.__AGY_SETTINGS_JA_TEST_EXPORTS__ = {};
require(runtimePath);

const api = globalThis.__AGY_SETTINGS_JA_TEST_EXPORTS__.preloadRuntime;
assert.ok(api && typeof api.createTranslator === "function");

const translator = api.createTranslator(dict);

const cases = [
  ["Settings", "設定"],
  ["  Your Plan: ", "  現在のプラン: "],
  ["Your Plan: Pro", "現在のプラン: Pro"],
  ["Available AI Credits: 1,200", "利用可能な AI クレジット: 1,200"],
  ["Project ID: my-gcp-123", "プロジェクト ID: my-gcp-123"],
  ["Send feedback as user@example.com", "送信元アカウント: user@example.com"],
  [
    "Low contrast ratio (2.1:1). Text may be hard to read.",
    "コントラスト比が低すぎます (2.1:1)。文字が読みにくくなる可能性があります。",
  ],
  ["Manage Antigravity app settings.", "Antigravity のアプリ設定を管理します。"],
  ["Manage CustomApp app settings.", "CustomApp のアプリ設定を管理します。"],
  [
    "Turbo mode needs the terminal sandbox, which isn't available on this host.",
    "Turbo mode にはターミナルサンドボックスが必要ですが、このホストでは利用できません。",
  ],
  [
    "Always Proceed and Auto need the terminal sandbox, which isn't available on this host.",
    "Always Proceed and Auto にはターミナルサンドボックスが必要ですが、" +
      "このホストでは利用できません。",
  ],
  ["Delete Project", "プロジェクトを削除"],
  ["Delete Workspace", "ワークスペースを削除"],
  [
    "Are you sure you want to delete the workspace demo?",
    "本当にこのワークスペース demo? を削除しますか？",
  ],
  [
    "Are you sure you want to delete the project alpha?",
    "本当にこのプロジェクト alpha? を削除しますか？",
  ],
  ["example:\nsource ~/.jetski_shell_setup", "例:\nsource ~/.jetski_shell_setup"],
  ["example: source ~/.jetski_shell_setup", "例:\nsource ~/.jetski_shell_setup"],
  ["https://example.com/path", null],
  ["C:\\Users\\test\\file.txt", null],
  ["Random chat message that is not in dict", null],
  ["Knowledge Work", "ナレッジワーク"],
  [
    "Simplified interface for research, writing, and everyday tasks.",
    "リサーチ、執筆、日常業務向けのシンプルなインターフェースです。",
  ],
  ["Software Engineering", "ソフトウェアエンジニアリング"],
  [
    "Full interface for coding, developer tools, and managing agents.",
    "コーディング、開発者ツール、エージェント管理向けのフル機能インターフェースです。",
  ],
  ["Input Box", "入力ボックス"],
  ["Enter to send", "Enter キーで送信"],
  ["Browser JavaScript execution policy", "ブラウザの JavaScript 実行ポリシー"],
  ["  Your plan: ", "  現在のプラン: "],
  ["Your plan: Pro", "現在のプラン: Pro"],
  ["Available AI credits: 500", "利用可能な AI クレジット: 500"],
  ["Delete project", "プロジェクトを削除"],
  ["Delete workspace", "ワークスペースを削除"],
  [
    "Controls whether terminal commands require your approval before running.\n\n" +
      "Note: A change to this setting will only apply to new messages sent to the agent. " +
      "In-progress responses will use the previous setting value.",
    "ターミナルコマンドを実行する前に承認を求めるかどうかを制御します。\n\n" +
      "注: この設定の変更は、エージェントへ新たに送信されたメッセージにのみ適用されます。" +
      "処理中の応答には以前の設定値が使用されます。",
  ],
  ["Enter Sends immediately", "Enter: 即座に送信します"],
  ["Ctrl+Enter Queues after the turn", "Ctrl+Enter: 現在のターン後にキュー送信します"],
  [
    "Enter On empty prompt, sends next in queue",
    "Enter: 入力欄が空のときはキュー内の次のメッセージを送信します",
  ],
  ["Always Proceed (disabled by admin)", "常に自動実行（管理者により無効）"],
  ["Version 2.35.2", "バージョン 2.35.2"],
  ["Exited with code 1.", "終了コード 1 で終了しました。"],
  ["3 cookies", "3 件の Cookie"],
  ["Deleted cookies for example.com", "example.com の Cookie を削除しました"],
  ["Delete cookies for example.com", "example.com の Cookie を削除"],
  ["Edit project name", "プロジェクト名を編集"],
  ["2 active conversations", "2 件のアクティブな会話"],
  ["5 archived conversations", "5 件のアーカイブ済み会話"],
  [
    "Manage project resources, agent settings, and permissions.",
    "プロジェクトのリソース、エージェント設定、および権限を管理します。",
  ],
  ["Manage workspace folders and settings.", "ワークスペースのフォルダと設定を管理します。"],
  [
    "Agent settings and permissions for conversations outside of projects.",
    "プロジェクト外の会話に対するエージェント設定と権限です。",
  ],
  [
    "Settings for conversations outside of workspaces.",
    "ワークスペース外の会話に対する設定です。",
  ],
  ["Choose Antigravity's Voice", "Antigravity の音声を選択"],
  ['No matching languages for "xyz"', "「xyz」に一致する言語がありません"],
  ["Search settings", "設定を検索"],
  ["Settings search results", "設定の検索結果"],
  ["No settings match voice", "voice に一致する設定がありません"],
  ["3 results", "3 件の結果"],
  ["1 result", "1 件の結果"],
  ["Add Environment Variable", "環境変数を追加"],
  ["Replace environment variable: API_KEY", "環境変数を置き換え: API_KEY"],
  ["Add network secret: Prod API", "ネットワークシークレットを追加: Prod API"],
  ["Configure API_KEY", "API_KEY を設定"],
  ["Delete API_KEY", "API_KEY を削除"],
  ["GitHub Personal Access Token", "GitHub Personal Access Token（個人用アクセストークン）"],
  ["(empty)", "（空）"],
  [
    'Environment variable "PATH" is reserved by the system and cannot be used. ' +
      "Choose a different key.",
    '環境変数 "PATH" はシステムで予約されているため使用できません。別のキーを指定してください。',
  ],
  [
    'Environment variable "FOO" is already used by "Bar" in this scope. ' +
      "Choose a different key or replace the existing credential.",
    '環境変数 "FOO" はこのスコープ内の "Bar" によって既に使用されています。' +
      "別のキーまたは名前を指定するか、既存の認証情報を置き換えてください。",
  ],
  ["API Keys", "API キー"],
  ["Gemini API Key", "Gemini API キー"],
  [
    "Changes take effect after restarting Antigravity.",
    "変更は Antigravity の再起動後に有効になります。",
  ],
  [
    "Saved Gemini API key ending in 1234",
    "末尾が 1234 の保存済み Gemini API キー",
  ],
  ["Banked Resets", "バンク済みリセット"],
  ["3 available", "3 件利用可能"],
  ["2 left", "残り 2 件"],
  [" · Expires Dec 31 (5d left)", " · 有効期限: Dec 31（残り 5 日）"],
  ["Approved Sites", "許可されたサイト"],
  ["Browser File Downloads", "ブラウザのファイルダウンロード"],
  ["Computer use: app permissions", "コンピューター操作: アプリ権限"],
  ["Permission for Terminal", "Terminal の権限"],
  ["Last used 2026/12/04 10:00:00", "最終使用: 2026/12/04 10:00:00"],
  [
    "Terminal couldn't save this change. Try again.",
    "Terminal でこの変更を保存できませんでした。もう一度お試しください。",
  ],
  ["Hide name and email", "名前とメールアドレスを非表示"],
  ["Seasonal touches", "季節の演出"],
  ["Add Skill", "スキルを追加"],
  ["Upload all local (4)", "ローカルをすべてアップロード (4)"],
  ["Uploading my-skill...", "my-skill をアップロード中..."],
  ["3 cookies for example.com", "example.com の Cookie 3 件"],
  ["Instructions and tools", "指示とツール"],
  ["Same conversation each run", "毎回同じ会話を使用"],
  [
    "Electron (Gemini App, Browser Enabled)",
    "Electron（Gemini アプリ、ブラウザ有効）",
  ],
  [
    "Send after the current tool call.",
    "現在のツール呼び出しの後に送信します。",
  ],
  ["Computer Use", "コンピューター操作"],
  ["No saved app permissions.", "保存されたアプリ権限はありません。"],
  [
    "Terminal couldn't save this choice. Choose an option below instead.",
    "Terminal でこの選択を保存できませんでした。" +
      "代わりに下のオプションを選択してください。",
  ],
  ["Agent emotes", "エージェントエモート"],
  ["Dictation", "音声入力"],
  ["Model Selection", "モデル選択"],
  ["Guided model selection", "ガイド付きモデル選択"],
  ["Other plan options", "その他のプランオプション"],
  ["Gemini Enterprise", "Gemini Enterprise（エンタープライズ）"],
  ["Gemini platform API", "Gemini プラットフォーム API"],
  [
    "Permanently delete your cloud conversations, projects, scheduled tasks, " +
      "connected plugins and settings. Data in the desktop app and your " +
      "Google account are not affected.",
    "cloud の会話、プロジェクト、スケジュールされたタスク、接続済みプラグイン、" +
      "および設定を完全に削除します。デスクトップアプリ内のデータおよび " +
      "Google アカウントには影響しません。",
  ],
  [
    "This deletes 3 call recordings (1.5 MB) from your machine. " +
      "You can't undo this.",
    "これにより、お使いのマシンから 3 件の通話録音（1.5 MB）が削除されます。" +
      "この操作は取り消せません。",
  ],
  ["Always allow", "常に許可"],
  [
    "Recording shortcut for Send Message. Press keys to bind, " +
      "Enter to save, Escape to cancel.",
    "Send Message のショートカットを記録中。キーを押して割り当て、" +
      "Enter で保存、Escape でキャンセルします。",
  ],
  ["Search settings...", "設定を検索..."],
  ["Type to search settings", "入力して設定を検索"],
  ["Build with Google Plugins", "Build with Google プラグイン"],
  [
    "There are currently no Build with Google plugins available.",
    "現在、利用可能な Build with Google プラグインはありません。",
  ],
  ["Filter skills and rules: git", "スキルとルールを絞り込み: git"],
  ["Add MCP server", "MCP サーバーを追加"],
  ["Your MCP servers", "お使いの MCP サーバー"],
  ["Reconnect GitHub", "GitHub に再接続"],
  ["Sign in to Google Drive", "Google Drive にサインイン"],
  ["Authorization code for Google Drive", "Google Drive の認証コード"],
  ["Label for work", "work のラベル"],
  ["Click to Open Docs", "クリックしてドキュメントを開く"],
  [
    "Changes take effect after relaunching Antigravity.",
    "変更は Antigravity の再起動後に有効になります。",
  ],
  ["Relaunch", "再起動"],
  ["Relaunching...", "再起動中..."],
  [
    "Failed to relaunch Antigravity. Please relaunch manually.",
    "Antigravity の再起動に失敗しました。手動で再起動してください。",
  ],
  ["Banked resets vault", "バンク済みリセット保管庫"],
  ["available", "利用可能"],
  ["3 banked resets", "3 回のバンク済みリセット"],
  [
    "Gemini limits · Expires Dec 31 (5d left)",
    "Gemini limits · 有効期限: Dec 31（残り 5 日）",
  ],
  [
    "Redeemed 1 banked reset! Gemini Daily is back to 100%.",
    "1 banked reset を使用しました！Gemini Daily が 100% に復元されました。",
  ],
  [", expires Dec 31", "（有効期限: Dec 31）"],
  [
    "Plugins are disabled by your organization. Built-in plugins remain active.",
    "プラグインは組織によって無効化されています。組み込みプラグインは引き続き有効です。",
  ],
  ["Add MCP Server", "MCP サーバーを追加"],
  ["Import from Chrome", "Chrome からインポート"],
  ["No sites match \u201cexample\u201d.", "「example」に一致するサイトはありません。"],
  ["Update cookies for example.com", "example.com の Cookie を更新"],
  ["Import cookies for example.com", "example.com の Cookie をインポート"],
  [
    "No cookies found for example.com in Chrome.",
    "example.com の Cookie が Chrome で見つかりませんでした。",
  ],
  [
    "Couldn't delete cookies for example.com. Try again.",
    "example.com の Cookie を削除できませんでした。もう一度お試しください。",
  ],
  [
    "Couldn't import cookies for example.com. Try again.",
    "example.com の Cookie をインポートできませんでした。もう一度お試しください。",
  ],
  [
    "Imported 5 cookies for example.com from Default.",
    "Default から example.com の Cookie を 5 件インポートしました。",
  ],
  [
    "Imported 4 cookies for 2 sites; couldn't import foo.com.",
    "2 サイトの Cookie を 4 件インポートしました（foo.com はインポートできませんでした）。",
  ],
  ['No MCP servers found for "git"', "「git」に一致する MCP サーバーが見つかりません"],
];

for (const [input, expected] of cases) {
  assert.strictEqual(translator.translateText(input), expected, `Mismatch for ${input}`);
}

// Verify pattern execution even when overlapping exact entries are removed.
const patternOnlyDict = {
  exact: {
    Project: dict.exact.Project,
    Workspace: dict.exact.Workspace,
    project: dict.exact.project,
    workspace: dict.exact.workspace,
    resources: dict.exact.resources,
    folders: dict.exact.folders,
    projects: dict.exact.projects,
    workspaces: dict.exact.workspaces,
    "environment variable": dict.exact["environment variable"],
    "network secret": dict.exact["network secret"],
  },
  patterns: dict.patterns,
};
const patternTranslator = api.createTranslator(patternOnlyDict);
assert.strictEqual(patternTranslator.translateText("Delete Project"), "プロジェクトを削除");
assert.strictEqual(patternTranslator.translateText("Delete Workspace"), "ワークスペースを削除");
assert.strictEqual(patternTranslator.translateText("Delete project"), "プロジェクトを削除");
assert.strictEqual(patternTranslator.translateText("Delete workspace"), "ワークスペースを削除");
assert.strictEqual(patternTranslator.translateText("Your plan: Pro"), "現在のプラン: Pro");
assert.strictEqual(
  patternTranslator.translateText("Available AI credits: 42"),
  "利用可能な AI クレジット: 42"
);
assert.strictEqual(
  patternTranslator.translateText("Manage project resources, agent settings, and permissions."),
  "プロジェクトのリソース、エージェント設定、および権限を管理します。"
);
assert.strictEqual(
  patternTranslator.translateText("Manage Antigravity app settings."),
  "Antigravity のアプリ設定を管理します。"
);
assert.strictEqual(patternTranslator.translateText("3 results"), "3 件の結果");
assert.strictEqual(
  patternTranslator.translateText("Add network secret: Prod API"),
  "ネットワークシークレットを追加: Prod API"
);
assert.strictEqual(
  patternTranslator.translateText("Saved Gemini API key ending in 9999"),
  "末尾が 9999 の保存済み Gemini API キー"
);
assert.strictEqual(
  patternTranslator.translateText("3 cookies for example.com"),
  "example.com の Cookie 3 件"
);
assert.strictEqual(
  patternTranslator.translateText(
    "Configure global network secrets for your cloud environments."
  ),
  "cloud 環境向けのグローバルネットワークシークレットを設定します。"
);
assert.strictEqual(
  patternTranslator.translateText(
    "Terminal couldn't save this choice. Choose an option below instead."
  ),
  "Terminal でこの選択を保存できませんでした。" +
    "代わりに下のオプションを選択してください。"
);
assert.strictEqual(
  patternTranslator.translateText(
    "Permanently delete your cloud conversations, projects, scheduled tasks, " +
      "connected plugins and settings. Data in the desktop app and your " +
      "Google account are not affected."
  ),
  "cloud の会話、プロジェクト、スケジュールされたタスク、接続済みプラグイン、" +
    "および設定を完全に削除します。デスクトップアプリ内のデータおよび " +
    "Google アカウントには影響しません。"
);
assert.strictEqual(
  patternTranslator.translateText(
    "This deletes 1 call recording (0.2 MB) from your machine. " +
      "You can't undo this."
  ),
  "これにより、お使いのマシンから 1 件の通話録音（0.2 MB）が削除されます。" +
    "この操作は取り消せません。"
);
assert.strictEqual(
  patternTranslator.translateText(
    "Recording shortcut for Send Message. Press keys to bind, " +
      "Enter to save, Escape to cancel."
  ),
  "Send Message のショートカットを記録中。キーを押して割り当て、" +
    "Enter で保存、Escape でキャンセルします。"
);
assert.strictEqual(
  patternTranslator.translateText("Build with Google Plugins"),
  "Build with Google プラグイン"
);
assert.strictEqual(
  patternTranslator.translateText(
    "There are currently no Build with Google plugins available."
  ),
  "現在、利用可能な Build with Google プラグインはありません。"
);
assert.strictEqual(
  patternTranslator.translateText("Filter skills and rules: git"),
  "スキルとルールを絞り込み: git"
);
assert.strictEqual(
  patternTranslator.translateText("Reconnect GitHub"),
  "GitHub に再接続"
);
assert.strictEqual(
  patternTranslator.translateText("Sign in to Google Drive"),
  "Google Drive にサインイン"
);
assert.strictEqual(
  patternTranslator.translateText("Authorization code for Google Drive"),
  "Google Drive の認証コード"
);
assert.strictEqual(
  patternTranslator.translateText("Label for work"),
  "work のラベル"
);
assert.strictEqual(
  patternTranslator.translateText("Changes take effect after relaunching Antigravity."),
  "変更は Antigravity の再起動後に有効になります。"
);
assert.strictEqual(
  patternTranslator.translateText("Failed to relaunch Antigravity. Please relaunch manually."),
  "Antigravity の再起動に失敗しました。手動で再起動してください。"
);
assert.strictEqual(
  patternTranslator.translateText("3 banked resets"),
  "3 回のバンク済みリセット"
);
assert.strictEqual(
  patternTranslator.translateText(" · Expires Dec 31 (5d left)"),
  " · 有効期限: Dec 31（残り 5 日）"
);
assert.strictEqual(
  patternTranslator.translateText("Gemini limits · Expires Dec 31 (5d left)"),
  "Gemini limits · 有効期限: Dec 31（残り 5 日）"
);
assert.strictEqual(
  patternTranslator.translateText("Redeemed 1 banked reset! Gemini Daily is back to 100%."),
  "1 banked reset を使用しました！Gemini Daily が 100% に復元されました。"
);
assert.strictEqual(
  patternTranslator.translateText(", expires Dec 31"),
  "（有効期限: Dec 31）"
);
assert.strictEqual(
  patternTranslator.translateText("No sites match \u201cexample\u201d."),
  "「example」に一致するサイトはありません。"
);
assert.strictEqual(
  patternTranslator.translateText("Update cookies for example.com"),
  "example.com の Cookie を更新"
);
assert.strictEqual(
  patternTranslator.translateText("Import cookies for example.com"),
  "example.com の Cookie をインポート"
);
assert.strictEqual(
  patternTranslator.translateText("No cookies found for example.com in Chrome."),
  "example.com の Cookie が Chrome で見つかりませんでした。"
);
assert.strictEqual(
  patternTranslator.translateText("Couldn't delete cookies for example.com. Try again."),
  "example.com の Cookie を削除できませんでした。もう一度お試しください。"
);
assert.strictEqual(
  patternTranslator.translateText("Couldn't import cookies for example.com. Try again."),
  "example.com の Cookie をインポートできませんでした。もう一度お試しください。"
);
assert.strictEqual(
  patternTranslator.translateText("Imported 5 cookies for example.com from Default."),
  "Default から example.com の Cookie を 5 件インポートしました。"
);
assert.strictEqual(
  patternTranslator.translateText("Imported 4 cookies for 2 sites; couldn't import foo.com."),
  "2 サイトの Cookie を 4 件インポートしました（foo.com はインポートできませんでした）。"
);
assert.strictEqual(
  patternTranslator.translateText('No MCP servers found for "git"'),
  "「git」に一致する MCP サーバーが見つかりません"
);
"""
    proc = subprocess.run(
        ["node", "-e", node_script, str(PRELOAD_RUNTIME_PATH), str(DICT_PATH)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert proc.returncode == 0, (
        f"Node check failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    )
