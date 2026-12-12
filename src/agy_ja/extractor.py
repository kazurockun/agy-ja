"""language_server.exe 埋め込みフロントエンド ZIP の抽出と辞書カバレッジ解析."""

import hashlib
import io
import json
import re
import struct
import zipfile
import zlib
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Final

from agy_ja.patcher import DictValidationError, load_and_validate_dictionary

__all__ = [
    "EXTRACTOR_VERSION",
    "ExtractionError",
    "ExtractionReport",
    "extract_frontend_main_js",
    "extract_ui_string_candidates",
    "extract_structured_candidates",
    "extract_setting_definitions",
    "analyze_dictionary_coverage",
    "build_translation_template",
]

EXTRACTOR_VERSION: Final[str] = "2.0.0"

_EOCD_SIG: Final[bytes] = b"PK\x05\x06"
_LFH_SIG: Final[bytes] = b"PK\x03\x04"
_EOCD_STRUCT: Final[struct.Struct] = struct.Struct("<4sHHHHIIH")
_REQUIRED_INDEX_ENTRY: Final[str] = "index.html"
_REQUIRED_MAIN_ENTRY: Final[str] = "main.js"

_UI_PROPERTY_NAMES: Final[frozenset[str]] = frozenset(
    {"title", "label", "description", "subtitle", "placeholder", "aria-label"}
)
_REGEX_PREFIX_KEYWORDS: Final[frozenset[str]] = frozenset(
    {
        "return",
        "throw",
        "case",
        "delete",
        "void",
        "typeof",
        "in",
        "instanceof",
        "new",
        "else",
        "do",
        "await",
        "yield",
        "of",
        "export",
        "default",
    }
)
_CODE_TOKEN_RE: Final[re.Pattern[str]] = re.compile(
    r"""
    (?P<ws>\s+)
    | (?P<lcomment>//[^\r\n]*)
    | (?P<bcomment>/\*[^*]*(?:\*(?!/)[^*]*)*\*/)
    | (?P<dq>"[^"\\]*(?:\\[\s\S][^"\\]*)*")
    | (?P<sq>'[^'\\]*(?:\\[\s\S][^'\\]*)*')
    | (?P<bt>`)
    | (?P<slash>/)
    | (?P<ident>[A-Za-z_$][A-Za-z0-9_$]*)
    | (?P<num>(?:\d[\d_]*(?:\.[\d_]*)?|\.\d[\d_]*)(?:[eE][+-]?\d+)?|0[xXbBoO][0-9A-Fa-f_]+)
    | (?P<incdec>\+\+|--)
    | (?P<punct>[{}\[\]():,;?.~!%^&*+=<>|-])
    """,
    re.VERBOSE,
)
_TMPL_CHUNK_RE: Final[re.Pattern[str]] = re.compile(r"[^`\\$]+")
_REGEX_FLAGS_RE: Final[re.Pattern[str]] = re.compile(r"[A-Za-z0-9_$]*")
_SIMPLE_ESCAPE_MAP: Final[dict[str, str]] = {
    "\\": "\\",
    '"': '"',
    "'": "'",
    "n": "\n",
    "r": "\r",
    "t": "\t",
    "b": "\b",
    "f": "\f",
    "v": "\v",
    "0": "\0",
}

_HAS_ALPHA_RE: Final[re.Pattern[str]] = re.compile(r"[A-Za-z]")
_URL_RE: Final[re.Pattern[str]] = re.compile(r"^(?:https?|wss?|file)://", re.IGNORECASE)
_WIN_DRIVE_PATH_RE: Final[re.Pattern[str]] = re.compile(r"^[A-Za-z]:[\\/]")
_FILENAME_RE: Final[re.Pattern[str]] = re.compile(r"[A-Za-z0-9_-]+\.[A-Za-z0-9]{1,8}")
_CSS_TOKEN_RE: Final[re.Pattern[str]] = re.compile(r"[a-z0-9:/._\[\]-]+")
_SNAKE_IDENT_RE: Final[re.Pattern[str]] = re.compile(r"[A-Za-z0-9_]+")
_KEBAB_IDENT_RE: Final[re.Pattern[str]] = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)+")
_CAMEL_IDENT_RE: Final[re.Pattern[str]] = re.compile(r"[a-z]+[A-Z][A-Za-z0-9]*")
_LOWER_IDENT_RE: Final[re.Pattern[str]] = re.compile(r"[a-z][a-z0-9]*")


class ExtractionError(Exception):
    """language_server.exe からの抽出または翻訳辞書の読み込み失敗時に送出される例外."""


