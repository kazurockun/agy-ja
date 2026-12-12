# Antigravity 2.0 Settings 日本語化ツール (`agy-ja`)

## 概要

Antigravity 2.0（検証済みバージョン: `2.40.0`）の **Settings 画面専用** 日本語化パッチツールです。  
`app.asar` 置換パッチ方式（メインプロセス IPC フック + サンドボックス対応 preload 分離ワールドの DOM 翻訳ランタイム + 外部 JSON 辞書）を採用しており、**Python 3.12 標準ライブラリのみ**で動作するため追加パッケージのインストールは不要です。

- **翻訳対象**: Settings モーダル内の各設定画面および Settings 開表示中のメニュー・ダイアログ・ツールチップ等（辞書 `dict\settings-ja.json`: `exact` 1,350 件 / `patterns` 81 件）
- **対象外**: チャット本文、コード表示・入力欄、Electron ネイティブメニュー / トレイメニュー

---

## 注意事項・免責事項

本ツールは Antigravity の開発元とは無関係の**非公式ツール**です。現状有姿（as-is）で提供します。利用により生じた不具合やデータ損失などについて保証はありません。自己責任でご利用ください。

パッチ適用時は `app.asar` を書き換えます。システムトレイの Antigravity アイコンを右クリックし、`Quit` で完全終了してから実行してください。適用後に問題が起きた場合は、同様に完全終了してから `.\agy-ja.bat restore` を実行すると、オリジナルバックアップ `app.asar.agy-ja.orig.bak` から復元できます。

---

## 使い方（クイックスタート）

### 0. 動作環境と導入手順

Windows 10/11、Python 3.12 以上、Antigravity 2.0 が必要です。通常の利用に追加の Python パッケージは不要です。

配布フォルダを任意のローカルディレクトリ（例 `C:\tools\agy-ja`）に配置し、その中で `agy-ja.bat` を開くか、以下の CLI コマンドを実行します。パッチ適用後に配布フォルダを移動した場合は、Antigravity を完全終了し、新しいフォルダから `.\agy-ja.bat apply` を再実行して辞書の参照先を更新してください。

### 1. Antigravity を完全終了する

`app.asar` の書き換えや復元を行う前に、Antigravity を完全に終了してください。  
ウィンドウ右上の `×` で閉じただけではバックグラウンドに常駐する場合があるため、**システムトレイの Antigravity アイコンを右クリック → `Quit`** で終了します。

### 2. ランチャーまたは CLI を実行する

#### 方法 A: `agy-ja.bat` をダブルクリック（対話メニュー）

`agy-ja.bat` をダブルクリックすると、以下のメニューが表示されます。

- `1`: 状態確認 (`status`)
- `2`: 日本語化パッチを適用 (`apply`)
- `3`: オリジナルへ復元 (`restore`)
- `4`: 翻訳辞書の構文チェック (`validate-dict`)
- `5`: 更新差分を確認 (`extract`)
- `0`: 終了

#### 方法 B: PowerShell / CMD から CLI 実行（引数パススルー）

`agy-ja` フォルダで実行します（インストール先は `%LOCALAPPDATA%\Programs\antigravity\resources\app.asar` から自動検出され、別パスは `--asar PATH` で指定できます）。

```powershell
# 適用状態・バックアップ整合性・プロセス状態を確認
.\agy-ja.bat status

# 日本語化パッチを適用（事前確認のみ行う場合は --dry-run を付与）
.\agy-ja.bat apply

# オリジナルバックアップから復元
.\agy-ja.bat restore

# 翻訳辞書の構文・正規表現チェック
.\agy-ja.bat validate-dict

# language_server.exe から UI 文字列を抽出し辞書との差分を確認
.\agy-ja.bat extract

# 翻訳済みテンプレートを辞書へ安全に追加マージ（既定ドライラン、--apply で反映）
.\agy-ja.bat merge-dict --template template.json
```

Python モジュールとして直接呼び出す場合は `PYTHONPATH` に `src` を指定して実行します。

```powershell
# PowerShell の例
$env:PYTHONPATH = "src"
python -m agy_ja status
python -m agy_ja apply
python -m agy_ja restore
```

```text
# 汎用表記例: PYTHONPATH=src python -m agy_ja <status|apply|restore|extract|validate-dict|merge-dict>
```

#### 終了コード

| 終了コード | 内容 |
| :---: | :--- |
| `0` | 正常完了 |
| `1` | エラー（指定パス不在、辞書検証失敗、ASAR 破損、バックアップ不在 等） |
| `2` | `Antigravity.exe` 稼働中またはファイルロック（トレイから `Quit` 後に再実行） |

---

## 翻訳辞書の編集方法

1. `dict\settings-ja.json`（UTF-8 / BOM なし）をエディタで編集・保存します。
   - `exact`: 英語 UI 文字列と日本語訳の完全一致マップ
   - `patterns`: `$1`〜`$9` 置換や `translateGroups` に対応した正規表現パターン配列
2. **編集した訳語は `app.asar` を再パックしなくても、次回 Antigravity 起動・新規ウィンドウ生成・リロード時に自動反映されます。**
3. 編集後は必ず検証コマンドで JSON 構文と正規表現エラーがないか確認してください。

```powershell
.\agy-ja.bat validate-dict
```

### 辞書の解決優先順位

ランタイム（メインプロセスフック）は以下の順序で辞書 JSON を探索し、有効なファイルを読み込みます（`status` コマンドで現在の解決先を確認できます）。

