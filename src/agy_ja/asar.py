"""Pure-Python reader and writer for Electron ASAR archives."""

from __future__ import annotations

import copy
import hashlib
import json
import struct
from collections.abc import Iterator
from pathlib import Path
from typing import Final, TypeGuard

ASAR_BLOCK_SIZE: Final[int] = 4 * 1024 * 1024  # 4,194,304 bytes (4 MiB)

__all__: Final[tuple[str, ...]] = (
    "ASAR_BLOCK_SIZE",
    "AsarArchive",
    "AsarError",
    "AsarIntegrityError",
    "compute_integrity",
)


class AsarError(Exception):
    """ASAR アーカイブの形式・読み書き操作に関するエラー。"""


class AsarIntegrityError(AsarError):
    """ASAR ファイルの SHA-256 integrity 検証に失敗した場合のエラー。"""


def _sha256_chunks(data: bytes, block_size: int) -> list[str]:
    if not data:
        return [hashlib.sha256(b"").hexdigest()]
    return [
        hashlib.sha256(data[offset : offset + block_size]).hexdigest()
        for offset in range(0, len(data), block_size)
    ]


def compute_integrity(data: bytes) -> dict[str, object]:
    """バイト列に対する ASAR 互換の SHA-256 integrity メタデータを計算する。"""
    return {
        "algorithm": "SHA256",
        "hash": hashlib.sha256(data).hexdigest(),
        "blockSize": ASAR_BLOCK_SIZE,
        "blocks": _sha256_chunks(data, ASAR_BLOCK_SIZE),
    }


def _split_rel_path(rel_path: str) -> tuple[str, ...] | None:
    normalized = rel_path.replace("\\", "/")
    parts = [part for part in normalized.split("/") if part and part != "."]
    if not parts or any(part == ".." for part in parts):
        return None
    return tuple(parts)


def _is_non_negative_int(value: object) -> TypeGuard[int]:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _parse_header(raw: bytes) -> tuple[dict[str, object], int]:
    if len(raw) < 16:
        raise AsarError(f"ASAR file is too short (< 16 bytes): {len(raw)} bytes")

    p1, p2, p3, str_len = struct.unpack("<IIII", raw[:16])
    if p1 != 4:
        raise AsarError(f"Invalid ASAR pickle1 header size: expected 4, got {p1}")
    if p2 != p3 + 4:
        raise AsarError(f"Invalid ASAR pickle2/pickle3 header sizes: p2={p2}, p3={p3}")
    if p3 < str_len + 4:
        raise AsarError(f"Invalid ASAR pickle3/string length: p3={p3}, str_len={str_len}")
    if (p3 - 4) % 4 != 0:
        raise AsarError(f"ASAR header pickle3 payload is not 4-byte aligned: p3={p3}")
    pad = p3 - 4 - str_len
    if not (0 <= pad < 4):
        raise AsarError(f"Invalid ASAR header padding size: {pad}")

    data_offset = 8 + p2
    if 16 + str_len > len(raw) or data_offset > len(raw):
        raise AsarError(
            f"Truncated ASAR header: file_size={len(raw)}, str_end={16 + str_len}, "
            f"data_offset={data_offset}"
        )

    header_bytes = raw[16 : 16 + str_len]
    try:
        header_text = header_bytes.decode("utf-8")
        parsed: object = json.loads(header_text)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise AsarError(f"Failed to parse ASAR JSON header: {exc}") from exc

    if not isinstance(parsed, dict) or not isinstance(parsed.get("files"), dict):
        raise AsarError("Invalid ASAR JSON header: root object must contain 'files' dict")

    header: dict[str, object] = {str(k): v for k, v in parsed.items()}
    return header, data_offset


def _collect_tree_files(
    node: dict[str, object],
    prefix: str,
    data_view: memoryview,
    files: dict[str, bytes],
) -> None:
    files_obj = node.get("files")
    if not isinstance(files_obj, dict):
        raise AsarError(f"Expected directory 'files' dict at {prefix or '<root>'}")

    data_size = len(data_view)
    for raw_name, raw_child in files_obj.items():
        if not isinstance(raw_name, str) or not raw_name:
            raise AsarError(f"Invalid ASAR entry name under {prefix or '<root>'}: {raw_name!r}")
        if not isinstance(raw_child, dict):
            raise AsarError(f"Invalid ASAR node at {prefix}/{raw_name}: expected dict")

        child: dict[str, object] = {str(k): v for k, v in raw_child.items()}
        rel_path = f"{prefix}/{raw_name}" if prefix else raw_name

        if "files" in child:
            _collect_tree_files(child, rel_path, data_view, files)
            continue

        unpacked_val = child.get("unpacked", False)
        if not isinstance(unpacked_val, bool):
            raise AsarError(f"Invalid 'unpacked' flag at {rel_path}: {unpacked_val!r}")

        if unpacked_val:
            if "size" in child and not _is_non_negative_int(child["size"]):
                raise AsarError(f"Invalid unpacked file size at {rel_path}: {child['size']!r}")
            continue

        size_val = child.get("size")
        if not _is_non_negative_int(size_val):
            raise AsarError(f"Invalid packed file size at {rel_path}: {size_val!r}")

        offset_raw = child.get("offset")
        if not isinstance(offset_raw, str) or not (offset_raw.isascii() and offset_raw.isdigit()):
            raise AsarError(f"Invalid packed file offset at {rel_path}: {offset_raw!r}")
        offset_val = int(offset_raw)

        if offset_val + size_val > data_size:
            raise AsarError(
                f"ASAR file data out of bounds for {rel_path}: "
                f"offset={offset_val}, size={size_val}, data_size={data_size}"
            )

        files[rel_path] = bytes(data_view[offset_val : offset_val + size_val])