@dataclass(frozen=True, slots=True)
class ExtractionReport:
    """language_server.exe 埋め込みバンドルと翻訳辞書のカバレッジ解析レポート."""

    ls_exe_path: str
    dict_path: str
    total_exact_keys: int
    matched_keys: list[str]
    missing_in_bundle_keys: list[str]
    candidate_count: int
    untranslated_candidates: list[str]
    main_js_chars: int = 0
    app_version: str = "unknown"
    dict_version: str = "unknown"
    dict_target_app_version: str = "unknown"
    resolved_dict_path: str = ""
    bundle_sha256: str = ""
    extractor_version: str = EXTRACTOR_VERSION
    candidates: list[dict[str, object]] = field(default_factory=list)
    setting_definitions: list[dict[str, object]] = field(default_factory=list)
    variant_suggestions: list[dict[str, object]] = field(default_factory=list)
    variant_conflicts: list[dict[str, object]] = field(default_factory=list)
    baseline_diff: dict[str, object] | None = None

    @property
    def matched_count(self) -> int:
        """バンドル内で検出された exact キー数."""
        return len(self.matched_keys)

    @property
    def missing_in_bundle_count(self) -> int:
        """バンドル内で未検出の exact キー数（変更・廃止候補）."""
        return len(self.missing_in_bundle_keys)

    @property
    def untranslated_count(self) -> int:
        """辞書 exact に未登録の UI 候補文字列数."""
        return len(self.untranslated_candidates)

    def to_dict(self) -> dict[str, object]:
        """JSON 出力向けの辞書表現へ変換する."""
        return {
            "ls_exe_path": self.ls_exe_path,
            "dict_path": self.dict_path,
            "main_js_chars": self.main_js_chars,
            "total_exact_keys": self.total_exact_keys,
            "matched_count": len(self.matched_keys),
            "missing_in_bundle_count": len(self.missing_in_bundle_keys),
            "candidate_count": self.candidate_count,
            "untranslated_count": len(self.untranslated_candidates),
            "matched_keys": list(self.matched_keys),
            "missing_in_bundle_keys": list(self.missing_in_bundle_keys),
            "untranslated_candidates": list(self.untranslated_candidates),
            "app_version": self.app_version,
            "dict_version": self.dict_version,
            "dict_target_app_version": self.dict_target_app_version,
            "resolved_dict_path": self.resolved_dict_path,
            "bundle_sha256": self.bundle_sha256,
            "extractor_version": self.extractor_version,
            "candidates": list(self.candidates),
            "setting_definitions": list(self.setting_definitions),
            "variant_suggestions": list(self.variant_suggestions),
            "variant_conflicts": list(self.variant_conflicts),
            "baseline_diff": self.baseline_diff,
        }


def _extract_frontend_main_bytes(ls_exe_path: Path) -> bytes:
    """language_server.exe 内の埋め込みフロントエンド ZIP から main.js の生バイト列を抽出する."""
    if not ls_exe_path.is_file():
        raise ExtractionError(f"language_server.exe が見つかりません: {ls_exe_path}")

    try:
        data = ls_exe_path.read_bytes()
    except OSError as exc:
        raise ExtractionError(f"バイナリの読み取りに失敗しました: {ls_exe_path}: {exc}") from exc

    data_len = len(data)
    pos = 0

    while True:
        eocd_pos = data.find(_EOCD_SIG, pos)
        if eocd_pos < 0:
            break
        pos = eocd_pos + 1

        if eocd_pos + _EOCD_STRUCT.size > data_len:
            continue

        try:
            _, _, _, _, _, cd_size, cd_off, comment_len = _EOCD_STRUCT.unpack_from(data, eocd_pos)
        except struct.error:
            continue

        zip_start = eocd_pos - cd_size - cd_off
        zip_end = eocd_pos + _EOCD_STRUCT.size + comment_len
        if zip_start < 0 or zip_end > data_len or zip_start >= eocd_pos:
            continue
        if data[zip_start : zip_start + 4] != _LFH_SIG:
            continue

        try:
            with zipfile.ZipFile(io.BytesIO(data[zip_start:zip_end])) as zf:
                names = set(zf.namelist())
                if _REQUIRED_INDEX_ENTRY not in names or _REQUIRED_MAIN_ENTRY not in names:
                    continue
                return zf.read(_REQUIRED_MAIN_ENTRY)
        except (
            zipfile.BadZipFile,
            OSError,
            RuntimeError,
            ValueError,
            KeyError,
            EOFError,
            zlib.error,
        ):
            continue

    raise ExtractionError(
        "埋め込みフロントエンド ZIP (index.html と main.js を含む) が見つかりませんでした: "
        f"{ls_exe_path}"
    )