1. 環境変数 `ANTIGRAVITY_SETTINGS_JA_DICT`
2. `apply` 時に埋め込んだ一次辞書パス（既定: `<リポジトリ>\dict\settings-ja.json`）
3. フォールバック辞書（`<resources>\antigravity-settings-ja\settings-ja.json`、`apply` 時に自動コピー配置）

---

## Antigravity 自動アップデート後の対応

- Antigravity の公式アップデートで `app.asar` が新版に置き換わった場合でも、Antigravity を完全終了（システムトレイ右クリック → `Quit`）してから再度 `.\agy-ja.bat apply` を実行するだけで、新しい原本から自動的に `app.asar.agy-ja.orig.bak` が更新され、パッチが再適用されます。
- 新バージョンで追加・変更された未翻訳テキストや廃止候補を確認したい場合は、`extract` コマンドで `<resources>\bin\language_server.exe` と現行辞書の差分を確認できます（`--output report.json` で JSON 保存、`--limit N` で表示件数調整が可能）。
- 更新前後に `extract` と `merge-dict` を組み合わせて、既存の訳語を上書きせずに辞書を安全に更新できます。
  1. **ベースライン保存**: アップデート前または現在の状態で `extract --output report-prev.json` を実行し、抽出レポートを保存します。2.40.0 を基準にする場合は、同梱の `dict\baseline-v2.40.0.json` をそのまま使えます。
  2. **差分確認・テンプレート生成**: アップデート後に `extract --baseline report-prev.json --emit-template template.json` を実行すると、前版との増減差分を確認しつつ未翻訳候補のテンプレート JSON を出力できます（`--output report-new.json` で新版レポートも保存可能）。
  3. **テンプレート編集**: 出力されたテンプレート JSON の未翻訳項目に訳語を追記します。
  4. **安全マージ**: `merge-dict --template template.json`（既定はドライランで変更を書き込みません）で追加・スキップ・競合件数を確認し、`--apply` を付けて辞書へ反映します（必要に応じて `--dict`、`--target-app-version`、`--dict-version` を指定可能）。

```powershell
# 現行の抽出レポートを保存
.\agy-ja.bat extract --output report-prev.json

# 前版レポートとの差分確認と未翻訳テンプレート出力
.\agy-ja.bat extract --baseline report-prev.json --emit-template template.json --output report-new.json

# 同梱の 2.40.0 を比較元にする場合
.\agy-ja.bat extract --baseline dict\baseline-v2.40.0.json --emit-template template.json --output report-new.json

# 翻訳済みテンプレートをドライランで確認
.\agy-ja.bat merge-dict --template template.json

# 問題なければ辞書へ反映（必要に応じて --target-app-version / --dict-version を指定）
.\agy-ja.bat merge-dict --template template.json --apply
```

---

## バックアップと安全設計

- **原本バックアップ保護 (`app.asar.agy-ja.orig.bak`)**:
  - 初回適用時に未パッチの `app.asar` を `app.asar.agy-ja.orig.bak` として保存します。
  - すでにパッチ済みの状態から再 `apply` しても `.orig.bak` は絶対に上書きせず、未パッチ検証済みの `.orig.bak` を入力として冪等に再注入します（未パッチの新版 `app.asar` が配置された場合のみ公式アップデートと判定して `.orig.bak` を更新します）。
  - `restore` は `.orig.bak` を保持したまま、原本と SHA-256 が 1 バイトの差もなく一致する状態へ復元します。
- **整合性検証と原子置換**:
  - `app.asar.agy-ja.meta.json` で適用状態・バージョン・SHA-256 を管理しつつ、`status` 実行時は `app.asar` 内の実マーカーと `.orig.bak` 実体も直接検証します。
  - `app.asar.unpacked`（`chrome-devtools-mcp` 等）や `executable` 属性、4MiB ブロック単位の SHA-256 `integrity` を完全保持したまま書き出し・自己検証し、`*.tmp` 経由の `os.replace()` で原子置換します。
- **誤翻訳防止と DOM 安全性**:
  - 翻訳スコープを Settings モーダル（`.settings-modal-container` 等）および Settings 開表示中のみポータル要素に限定し、Settings 閉鎖中は即座に処理をスキップします。
  - チャット本文、コード領域（`<code>`, `<pre>`, `<textarea>` 子テキスト, `.monaco-editor`, `.prism-code`, `[data-code-preview]` 等）、`input.value`、`contenteditable`、URL・ファイルパス、`[data-agy-no-translate="true"]` 要素は翻訳しません。
  - React 仮想 DOM と競合しない `TextNode.nodeValue` の in-place 更新と限定属性（`placeholder` / `aria-label` / `title`、モーダル自身の `aria-label` は除外）のみを行い、`WeakMap` で無限ループを抑止しつつ再レンダリングへ追従します。

---

## 開発・テスト実行コマンド一覧

`agy-ja` ディレクトリをカレントとして以下を実行します。

```powershell
python -m pytest -v
python -m ruff check src tests
python -m mypy src
node --check runtime/main_hook.js
node --check runtime/preload_runtime.js
node --test tests/test_main_hook.mjs tests/test_preload_runtime.mjs
```

辞書更新の詳しい手順と開発規約は [CONTRIBUTING.md](CONTRIBUTING.md) を参照してください。

---

## ライセンス

本プロジェクトは [MIT License](LICENSE) の下で公開されています。
