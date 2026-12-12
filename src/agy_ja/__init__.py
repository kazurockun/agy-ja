"""Antigravity 2.0 Settings 日本語化パッチパッケージの共通定数定義。"""

from typing import Final

PATCH_VERSION: Final[str] = "1.0.0"

MAIN_MARKER_START: Final[str] = "/* === ANTIGRAVITY-SETTINGS-JA:MAIN:START === */"
MAIN_MARKER_END: Final[str] = "/* === ANTIGRAVITY-SETTINGS-JA:MAIN:END === */"
PRELOAD_MARKER_START: Final[str] = "/* === ANTIGRAVITY-SETTINGS-JA:PRELOAD:START === */"
PRELOAD_MARKER_END: Final[str] = "/* === ANTIGRAVITY-SETTINGS-JA:PRELOAD:END === */"

IPC_GET_DICT_CHANNEL: Final[str] = "agy-settings-ja:get-dict-sync"
DICT_ENV_VAR: Final[str] = "ANTIGRAVITY_SETTINGS_JA_DICT"

BACKUP_SUFFIX: Final[str] = ".agy-ja.orig.bak"
META_SUFFIX: Final[str] = ".agy-ja.meta.json"
FALLBACK_DICT_RELPATH: Final[tuple[str, str]] = ("antigravity-settings-ja", "settings-ja.json")

__all__: Final[tuple[str, ...]] = (
    "PATCH_VERSION",
    "MAIN_MARKER_START",
    "MAIN_MARKER_END",
    "PRELOAD_MARKER_START",
    "PRELOAD_MARKER_END",
    "IPC_GET_DICT_CHANNEL",
    "DICT_ENV_VAR",
    "BACKUP_SUFFIX",
    "META_SUFFIX",
    "FALLBACK_DICT_RELPATH",
)