def _decode_main_js(main_bytes: bytes, ls_exe_path: Path) -> str:
    """main.js バイト列を UTF-8 としてデコードする."""
    try:
        return main_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ExtractionError(
            f"埋め込み ZIP 内の main.js を UTF-8 としてデコードできませんでした: {ls_exe_path}"
        ) from exc


def extract_frontend_main_js(ls_exe_path: Path) -> str:
    """language_server.exe 内の埋め込みフロントエンド ZIP から main.js を抽出する."""
    main_bytes = _extract_frontend_main_bytes(ls_exe_path)
    return _decode_main_js(main_bytes, ls_exe_path)


def _decode_js_string_literal(raw_literal: str) -> str:
    """JS 文字列リテラル ("..." または '...') のエスケープを解除した文字列を返す."""
    inner = raw_literal[1:-1]
    if "\\" not in inner:
        return inner

    out: list[str] = []
    i = 0
    n = len(inner)
    while i < n:
        bs_idx = inner.find("\\", i)
        if bs_idx < 0:
            out.append(inner[i:])
            break
        if bs_idx > i:
            out.append(inner[i:bs_idx])
        if bs_idx + 1 >= n:
            out.append("\\")
            break

        esc = inner[bs_idx + 1]
        if esc in _SIMPLE_ESCAPE_MAP:
            out.append(_SIMPLE_ESCAPE_MAP[esc])
            i = bs_idx + 2
        elif esc == "\r":
            i = bs_idx + 3 if bs_idx + 2 < n and inner[bs_idx + 2] == "\n" else bs_idx + 2
        elif esc in ("\n", "\u2028", "\u2029"):
            i = bs_idx + 2
        elif esc == "x" and bs_idx + 4 <= n:
            hex_part = inner[bs_idx + 2 : bs_idx + 4]
            try:
                out.append(chr(int(hex_part, 16)))
                i = bs_idx + 4
            except ValueError:
                out.append("x")
                i = bs_idx + 2
        elif esc == "u":
            if bs_idx + 2 < n and inner[bs_idx + 2] == "{":
                close_brace = inner.find("}", bs_idx + 3)
                if close_brace > bs_idx + 3:
                    hex_part = inner[bs_idx + 3 : close_brace]
                    try:
                        codepoint = int(hex_part, 16)
                        if 0 <= codepoint <= 0x10FFFF:
                            out.append(chr(codepoint))
                            i = close_brace + 1
                            continue
                    except ValueError:
                        pass
                out.append("u")
                i = bs_idx + 2
            elif bs_idx + 6 <= n:
                hex_part = inner[bs_idx + 2 : bs_idx + 6]
                try:
                    out.append(chr(int(hex_part, 16)))
                    i = bs_idx + 6
                except ValueError:
                    out.append("u")
                    i = bs_idx + 2
            else:
                out.append("u")
                i = bs_idx + 2
        else:
            out.append(esc)
            i = bs_idx + 2

    return "".join(out)


def _skip_regex_literal(main_js: str, slash_idx: int) -> int | None:
    """正規表現リテラル /.../flags の終了位置を返す。成立しない場合は None."""
    n = len(main_js)
    i = slash_idx + 1
    in_char_class = False

    while i < n:
        ch = main_js[i]
        if ch in ("\r", "\n"):
            return None
        if ch == "\\":
            if i + 1 >= n or main_js[i + 1] in ("\r", "\n"):
                return None
            i += 2
            continue
        if ch == "[":
            in_char_class = True
        elif ch == "]" and in_char_class:
            in_char_class = False
        elif ch == "/" and not in_char_class:
            flags_match = _REGEX_FLAGS_RE.match(main_js, i + 1)
            return flags_match.end() if flags_match is not None else i + 1
        i += 1

    return None


def _is_regex_allowed(prev_token: str | None) -> bool:
    """直前トークンから `/` が除算ではなく正規表現リテラル開始になり得るか判定する."""
    if prev_token is None:
        return True
    if prev_token in ("VALUE", ")", "]", "++", "--"):
        return False
    if prev_token.startswith("IDENT:"):
        ident = prev_token[6:]
        return ident in _REGEX_PREFIX_KEYWORDS
    return True


@dataclass(slots=True)
class _CandidateGroup:
    """UI 候補テキストごとの出現メタデータ集約バッファ."""

    properties: set[str] = field(default_factory=set)
    offsets: set[int] = field(default_factory=set)
    setting_ids: set[str] = field(default_factory=set)
    screens: set[str] = field(default_factory=set)
    source_kinds: set[str] = field(default_factory=set)