def _verify_node_integrity(rel_path: str, data: bytes, integrity: object) -> None:
    if not isinstance(integrity, dict):
        raise AsarIntegrityError(f"Invalid integrity metadata type for {rel_path}")

    algorithm = integrity.get("algorithm")
    if algorithm != "SHA256":
        raise AsarIntegrityError(
            f"Unsupported integrity algorithm for {rel_path}: {algorithm!r}"
        )

    block_size = integrity.get("blockSize")
    if not isinstance(block_size, int) or isinstance(block_size, bool) or block_size <= 0:
        raise AsarIntegrityError(f"Invalid integrity blockSize for {rel_path}: {block_size!r}")

    expected_hash = integrity.get("hash")
    if not isinstance(expected_hash, str):
        raise AsarIntegrityError(f"Missing or invalid integrity hash for {rel_path}")

    actual_hash = hashlib.sha256(data).hexdigest()
    if actual_hash != expected_hash.lower():
        raise AsarIntegrityError(
            f"SHA-256 mismatch for {rel_path}: expected {expected_hash}, got {actual_hash}"
        )

    expected_blocks = integrity.get("blocks")
    if not isinstance(expected_blocks, list):
        raise AsarIntegrityError(f"Missing or invalid integrity blocks for {rel_path}")

    actual_blocks = _sha256_chunks(data, block_size)
    if len(actual_blocks) != len(expected_blocks):
        raise AsarIntegrityError(
            f"Integrity block count mismatch for {rel_path}: "
            f"expected {len(expected_blocks)}, got {len(actual_blocks)}"
        )

    for idx, (actual_blk, expected_blk) in enumerate(
        zip(actual_blocks, expected_blocks, strict=True)
    ):
        if not isinstance(expected_blk, str) or actual_blk != expected_blk.lower():
            raise AsarIntegrityError(
                f"Integrity block {idx} mismatch for {rel_path}: "
                f"expected {expected_blk!r}, got {actual_blk!r}"
            )


