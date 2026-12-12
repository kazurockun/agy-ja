@echo off
setlocal EnableExtensions
chcp 65001 >nul
set "PYTHONUTF8=1"
set "PYTHONPATH=%~dp0src"

where python >nul 2>&1
if errorlevel 1 goto :exit_error

if not "%~1"=="" goto :run_cli

set "EMPTY_COUNT=0"
setlocal EnableDelayedExpansion
:menu
echo.
echo ====================================================
echo   Antigravity 2.0 Settings 日本語化ツール
echo ====================================================
echo   1. 状態確認 (status)
echo   2. 日本語化パッチを適用 (apply)
echo   3. オリジナルへ復元 (restore)
echo   4. 翻訳辞書の構文チェック (validate-dict)
echo   5. 更新差分を確認 (extract)
echo   0. 終了
echo ====================================================
set "CHOICE="
set /p "CHOICE=番号を入力してください (0-5): "
if "!CHOICE!"=="" (
    set /a EMPTY_COUNT+=1
    if !EMPTY_COUNT! GEQ 3 exit /b 0
    echo.
    echo 番号が入力されていません。0 から 5 の番号を入力してください。
    goto :menu
)
set "EMPTY_COUNT=0"
if "!CHOICE!"=="0" exit /b 0
if "!CHOICE!"=="1" (
    call :run_cmd status
    goto :menu
)
if "!CHOICE!"=="2" (
    call :run_cmd apply
    goto :menu
)
if "!CHOICE!"=="3" (
    call :run_cmd restore
    goto :menu
)
if "!CHOICE!"=="4" (
    call :run_cmd validate-dict
    goto :menu
)
if "!CHOICE!"=="5" (
    call :run_cmd extract
    goto :menu
)
echo.
echo 無効な選択です。0 から 5 の番号を入力してください。
goto :menu

:run_cli
python -m agy_ja %*
exit /b %ERRORLEVEL%

:run_cmd
echo.
python -m agy_ja %*
set "CMD_EXIT=%ERRORLEVEL%"
if not "%CMD_EXIT%"=="0" echo [終了コード: %CMD_EXIT%]
echo.
pause
exit /b %CMD_EXIT%

:exit_error
echo [エラー] Python が見つかりません。Python 3.12 以上をインストールし、PATH に追加してください。 >&2
exit /b 1