@dataclass(slots=True)
class _SettingObjFrame:
    setting_id: str
    offset: int
    has_is_provider_setting: bool = False
    screen: str = ""
    label: str = ""
    label_offset: int | None = None
    description: str = ""
    description_offset: int | None = None
    paren_depth: int = 0
    bracket_depth: int = 0
    awaiting_key: bool = True
    pending_key: str | None = None
    awaiting_value: bool = False


def _scan_js_tokens(main_js: str) -> Iterator[tuple[str, str, int]]:
    """JS ソースを 1 パスで字句走査し、(token_kind, token_value, offset) を生成する."""
    n = len(main_js)
    i = 0
    brace_depth = 0
    template_return_depths: list[int] = []
    prev_token: str | None = None

    def _scan_template_body(start_pos: int) -> int:
        nonlocal prev_token
        j = start_pos
        while j < n:
            chunk = _TMPL_CHUNK_RE.match(main_js, j)
            if chunk is not None:
                j = chunk.end()
                if j >= n:
                    break
            ch = main_js[j]
            if ch == "\\":
                j += 2
                continue
            if ch == "`":
                prev_token = "VALUE"
                return j + 1
            if ch == "$":
                if j + 1 < n and main_js[j + 1] == "{":
                    template_return_depths.append(brace_depth)
                    prev_token = "{"
                    return j + 2
                j += 1
                continue
            j += 1
        prev_token = "VALUE"
        return n

    while i < n:
        match = _CODE_TOKEN_RE.match(main_js, i)
        if match is None:
            i += 1
            continue

        kind = match.lastgroup
        start = match.start()
        end = match.end()

        if kind in ("ws", "lcomment", "bcomment"):
            i = end
            continue

        if kind in ("dq", "sq"):
            raw = match.group(0)
            decoded = _decode_js_string_literal(raw)
            prev_token = "VALUE"
            yield ("STRING", decoded, start)
            i = end
            continue

        if kind == "bt":
            i = _scan_template_body(end)
            continue

        if kind == "slash":
            if _is_regex_allowed(prev_token):
                regex_end = _skip_regex_literal(main_js, start)
                if regex_end is not None:
                    prev_token = "VALUE"
                    i = regex_end
                    continue
            prev_token = "/"
            yield ("PUNCT", "/", start)
            i = end
            continue

        if kind == "ident":
            ident = match.group(0)
            prev_token = f"IDENT:{ident}"
            yield ("IDENT", ident, start)
            i = end
            continue

        if kind == "num":
            prev_token = "VALUE"
            yield ("VALUE", match.group(0), start)
            i = end
            continue

        if kind == "incdec":
            tok = match.group(0)
            prev_token = tok
            yield ("PUNCT", tok, start)
            i = end
            continue

        # kind == "punct"
        tok = match.group(0)
        if tok == "{":
            brace_depth += 1
            prev_token = "{"
            yield ("PUNCT", "{", start)
            i = end
            continue

        if tok == "}":
            if template_return_depths and brace_depth == template_return_depths[-1]:
                template_return_depths.pop()
                i = _scan_template_body(end)
                continue
            brace_depth = max(0, brace_depth - 1)
            prev_token = "}"
            yield ("PUNCT", "}", start)
            i = end
            continue

        prev_token = tok
        yield ("PUNCT", tok, start)
        i = end


def _iter_js_string_literals(main_js: str) -> Iterator[tuple[int, str]]:
    """コードコンテキスト上の JS 文字列リテラル (offset, decoded_value) を順次返す."""
    for kind, value, offset in _scan_js_tokens(main_js):
        if kind == "STRING":
            yield (offset, value)


def _is_ui_string_candidate(text: str) -> bool:
    """抽出されたプロパティ値が UI 表示文字列候補として妥当か簡易判定する."""
    if len(text) < 2 or len(text) > 600:
        return False
    if not _HAS_ALPHA_RE.search(text):
        return False

    # URL 除外
    if _URL_RE.match(text) or ("://" in text and " " not in text):
        return False

    # ファイルパス・拡張子付きファイル名除外
    if text.startswith(("/", "./", "../", "~/", "\\")) or _WIN_DRIVE_PATH_RE.match(text):
        return False
    if " " not in text and ("/" in text or "\\" in text):
        return False
    if " " not in text and _FILENAME_RE.fullmatch(text):
        return False

    # CSS / Tailwind クラス列風除外（小文字/記号トークンのみかつ - または : を含む）
    tokens = text.split()
    if (
        tokens
        and all(_CSS_TOKEN_RE.fullmatch(tok) for tok in tokens)
        and any("-" in tok or ":" in tok for tok in tokens)
    ):
        return False

    # 空白なし識別子風（スネーク / ケバブ / キャメル / 小文字識別子）除外
    if not any(ch.isspace() for ch in text):
        if "_" in text and _SNAKE_IDENT_RE.fullmatch(text):
            return False
        if _KEBAB_IDENT_RE.fullmatch(text):
            return False
        if _CAMEL_IDENT_RE.fullmatch(text):
            return False
        if _LOWER_IDENT_RE.fullmatch(text):
            return False

    return True