class AsarArchive:
    """メモリ上で ASAR アーカイブの読み取り・差し替え・整合性検証・書き出しを行うクラス。"""

    def __init__(self, header: dict[str, object], files: dict[str, bytes]) -> None:
        self._header: dict[str, object] = header
        self._files: dict[str, bytes] = files

    @classmethod
    def from_file(cls, path: Path) -> AsarArchive:
        """ファイルパスから ASAR アーカイブを読み込み、ヘッダ・データ領域を検証して返す。"""
        raw = Path(path).read_bytes()
        header, data_offset = _parse_header(raw)
        files: dict[str, bytes] = {}
        data_view = memoryview(raw)[data_offset:]
        _collect_tree_files(header, "", data_view, files)
        return cls(header=header, files=files)

    def _find_node(self, rel_path: str) -> tuple[str, dict[str, object]] | None:
        parts = _split_rel_path(rel_path)
        if parts is None:
            return None

        current: dict[str, object] = self._header
        for part in parts:
            files_obj = current.get("files")
            if not isinstance(files_obj, dict):
                return None
            next_node = files_obj.get(part)
            if not isinstance(next_node, dict):
                return None
            current = next_node
        return "/".join(parts), current

    def _require_file_node(self, rel_path: str) -> tuple[str, dict[str, object]]:
        found = self._find_node(rel_path)
        if found is None or "files" in found[1]:
            raise AsarError(f"File not found in ASAR archive: {rel_path}")
        return found

    def _iter_file_nodes(self) -> Iterator[tuple[str, dict[str, object]]]:
        def walk(node: dict[str, object], prefix: str) -> Iterator[tuple[str, dict[str, object]]]:
            files_obj = node.get("files")
            if not isinstance(files_obj, dict):
                return
            for name in sorted(files_obj.keys()):
                child = files_obj[name]
                if not isinstance(child, dict):
                    continue
                child_path = f"{prefix}/{name}" if prefix else str(name)
                if "files" in child:
                    yield from walk(child, child_path)
                else:
                    yield child_path, child

        yield from walk(self._header, "")

    def has_file(self, rel_path: str) -> bool:
        """アーカイブ内にファイルが存在するかを返す（unpacked ファイルを含む）。"""
        found = self._find_node(rel_path)
        return found is not None and "files" not in found[1]

    def is_unpacked(self, rel_path: str) -> bool:
        """指定ファイルが unpacked 属性を持つかを返す。"""
        _, node = self._require_file_node(rel_path)
        return bool(node.get("unpacked", False))

    def read_bytes(self, rel_path: str) -> bytes:
        """パック済みファイルの生バイト列を返す。unpacked や不在時は AsarError を送出する。"""
        norm_path, node = self._require_file_node(rel_path)
        if bool(node.get("unpacked", False)):
            raise AsarError(f"Cannot read bytes of unpacked file: {norm_path}")
        return self._files[norm_path]

    def read_text(self, rel_path: str, encoding: str = "utf-8") -> str:
        """パック済みファイルを文字列として読み取る。"""
        return self.read_bytes(rel_path).decode(encoding)

    def list_files(self) -> list[str]:
        """アーカイブ内の全ファイル相対パス（POSIX 区切り・昇順）を返す。"""
        return [rel_path for rel_path, _ in self._iter_file_nodes()]

    def stats(self) -> dict[str, int]:
        """ファイル数統計（total_files, packed_files, unpacked_files, executable_files）を返す。"""
        total = 0
        packed = 0
        unpacked = 0
        executable = 0
        for _, node in self._iter_file_nodes():
            total += 1
            if bool(node.get("unpacked", False)):
                unpacked += 1
            else:
                packed += 1
            if bool(node.get("executable", False)):
                executable += 1
        return {
            "total_files": total,
            "packed_files": packed,
            "unpacked_files": unpacked,
            "executable_files": executable,
        }

    def set_bytes(self, rel_path: str, data: bytes) -> None:
        """既存パックファイルのバイト列を差し替え、size と integrity を更新する。"""
        norm_path, node = self._require_file_node(rel_path)
        if bool(node.get("unpacked", False)):
            raise AsarError(f"Cannot modify unpacked file: {norm_path}")
        payload = bytes(data)
        self._files[norm_path] = payload
        node["size"] = len(payload)
        node["integrity"] = compute_integrity(payload)

    def set_text(self, rel_path: str, text: str, encoding: str = "utf-8") -> None:
        """既存パックファイルの内容をテキストで差し替える。"""
        self.set_bytes(rel_path, text.encode(encoding))

    def verify_integrity(self) -> None:
        """全パックファイルのバイト列と integrity メタデータを検証する。"""
        for rel_path, node in self._iter_file_nodes():
            if bool(node.get("unpacked", False)):
                continue
            data = self._files[rel_path]
            node_size = node.get("size")
            if node_size != len(data):
                raise AsarIntegrityError(
                    f"Size mismatch for {rel_path}: header={node_size!r}, actual={len(data)}"
                )
            if "integrity" in node:
                _verify_node_integrity(rel_path, data, node["integrity"])

    def _rebuild_node(
        self,
        node: dict[str, object],
        prefix: str,
        current_offset: int,
        packed_chunks: list[bytes],
    ) -> tuple[dict[str, object], int]:
        files_obj = node.get("files")
        if isinstance(files_obj, dict):
            rebuilt_files: dict[str, object] = {}
            for name in sorted(files_obj.keys()):
                child = files_obj[name]
                if not isinstance(child, dict):
                    raise AsarError(f"Invalid child node under {prefix or '<root>'}/{name}")
                child_path = f"{prefix}/{name}" if prefix else str(name)
                rebuilt_child, current_offset = self._rebuild_node(
                    child,
                    child_path,
                    current_offset,
                    packed_chunks,
                )
                rebuilt_files[str(name)] = rebuilt_child
            rebuilt_dir = copy.deepcopy(node)
            rebuilt_dir["files"] = rebuilt_files
            return rebuilt_dir, current_offset

        rebuilt_leaf = copy.deepcopy(node)
        if bool(rebuilt_leaf.get("unpacked", False)):
            rebuilt_leaf.pop("offset", None)
            return rebuilt_leaf, current_offset

        data = self._files[prefix]
        rebuilt_leaf["size"] = len(data)
        rebuilt_leaf["offset"] = str(current_offset)
        packed_chunks.append(data)
        return rebuilt_leaf, current_offset + len(data)

    def write_to(self, dest_path: Path) -> None:
        """Chromium Pickle 4B 境界整合と連続オフセット再計算を行い ASAR を書き出す。"""
        target = Path(dest_path)
        packed_chunks: list[bytes] = []
        rebuilt_header, _ = self._rebuild_node(self._header, "", 0, packed_chunks)

        header_bytes = json.dumps(
            rebuilt_header,
            separators=(",", ":"),
            ensure_ascii=False,
        ).encode("utf-8")
        str_len = len(header_bytes)
        align_pad = (4 - (str_len % 4)) % 4
        p3 = 4 + str_len + align_pad
        p2 = 4 + p3
        p1 = 4

        prefix_bytes = struct.pack("<IIII", p1, p2, p3, str_len)
        pad_bytes = b"\x00" * align_pad

        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("wb") as fp:
            fp.write(prefix_bytes)
            fp.write(header_bytes)
            if pad_bytes:
                fp.write(pad_bytes)
            for chunk in packed_chunks:
                fp.write(chunk)
