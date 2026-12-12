# 辞書の更新と開発手順

## 開発環境と前提条件

Windows 10/11 と Python 3.12 以上を使用します。本体は Python の標準ライブラリで動作します。開発時は Python テストに `pytest`、静的解析に `ruff` と `mypy`、JavaScript の検証に Node.js を用意してください。以下のコマンドは配布フォルダをカレントディレクトリとして PowerShell で実行します。

## 辞書更新ワークフロー（Antigravity アップデート時）

1. **新版と比較する。** アップデート後、同梱の 2.40.0 ベースラインとの差分を表示し、新版の抽出レポートと翻訳テンプレートを保存します。

   ```powershell
   .\agy-ja.bat extract --baseline dict\baseline-v2.40.0.json --emit-template template.json --output report-new.json
   ```

   `--output` と `--emit-template` には別々のファイルを指定してください。どちらにも翻訳辞書と同じパスは指定できません。

2. **訳語を記入する。** `template.json` の `exact` にある未翻訳候補を Settings 画面の文脈と照合し、英語キーに対応する値に日本語訳を記入します。

3. **マージを確認して反映する。** 最初のコマンドはドライランです。追加・スキップ・競合の内容を確認し、反映時は `<新版>` と `<新辞書版>` を実際のバージョンに置き換えてください。

   ```powershell
   .\agy-ja.bat merge-dict --template template.json
   .\agy-ja.bat merge-dict --template template.json --apply --target-app-version "<新版>" --dict-version "<新辞書版>"
   ```

4. **辞書を検証する。** マージ後の辞書を検証します。

   ```powershell
   .\agy-ja.bat validate-dict
   ```

5. **次回比較用のベースラインを用意する。** 新しいベースラインを同梱する場合は、更新した辞書で再度抽出したレポートを `dict\baseline-v<新版>.json` として保存します。配布用コピーの次の3フィールドを置き換え、ファイル全体に個人ユーザー名やローカル絶対パスが残っていないことを確認してください。

   | フィールド | 配布時の値 |
   | --- | --- |
   | `ls_exe_path` | `""` |
   | `dict_path` | `"dict/settings-ja.json"` |
   | `resolved_dict_path` | `"dict/settings-ja.json"` |

## 翻訳辞書 (dict/settings-ja.json) の編集ルール・制約

- UTF-8（BOM なし）で保存し、トップレベルの `meta`、`exact`、`patterns` の構造を維持してください。
- `exact` のキーには翻訳対象の UI 文字列を使います。URL、ファイルパス、コード識別子、数値だけのキーは追加しないでください。
- `patterns` の正規表現は Python の `re` と JavaScript の `RegExp` の両方で有効なものを使用します。置換文字列の `$1`〜`$9` はキャプチャグループの数と順序に合わせてください。

## コード・テスト変更時の規約

- 実機の `app.asar` と `language_server.exe` は `agy_ja.locator` でテスト実行時に解決し、読み取り専用で参照します。書き換えや復元を検証する場合は `tmp_path` にコピーし、コピーだけを操作してください。
- 実機が未インストールの環境では、該当するテストだけを `pytest.skip` でスキップしてください。
- コード、テスト、ドキュメント、スナップショットには個人ユーザー名や開発環境のローカル絶対パスを含めないでください。

## 必須検証コマンド

```powershell
$env:PYTHONDONTWRITEBYTECODE = "1"
python -B -m pytest -p no:cacheprovider -v
python -B -m ruff check --no-cache src tests
python -B -m mypy --cache-dir "$env:TEMP\agy-ja-mypy-cache" src
node --check runtime/main_hook.js
node --check runtime/preload_runtime.js
node --test tests/test_main_hook.mjs tests/test_preload_runtime.mjs
.\agy-ja.bat validate-dict
```