def _scan_main_js(
    main_js: str,
) -> tuple[set[str], list[dict[str, object]], list[dict[str, object]]]:
    """main.js を 1 パス走査し、(文字列リテラル集合, 構造化UI候補, 設定定義一覧) を返す."""
    bundle_literals: set[str] = set()
    ui_occurrences: list[tuple[str, str, int]] = []
    setting_entries: list[tuple[str, int, dict[str, object]]] = []
    setting_offset_map: dict[int, tuple[str, str]] = {}

    # UI プロパティ状態: None | ("PROP", prop_name) | ("COLON", prop_name)
    prop_state: tuple[str, str] | None = None

    # 設定定義検出用の直近パターン状態:
    # 0=なし, 1="[", 2="["+STRING, 3="["+STRING+","
    arr_stage = 0
    arr_bracket_offset = 0
    arr_setting_id = ""
    brace_stack: list[_SettingObjFrame | None] = []

    for kind, value, offset in _scan_js_tokens(main_js):
        if kind == "STRING":
            bundle_literals.add(value)

        # 1. UI プロパティ抽出状態機械
        if prop_state is None:
            if (kind == "IDENT" and value in _UI_PROPERTY_NAMES) or (
                kind == "STRING" and value == "aria-label"
            ):
                prop_state = ("PROP", value)
        elif prop_state[0] == "PROP":
            if kind == "PUNCT" and value == ":":
                prop_state = ("COLON", prop_state[1])
            elif (kind == "IDENT" and value in _UI_PROPERTY_NAMES) or (
                kind == "STRING" and value == "aria-label"
            ):
                prop_state = ("PROP", value)
            else:
                prop_state = None
        elif prop_state[0] == "COLON":
            prop_name = prop_state[1]
            prop_state = None
            if kind == "STRING":
                candidate = value.strip()
                if _is_ui_string_candidate(candidate):
                    ui_occurrences.append((candidate, prop_name, offset))

        # 2. 設定定義 ["<setting_id>", { ... }] 状態機械
        top_frame = brace_stack[-1] if brace_stack else None

        if kind == "PUNCT" and value == "{":
            if arr_stage == 3 and arr_setting_id:
                brace_stack.append(
                    _SettingObjFrame(setting_id=arr_setting_id, offset=arr_bracket_offset)
                )
            else:
                brace_stack.append(None)
            arr_stage = 0
            continue

        if kind == "PUNCT" and value == "}":
            if brace_stack:
                popped = brace_stack.pop()
                if popped is not None and popped.has_is_provider_setting:
                    setting_entries.append(
                        (
                            popped.setting_id,
                            popped.offset,
                            {
                                "setting_id": popped.setting_id,
                                "screen": popped.screen,
                                "label": popped.label,
                                "description": popped.description,
                                "offset": popped.offset,
                            },
                        )
                    )
                    if popped.label_offset is not None:
                        setting_offset_map[popped.label_offset] = (
                            popped.setting_id,
                            popped.screen,
                        )
                    if popped.description_offset is not None:
                        setting_offset_map[popped.description_offset] = (
                            popped.setting_id,
                            popped.screen,
                        )
            arr_stage = 0
            continue

        if top_frame is not None:
            if kind == "PUNCT" and value == "(":
                top_frame.paren_depth += 1
            elif kind == "PUNCT" and value == ")":
                top_frame.paren_depth = max(0, top_frame.paren_depth - 1)
            elif kind == "PUNCT" and value == "[":
                top_frame.bracket_depth += 1
            elif kind == "PUNCT" and value == "]":
                top_frame.bracket_depth = max(0, top_frame.bracket_depth - 1)
            elif top_frame.paren_depth == 0 and top_frame.bracket_depth == 0:
                if top_frame.awaiting_key:
                    if kind in ("IDENT", "STRING"):
                        top_frame.pending_key = value
                        top_frame.awaiting_key = False
                    elif not (kind == "PUNCT" and value == ","):
                        top_frame.awaiting_key = False
                elif top_frame.pending_key is not None and not top_frame.awaiting_value:
                    if kind == "PUNCT" and value == ":":
                        top_frame.awaiting_value = True
                        if top_frame.pending_key == "isProviderSetting":
                            top_frame.has_is_provider_setting = True
                    else:
                        top_frame.pending_key = None
                elif top_frame.awaiting_value:
                    key_name = top_frame.pending_key
                    if kind == "STRING":
                        cleaned = value.strip()
                        if key_name == "screen" and not top_frame.screen:
                            top_frame.screen = cleaned
                        elif key_name == "label" and top_frame.label_offset is None:
                            top_frame.label = cleaned
                            top_frame.label_offset = offset
                        elif key_name == "description" and top_frame.description_offset is None:
                            top_frame.description = cleaned
                            top_frame.description_offset = offset
                    top_frame.pending_key = None
                    top_frame.awaiting_value = False
                    if kind == "PUNCT" and value == ",":
                        top_frame.awaiting_key = True
                elif kind == "PUNCT" and value == ",":
                    top_frame.awaiting_key = True

        # ["<setting_id>", { の開始検出
        if arr_stage == 0:
            if kind == "PUNCT" and value == "[":
                arr_stage = 1
                arr_bracket_offset = offset
        elif arr_stage == 1:
            if kind == "STRING" and value:
                arr_stage = 2
                arr_setting_id = value
            elif kind == "PUNCT" and value == "[":
                arr_stage = 1
                arr_bracket_offset = offset
            else:
                arr_stage = 0
        elif arr_stage == 2:
            if kind == "PUNCT" and value == ",":
                arr_stage = 3
            elif kind == "PUNCT" and value == "[":
                arr_stage = 1
                arr_bracket_offset = offset
            else:
                arr_stage = 0
        elif arr_stage == 3:
            if kind == "PUNCT" and value == "[":
                arr_stage = 1
                arr_bracket_offset = offset
            else:
                arr_stage = 0

    setting_entries.sort(key=lambda item: (item[0], item[1]))
    setting_definitions = [definition for _, _, definition in setting_entries]

    grouped: dict[str, _CandidateGroup] = {}
    for text, prop_name, occ_offset in ui_occurrences:
        entry = grouped.get(text)
        if entry is None:
            entry = _CandidateGroup()
            grouped[text] = entry

        entry.properties.add(prop_name)
        entry.offsets.add(occ_offset)
        setting_info = setting_offset_map.get(occ_offset)
        if setting_info is not None:
            sid, scr = setting_info
            entry.setting_ids.add(sid)
            if scr:
                entry.screens.add(scr)
            entry.source_kinds.add("setting_definition")
        else:
            entry.source_kinds.add("ui_property")

    candidates: list[dict[str, object]] = []
    for text in sorted(grouped):
        entry = grouped[text]
        candidates.append(
            {
                "text": text,
                "properties": sorted(entry.properties),
                "offsets": sorted(entry.offsets),
                "setting_ids": sorted(entry.setting_ids),
                "screens": sorted(entry.screens),
                "source_kinds": sorted(entry.source_kinds),
            }
        )

    return bundle_literals, candidates, setting_definitions


