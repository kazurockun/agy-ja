"""Tests for agy_ja.asar."""

from __future__ import annotations

import hashlib
import json
import struct
from pathlib import Path

import pytest

from agy_ja.asar import (
    ASAR_BLOCK_SIZE,
    AsarArchive,
    AsarError,
    AsarIntegrityError,
    compute_integrity,
)
from agy_ja.locator import resolve_asar_path


def _find_real_asar_path() -> Path | None:
    try:
        return resolve_asar_path()
    except FileNotFoundError:
        return None


def _insert_tree_node(
    tree: dict[str, object],
    rel_path: str,
    node: dict[str, object],
) -> None:
    parts = rel_path.split("/")
    current = tree
    for part in parts[:-1]:
        files_map = current.setdefault("files", {})
        assert isinstance(files_map, dict)
        next_node = files_map.setdefault(part, {"files": {}})
        assert isinstance(next_node, dict)
        current = next_node
    leaf_files = current.setdefault("files", {})
    assert isinstance(leaf_files, dict)
    leaf_files[parts[-1]] = node


def _build_raw_asar(
    specs: list[tuple[str, bytes | None, dict[str, object]]],
) -> tuple[bytes, dict[str, object], int]:
    """Build raw ASAR binary from scratch for testing independently of write_to."""
    header: dict[str, object] = {"files": {}}
    chunks: list[bytes] = []
    offset = 0

    for rel_path, data, extra in specs:
        node: dict[str, object] = dict(extra)
        if node.get("unpacked"):
            if data is not None:
                node.setdefault("size", len(data))
                node.setdefault("integrity", compute_integrity(data))
        else:
            assert data is not None
            node["size"] = len(data)
            node["offset"] = str(offset)
            node.setdefault("integrity", compute_integrity(data))
            chunks.append(data)
            offset += len(data)
        _insert_tree_node(header, rel_path, node)

    header_bytes = json.dumps(header, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    str_len = len(header_bytes)
    align_pad = (4 - (str_len % 4)) % 4
    p3 = 4 + str_len + align_pad
    p2 = 4 + p3
    p1 = 4
    raw = (
        struct.pack("<IIII", p1, p2, p3, str_len)
        + header_bytes
        + (b"\x00" * align_pad)
        + b"".join(chunks)
    )
    return raw, header, str_len


def _parse_raw_asar_header(raw: bytes) -> tuple[int, int, int, int, dict[str, object], int]:
    p1, p2, p3, str_len = struct.unpack("<IIII", raw[:16])
    data_offset = 8 + p2
    header_obj = json.loads(raw[16 : 16 + str_len].decode("utf-8"))
    return p1, p2, p3, str_len, header_obj, data_offset


def _get_node(header: dict[str, object], rel_path: str) -> dict[str, object]:
    cur = header
    for part in rel_path.split("/"):
        files_map = cur["files"]
        assert isinstance(files_map, dict)
        nxt = files_map[part]
        assert isinstance(nxt, dict)
        cur = nxt
    return cur


def _collect_packed_layout(
    node: dict[str, object],
    prefix: str = "",
) -> list[tuple[str, int, int]]:
    out: list[tuple[str, int, int]] = []
    files_map = node.get("files")
    if isinstance(files_map, dict):
        for key, child in files_map.items():
            assert isinstance(child, dict)
            child_path = f"{prefix}/{key}" if prefix else str(key)
            out.extend(_collect_packed_layout(child, child_path))
        return out
    if not node.get("unpacked"):
        assert isinstance(node["offset"], str)
        assert isinstance(node["size"], int)
        out.append((prefix, int(node["offset"]), node["size"]))
    return out


def test_compute_integrity_empty_exact_and_multiblock() -> None:
    empty = compute_integrity(b"")
    empty_hash = hashlib.sha256(b"").hexdigest()
    assert empty == {
        "algorithm": "SHA256",
        "hash": empty_hash,
        "blockSize": ASAR_BLOCK_SIZE,
        "blocks": [empty_hash],
    }

    exact_one_block = b"a" * ASAR_BLOCK_SIZE
    one_info = compute_integrity(exact_one_block)
    assert one_info["blockSize"] == 4_194_304
    assert one_info["blocks"] == [hashlib.sha256(exact_one_block).hexdigest()]

    over_4mib = b"b" * ASAR_BLOCK_SIZE + b"c" * 100
    multi_info = compute_integrity(over_4mib)
    assert multi_info["hash"] == hashlib.sha256(over_4mib).hexdigest()
    assert multi_info["blocks"] == [
        hashlib.sha256(b"b" * ASAR_BLOCK_SIZE).hexdigest(),
        hashlib.sha256(b"c" * 100).hexdigest(),
    ]


@pytest.mark.parametrize("target_mod", [0, 1, 2, 3])
def test_roundtrip_all_4byte_alignment_remainders_and_special_nodes(
    tmp_path: Path,
    target_mod: int,
) -> None:
    large_data = b"X" * ASAR_BLOCK_SIZE + b"Y" * 100
    base_specs: list[tuple[str, bytes | None, dict[str, object]]] = [
        ("package.json", b'{"name":"demo","version":"1.0.0"}', {}),
        ("empty.txt", b"", {}),
        ("dist/main.js", b"console.log('main');\n", {}),
        ("dist/nested/preload.js", b"console.log('preload');\n", {}),
        ("bin/tool.sh", b"#!/bin/sh\necho ok\n", {"executable": True}),
        ("blobs/large.bin", large_data, {}),
        (
            "node_modules/native/mod.node",
            b"unpacked-binary-content",
            {"unpacked": True, "customFlag": "keep-me"},
        ),
    ]

    # Adjust filler file name length until JSON UTF-8 byte length % 4 == target_mod.
    chosen_specs = list(base_specs)
    chosen_raw = b""
    chosen_str_len = -1
    for pad_len in range(1, 16):
        candidate = [*base_specs, (f"pad_{'x' * pad_len}.txt", b"ok", {})]
        raw_bytes, _, str_len = _build_raw_asar(candidate)
        if str_len % 4 == target_mod:
            chosen_specs = candidate
            chosen_raw = raw_bytes
            chosen_str_len = str_len
            break

    assert chosen_str_len % 4 == target_mod

    src_asar = tmp_path / f"src_mod_{target_mod}.asar"
    src_asar.write_bytes(chosen_raw)

    archive = AsarArchive.from_file(src_asar)
    archive.verify_integrity()

    assert archive.stats() == {
        "total_files": 8,
        "packed_files": 7,
        "unpacked_files": 1,
        "executable_files": 1,
    }
    assert archive.has_file("dist/nested/preload.js")
    assert archive.has_file("dist\\nested\\preload.js")
    assert archive.has_file("/package.json")
    assert archive.has_file("./empty.txt")
    assert archive.has_file("node_modules/native/mod.node")
    assert not archive.has_file("dist")
    assert not archive.has_file("../outside")
    assert not archive.has_file("missing.txt")

    assert archive.is_unpacked("node_modules/native/mod.node") is True
    assert archive.is_unpacked("dist/main.js") is False
    assert archive.read_bytes("empty.txt") == b""
    assert archive.read_bytes("blobs/large.bin") == large_data
    assert archive.read_text("dist\\main.js") == "console.log('main');\n"

    with pytest.raises(AsarError):
        archive.read_bytes("node_modules/native/mod.node")
    with pytest.raises(AsarError):
        archive.read_text("node_modules/native/mod.node")
    with pytest.raises(AsarError):
        archive.set_bytes("node_modules/native/mod.node", b"nope")
    with pytest.raises(AsarError):
        archive.set_text("missing.js", "nope")
    with pytest.raises(AsarError):
        archive.read_bytes("dist")
    with pytest.raises(AsarError):
        archive.is_unpacked("missing.js")

    dst_asar = tmp_path / f"dst_mod_{target_mod}.asar"
    archive.write_to(dst_asar)

    dst_raw = dst_asar.read_bytes()
    p1, p2, p3, out_str_len, out_header, out_data_offset = _parse_raw_asar_header(dst_raw)
    expected_pad = (4 - (out_str_len % 4)) % 4
    assert p1 == 4
    assert p3 == 4 + out_str_len + expected_pad
    assert p2 == 4 + p3
    assert dst_raw[16 + out_str_len : out_data_offset] == b"\x00" * expected_pad

    reloaded = AsarArchive.from_file(dst_asar)
    reloaded.verify_integrity()
    assert reloaded.list_files() == sorted(rel for rel, _, _ in chosen_specs)
    assert reloaded.read_bytes("blobs/large.bin") == large_data
    assert reloaded.read_bytes("empty.txt") == b""

    large_node = _get_node(out_header, "blobs/large.bin")
    large_integrity = large_node["integrity"]
    assert isinstance(large_integrity, dict)
    assert isinstance(large_integrity["blocks"], list)
    assert len(large_integrity["blocks"]) == 2


def test_replace_files_preserves_attributes_and_contiguous_offsets(tmp_path: Path) -> None:
    specs: list[tuple[str, bytes | None, dict[str, object]]] = [
        ("package.json", b'{"name":"app","main":"dist/main.js"}', {}),
        ("dist/main.js", b"console.log('v1');", {}),
        ("bin/runner.sh", b"echo v1", {"executable": True}),
        ("empty.dat", b"", {}),
        ("native/ext.dll", b"dll-placeholder", {"unpacked": True, "mode": "755"}),
    ]
    raw, _, _ = _build_raw_asar(specs)
    src_path = tmp_path / "app.asar"
    src_path.write_bytes(raw)

    archive = AsarArchive.from_file(src_path)
    new_main = "console.log('日本語訳付き v2');\n".encode()
    new_runner = b"#!/usr/bin/env bash\necho updated runner with longer payload\n"
    archive.set_bytes("dist\\main.js", new_main)
    archive.set_text("bin/runner.sh", new_runner.decode("utf-8"))

    out_path = tmp_path / "out" / "patched.asar"
    archive.write_to(out_path)

    out_raw = out_path.read_bytes()
    p1, p2, p3, str_len, out_header, data_offset = _parse_raw_asar_header(out_raw)
    assert p1 == 4
    assert p2 == p3 + 4
    assert p3 == 4 + str_len + ((4 - (str_len % 4)) % 4)
    assert data_offset == 8 + p2

    # Check offset continuity & zero-gap coverage across all packed files.
    layout = _collect_packed_layout(out_header)
    layout.sort(key=lambda item: item[1])
    expected_offset = 0
    for _, offset, size in layout:
        assert offset == expected_offset
        expected_offset += size
    assert data_offset + expected_offset == len(out_raw)

    # Check updated integrity & size + preserved executable & unpacked attributes.
    main_node = _get_node(out_header, "dist/main.js")
    assert main_node["size"] == len(new_main)
    assert main_node["integrity"] == compute_integrity(new_main)

    runner_node = _get_node(out_header, "bin/runner.sh")
    assert runner_node["executable"] is True
    assert runner_node["size"] == len(new_runner)
    assert runner_node["integrity"] == compute_integrity(new_runner)

    unpacked_node = _get_node(out_header, "native/ext.dll")
    assert unpacked_node["unpacked"] is True
    assert unpacked_node["mode"] == "755"
    assert "offset" not in unpacked_node

    reloaded = AsarArchive.from_file(out_path)
    reloaded.verify_integrity()
    assert reloaded.read_bytes("dist/main.js") == new_main
    assert reloaded.read_bytes("bin/runner.sh") == new_runner
    assert reloaded.read_bytes("empty.dat") == b""
    assert reloaded.stats() == {
        "total_files": 5,
        "packed_files": 4,
        "unpacked_files": 1,
        "executable_files": 1,
    }


def test_corrupted_headers_and_integrity_tampering_errors(tmp_path: Path) -> None:
    valid_raw, valid_header, valid_str_len = _build_raw_asar(
        [("a.txt", b"hello-world", {}), ("b.txt", b"second-file", {})]
    )

    # 1. Too short (< 16 bytes)
    short_file = tmp_path / "short.asar"
    short_file.write_bytes(b"\x04\x00\x00\x00")
    with pytest.raises(AsarError):
        AsarArchive.from_file(short_file)

    # 2. Invalid p1 (!= 4)
    bad_p1 = bytearray(valid_raw)
    struct.pack_into("<I", bad_p1, 0, 8)
    bad_p1_path = tmp_path / "bad_p1.asar"
    bad_p1_path.write_bytes(bytes(bad_p1))
    with pytest.raises(AsarError):
        AsarArchive.from_file(bad_p1_path)

    # 3. Invalid p2 != p3 + 4
    bad_p2 = bytearray(valid_raw)
    struct.pack_into("<I", bad_p2, 4, struct.unpack("<I", bad_p2[4:8])[0] + 4)
    bad_p2_path = tmp_path / "bad_p2.asar"
    bad_p2_path.write_bytes(bytes(bad_p2))
    with pytest.raises(AsarError):
        AsarArchive.from_file(bad_p2_path)

    # 4. Misaligned p3 ((p3 - 4) % 4 != 0)
    bad_p3 = bytearray(valid_raw)
    _, _, orig_p3, _ = struct.unpack("<IIII", bad_p3[:16])
    struct.pack_into("<II", bad_p3, 4, orig_p3 + 5, orig_p3 + 1)
    bad_p3_path = tmp_path / "bad_p3.asar"
    bad_p3_path.write_bytes(bytes(bad_p3))
    with pytest.raises(AsarError):
        AsarArchive.from_file(bad_p3_path)

    # 5. Truncated header / data region
    trunc_hdr = tmp_path / "trunc_hdr.asar"
    trunc_hdr.write_bytes(valid_raw[: 16 + max(1, valid_str_len // 2)])
    with pytest.raises(AsarError):
        AsarArchive.from_file(trunc_hdr)

    trunc_data = tmp_path / "trunc_data.asar"
    trunc_data.write_bytes(valid_raw[:-1])
    with pytest.raises(AsarError):
        AsarArchive.from_file(trunc_data)

    # 6. Invalid JSON inside properly framed header
    bad_json_bytes = b"{not-valid-json"
    bad_len = len(bad_json_bytes)
    bad_pad = (4 - (bad_len % 4)) % 4
    bad_p3_val = 4 + bad_len + bad_pad
    bad_json_path = tmp_path / "bad_json.asar"
    bad_json_path.write_bytes(
        struct.pack("<IIII", 4, 4 + bad_p3_val, bad_p3_val, bad_len)
        + bad_json_bytes
        + (b"\x00" * bad_pad)
    )
    with pytest.raises(AsarError):
        AsarArchive.from_file(bad_json_path)

    # 7. Data out-of-bounds offset in JSON header
    oob_header = json.loads(json.dumps(valid_header))
    oob_header["files"]["a.txt"]["size"] = 99999
    oob_bytes = json.dumps(oob_header, separators=(",", ":")).encode("utf-8")
    oob_pad = (4 - (len(oob_bytes) % 4)) % 4
    oob_p3 = 4 + len(oob_bytes) + oob_pad
    oob_path = tmp_path / "oob.asar"
    oob_path.write_bytes(
        struct.pack("<IIII", 4, 4 + oob_p3, oob_p3, len(oob_bytes))
        + oob_bytes
        + (b"\x00" * oob_pad)
        + b"hello-worldsecond-file"
    )
    with pytest.raises(AsarError):
        AsarArchive.from_file(oob_path)

    # 8. Tampered file content -> AsarIntegrityError
    tampered_data = bytearray(valid_raw)
    tampered_data[-1] ^= 0xFF
    tampered_data_path = tmp_path / "tampered_data.asar"
    tampered_data_path.write_bytes(bytes(tampered_data))
    tampered_archive = AsarArchive.from_file(tampered_data_path)
    with pytest.raises(AsarIntegrityError):
        tampered_archive.verify_integrity()

    # 9. Tampered block hash -> AsarIntegrityError
    bad_hash_hdr = json.loads(json.dumps(valid_header))
    bad_hash_hdr["files"]["a.txt"]["integrity"]["blocks"][0] = "0" * 64
    bh_bytes = json.dumps(bad_hash_hdr, separators=(",", ":")).encode("utf-8")
    bh_pad = (4 - (len(bh_bytes) % 4)) % 4
    bh_p3 = 4 + len(bh_bytes) + bh_pad
    bh_path = tmp_path / "tampered_block_hash.asar"
    bh_path.write_bytes(
        struct.pack("<IIII", 4, 4 + bh_p3, bh_p3, len(bh_bytes))
        + bh_bytes
        + (b"\x00" * bh_pad)
        + b"hello-worldsecond-file"
    )
    bh_archive = AsarArchive.from_file(bh_path)
    with pytest.raises(AsarIntegrityError):
        bh_archive.verify_integrity()

    # 10. Tampered overall hash -> AsarIntegrityError
    bad_overall_hdr = json.loads(json.dumps(valid_header))
    bad_overall_hdr["files"]["a.txt"]["integrity"]["hash"] = "f" * 64
    bo_bytes = json.dumps(bad_overall_hdr, separators=(",", ":")).encode("utf-8")
    bo_pad = (4 - (len(bo_bytes) % 4)) % 4
    bo_p3 = 4 + len(bo_bytes) + bo_pad
    bo_path = tmp_path / "tampered_overall_hash.asar"
    bo_path.write_bytes(
        struct.pack("<IIII", 4, 4 + bo_p3, bo_p3, len(bo_bytes))
        + bo_bytes
        + (b"\x00" * bo_pad)
        + b"hello-worldsecond-file"
    )
    bo_archive = AsarArchive.from_file(bo_path)
    with pytest.raises(AsarIntegrityError):
        bo_archive.verify_integrity()

    # 11. p3 < str_len + 4 and missing root 'files'
    small_p3_path = tmp_path / "small_p3.asar"
    small_p3_path.write_bytes(
        struct.pack("<IIII", 4, 4 + valid_str_len, valid_str_len, valid_str_len)
        + b"{}" * (valid_str_len // 2 + 1)
    )
    with pytest.raises(AsarError):
        AsarArchive.from_file(small_p3_path)

    no_files_bytes = b'{"not_files":{}}'
    nf_pad = (4 - (len(no_files_bytes) % 4)) % 4
    nf_p3 = 4 + len(no_files_bytes) + nf_pad
    no_files_path = tmp_path / "no_files.asar"
    no_files_path.write_bytes(
        struct.pack("<IIII", 4, 4 + nf_p3, nf_p3, len(no_files_bytes))
        + no_files_bytes
        + (b"\x00" * nf_pad)
    )
    with pytest.raises(AsarError):
        AsarArchive.from_file(no_files_path)


def test_archive_without_integrity_verifies_and_populates_on_set(tmp_path: Path) -> None:
    header = {"files": {"plain.txt": {"size": 5, "offset": "0"}}}
    header_bytes = json.dumps(header, separators=(",", ":")).encode("utf-8")
    pad = (4 - (len(header_bytes) % 4)) % 4
    p3 = 4 + len(header_bytes) + pad
    raw = (
        struct.pack("<IIII", 4, 4 + p3, p3, len(header_bytes))
        + header_bytes
        + (b"\x00" * pad)
        + b"hello"
    )
    src = tmp_path / "legacy.asar"
    src.write_bytes(raw)

    archive = AsarArchive.from_file(src)
    archive.verify_integrity()
    assert archive.read_text("plain.txt") == "hello"

    archive.set_text("plain.txt", "updated")
    out = tmp_path / "updated.asar"
    archive.write_to(out)

    _, _, _, _, out_header, _ = _parse_raw_asar_header(out.read_bytes())
    node = _get_node(out_header, "plain.txt")
    assert node["integrity"] == compute_integrity(b"updated")


def test_real_antigravity_app_asar_readonly(tmp_path: Path) -> None:
    real_asar_path = _find_real_asar_path()
    if real_asar_path is None:
        pytest.skip("Real Antigravity app.asar not present")

    archive = AsarArchive.from_file(real_asar_path)
    st = archive.stats()
    assert st["packed_files"] > 0
    assert st["unpacked_files"] > 0
    assert st["executable_files"] > 0
    assert st["total_files"] == st["packed_files"] + st["unpacked_files"]

    archive.verify_integrity()

    pkg = json.loads(archive.read_text("package.json"))
    assert isinstance(pkg, dict)
    assert isinstance(pkg.get("main"), str)

    # Repack to temporary path only (never touch real_asar_path) and verify round-trip fidelity.
    repacked_path = tmp_path / "repacked_copy.asar"
    archive.write_to(repacked_path)
    repacked = AsarArchive.from_file(repacked_path)
    repacked.verify_integrity()
    assert repacked.stats() == st
    assert repacked.read_text("package.json") == archive.read_text("package.json")