def extract_setting_definitions(main_js: str) -> list[dict[str, object]]:
    """main.js 内の設定定義 ["<setting_id>", { ... }] を抽出して setting_id 昇順で返す."""
    _, _, setting_definitions = _scan_main_js(main_js)
    return setting_definitions


def extract_structured_candidates(main_js: str) -> list[dict[str, object]]:
    """main.js 内の UI 候補文字列を出現コンテキスト付き構造化リストとして返す."""
    _, candidates, _ = _scan_main_js(main_js)
    return candidates


def extract_ui_string_candidates(main_js: str) -> set[str]:
    """main.js 内の UI プロパティ値から翻訳候補の英語文字列セットを抽出する."""
    candidates = extract_structured_candidates(main_js)
    return {str(item["text"]) for item in candidates}


def _extract_meta_str(meta: object, key: str) -> str:
    if isinstance(meta, dict):
        val = meta.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return "unknown"


_VARIANT_CHAR_TRANS: Final[dict[int, str]] = str.maketrans(
    {
        "\u2019": "'",
        "\u2018": "'",
        "\u201c": '"',
        "\u201d": '"',
        "\u2026": "...",
    }
)


def _normalize_variant_key(text: str) -> str:
    """表記ゆれ照合用に空白・スマートクォート・三点リーダ・大文字小文字を正規化する."""
    replaced = text.translate(_VARIANT_CHAR_TRANS)
    return " ".join(replaced.split()).lower()


def _compute_variant_suggestions(
    untranslated_candidates: list[str],
    exact_map: dict[str, str],
) -> tuple[list[dict[str, object]], list[dict[str, object]]]:
    """未翻訳候補に対して正規化キー一致の既訳提案と訳語競合を算出する."""
    grouped: dict[str, list[tuple[str, str]]] = {}
    for key, translation in exact_map.items():
        norm = _normalize_variant_key(key)
        if not norm:
            continue
        grouped.setdefault(norm, []).append((key, translation))

    suggestions: list[dict[str, object]] = []
    conflicts: list[dict[str, object]] = []
    for candidate in untranslated_candidates:
        norm = _normalize_variant_key(candidate)
        if not norm:
            continue
        entries = grouped.get(norm)
        if not entries:
            continue
        unique_translations = {translation for _, translation in entries}
        sorted_entries = sorted(entries, key=lambda item: item[0])
        if len(unique_translations) == 1:
            matched_key, translation = sorted_entries[0]
            suggestions.append(
                {
                    "candidate": candidate,
                    "matched_key": matched_key,
                    "translation": translation,
                    "normalized_key": norm,
                }
            )
        else:
            conflicts.append(
                {
                    "candidate": candidate,
                    "normalized_key": norm,
                    "conflicting_entries": [
                        {"key": key, "translation": translation}
                        for key, translation in sorted_entries
                    ],
                }
            )

    return suggestions, conflicts


def _compare_with_baseline(
    baseline_path: Path,
    current_candidates: list[dict[str, object]],
    current_settings: list[dict[str, object]],
    exact_map: dict[str, str],
) -> dict[str, object]:
    """前版抽出レポート JSON と現在の抽出結果を比較して差分を返す."""
    if not baseline_path.is_file():
        raise ExtractionError(f"ベースラインレポートが見つかりません: {baseline_path}")

    try:
        raw_text = baseline_path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ExtractionError(
            f"ベースラインレポートの読み取りに失敗しました: {baseline_path}: {exc}"
        ) from exc
    except UnicodeDecodeError as exc:
        raise ExtractionError(
            f"ベースラインレポートが有効な UTF-8 ではありません: {baseline_path}: {exc}"
        ) from exc

    try:
        baseline_data = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        raise ExtractionError(
            f"ベースラインレポートの JSON 解析に失敗しました: {baseline_path}: {exc}"
        ) from exc

    if not isinstance(baseline_data, dict):
        raise ExtractionError(
            f"ベースラインレポートのルートが JSON オブジェクトではありません: {baseline_path}"
        )

    baseline_candidates_raw = baseline_data.get("candidates")
    if not isinstance(baseline_candidates_raw, list):
        raise ExtractionError(
            f"ベースラインレポートに 'candidates' リストが存在しません: {baseline_path}"
        )

    baseline_texts = {
        str(item["text"])
        for item in baseline_candidates_raw
        if isinstance(item, dict) and isinstance(item.get("text"), str)
    }
    current_texts = {
        str(item["text"])
        for item in current_candidates
        if isinstance(item, dict) and isinstance(item.get("text"), str)
    }

    added_candidates = sorted(current_texts - baseline_texts)
    removed_candidates = sorted(baseline_texts - current_texts)

    baseline_app_version = _extract_meta_str(baseline_data, "app_version")
    baseline_extractor_version = _extract_meta_str(baseline_data, "extractor_version")

    baseline_settings_raw = baseline_data.get("setting_definitions")
    prev_settings_map: dict[str, dict[str, object]] = {}
    if isinstance(baseline_settings_raw, list):
        for item in baseline_settings_raw:
            if isinstance(item, dict) and isinstance(item.get("setting_id"), str):
                prev_settings_map[item["setting_id"]] = item

    curr_settings_map: dict[str, dict[str, object]] = {}
    for item in current_settings:
        sid = item.get("setting_id")
        if isinstance(sid, str):
            curr_settings_map[sid] = item

    changed_settings: list[dict[str, object]] = []
    for setting_id in sorted(set(prev_settings_map) & set(curr_settings_map)):
        prev_setting = prev_settings_map[setting_id]
        curr_setting = curr_settings_map[setting_id]
        screen_val = curr_setting.get("screen") or prev_setting.get("screen") or ""
        screen = screen_val if isinstance(screen_val, str) else ""

        for field_name in ("label", "description"):
            prev_raw = prev_setting.get(field_name)
            curr_raw = curr_setting.get(field_name)
            old_text = prev_raw if isinstance(prev_raw, str) else ""
            new_text = curr_raw if isinstance(curr_raw, str) else ""
            if old_text != new_text:
                changed_settings.append(
                    {
                        "setting_id": setting_id,
                        "screen": screen,
                        "field": field_name,
                        "old_text": old_text,
                        "new_text": new_text,
                        "old_translation": exact_map.get(old_text),
                    }
                )

    return {
        "baseline_app_version": baseline_app_version,
        "baseline_extractor_version": baseline_extractor_version,
        "extractor_version_changed": baseline_extractor_version != EXTRACTOR_VERSION,
        "added_candidates": added_candidates,
        "removed_candidates": removed_candidates,
        "changed_settings": changed_settings,
    }


def _load_dictionary_data(dict_path: Path) -> tuple[dict[str, str], str, str]:
    """翻訳辞書を厳密検証付きで読み込み、(exactマップ, dict_version, target_app_version) を返す."""
    try:
        payload = load_and_validate_dictionary(dict_path)
    except DictValidationError as exc:
        raise ExtractionError(str(exc)) from exc

    exact_obj = payload.get("exact")
    if not isinstance(exact_obj, dict):
        raise ExtractionError(f"翻訳辞書に 'exact' オブジェクトが存在しません: {dict_path}")

    exact_map = {
        key: val
        for key, val in exact_obj.items()
        if isinstance(key, str) and isinstance(val, str)
    }
    meta_obj = payload.get("meta")
    dict_version = _extract_meta_str(meta_obj, "version")
    dict_target_app_version = _extract_meta_str(meta_obj, "targetAppVersion")
    return exact_map, dict_version, dict_target_app_version


def analyze_dictionary_coverage(
    ls_exe_path: Path,
    dict_path: Path,
    *,
    app_version: str = "unknown",
    baseline_path: Path | None = None,
) -> ExtractionReport:
    """埋め込み main.js と翻訳辞書を突合し、一致/未検出/未翻訳候補レポートを生成する."""
    exact_map, dict_version, dict_target_app_version = _load_dictionary_data(dict_path)
    exact_keys = list(exact_map.keys())
    main_bytes = _extract_frontend_main_bytes(ls_exe_path)
    bundle_sha256 = hashlib.sha256(main_bytes).hexdigest()
    main_js = _decode_main_js(main_bytes, ls_exe_path)

    bundle_literals, candidates, setting_definitions = _scan_main_js(main_js)

    matched_keys: list[str] = []
    missing_in_bundle_keys: list[str] = []
    for key in exact_keys:
        if key in bundle_literals:
            matched_keys.append(key)
        else:
            missing_in_bundle_keys.append(key)

    exact_key_set = set(exact_keys)
    untranslated_candidates = [
        str(item["text"]) for item in candidates if str(item["text"]) not in exact_key_set
    ]
    variant_suggestions, variant_conflicts = _compute_variant_suggestions(
        untranslated_candidates, exact_map
    )
    baseline_diff = (
        _compare_with_baseline(baseline_path, candidates, setting_definitions, exact_map)
        if baseline_path is not None
        else None
    )

    return ExtractionReport(
        ls_exe_path=str(ls_exe_path),
        dict_path=str(dict_path),
        total_exact_keys=len(exact_keys),
        matched_keys=matched_keys,
        missing_in_bundle_keys=missing_in_bundle_keys,
        candidate_count=len(candidates),
        untranslated_candidates=untranslated_candidates,
        main_js_chars=len(main_js),
        app_version=app_version,
        dict_version=dict_version,
        dict_target_app_version=dict_target_app_version,
        resolved_dict_path=str(dict_path.resolve()),
        bundle_sha256=bundle_sha256,
        extractor_version=EXTRACTOR_VERSION,
        candidates=candidates,
        setting_definitions=setting_definitions,
        variant_suggestions=variant_suggestions,
        variant_conflicts=variant_conflicts,
        baseline_diff=baseline_diff,
    )


def build_translation_template(report: ExtractionReport) -> dict[str, object]:
    """未翻訳候補の翻訳テンプレート辞書（表記ゆれ提案・競合分離済み）を生成する."""
    suggested_candidates = {
        str(item["candidate"])
        for item in report.variant_suggestions
        if isinstance(item, dict) and "candidate" in item
    }
    pure_untranslated = [
        text for text in report.untranslated_candidates if text not in suggested_candidates
    ]
    return {
        "meta": {
            "app_version": report.app_version,
            "dict_version": report.dict_version,
            "dict_target_app_version": report.dict_target_app_version,
            "extractor_version": report.extractor_version,
            "bundle_sha256": report.bundle_sha256,
        },
        "exact": {text: "" for text in pure_untranslated},
        "variant_suggestions": list(report.variant_suggestions),
        "variant_conflicts": list(report.variant_conflicts),
    }
