"""Tests for scripts/pack_md1img.py."""

from __future__ import annotations

import hashlib
from pathlib import Path
import struct
import sys

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "scripts"))

import pack_md1img  # noqa: E402


def _make_vendor_boot_v3(ramdisk_addr: int = 0x47C80000, payload_pad: int = 8192) -> bytes:
    header_fmt = "<8sIIIII2048sI16sIIQ"
    buf = bytearray(payload_pad)
    struct.pack_into(
        header_fmt,
        buf,
        0,
        b"VNDRBOOT",
        3,
        4096,
        0x40080000,
        ramdisk_addr,
        1024,
        b"bootopt=64S3".ljust(2048, b"\x00"),
        0x4BC80000,
        b"".ljust(16, b"\x00"),
        2112,
        157672,
        0x4BC80000,
    )
    return bytes(buf)


def _make_stock_md1img() -> bytes:
    prefix = (b"MODEM_FIRMWARE_PART_" * ((63 * 1024 * 1024) // 20 + 1))[: 63 * 1024 * 1024]
    old_vb = _make_vendor_boot_v3().ljust(64 * 1024 * 1024, b"\x55")
    tail = (b"MTK_MD1IMG_FOOTER_" * ((1 * 1024 * 1024) // 18 + 1))[: 1 * 1024 * 1024]
    return prefix + old_vb + tail


def test_pack_md1img_splices_vendor_boot_preserving_prefix_and_tail(tmp_path: Path) -> None:
    stock = tmp_path / "stock_md1img.img"
    vb = tmp_path / "vendor_boot.img"
    out = tmp_path / "out_md1img.img"

    stock_bytes = _make_stock_md1img()
    vb_bytes = _make_vendor_boot_v3(payload_pad=16384)
    stock.write_bytes(stock_bytes)
    vb.write_bytes(vb_bytes)

    result = pack_md1img.pack_md1img(stock, vb, out)
    out_bytes = out.read_bytes()

    assert len(out_bytes) == 128 * 1024 * 1024
    assert out_bytes[: 63 * 1024 * 1024] == stock_bytes[: 63 * 1024 * 1024]
    assert out_bytes[127 * 1024 * 1024 :] == stock_bytes[127 * 1024 * 1024 :]
    assert out_bytes[63 * 1024 * 1024 : 63 * 1024 * 1024 + len(vb_bytes)] == vb_bytes
    assert out_bytes[63 * 1024 * 1024 + len(vb_bytes) : 127 * 1024 * 1024] == b"\x00" * (
        64 * 1024 * 1024 - len(vb_bytes)
    )
    assert result["sha256"] == hashlib.sha256(out_bytes).hexdigest()


def test_pack_md1img_refuses_in_place_overwrite_and_bad_sizes(tmp_path: Path) -> None:
    stock = tmp_path / "stock.img"
    vb = tmp_path / "vb.img"
    stock.write_bytes(_make_stock_md1img())
    vb.write_bytes(_make_vendor_boot_v3())

    with pytest.raises(ValueError, match="overwrite"):
        pack_md1img.pack_md1img(stock, vb, stock)

    bad_stock = tmp_path / "bad_stock.img"
    bad_stock.write_bytes(b"\x00" * 1024)
    with pytest.raises(ValueError, match="128 MiB"):
        pack_md1img.pack_md1img(bad_stock, vb, tmp_path / "o1.img")

    oversized_vb = tmp_path / "big_vb.img"
    oversized_vb.write_bytes(_make_vendor_boot_v3() + b"\x00" * (64 * 1024 * 1024))
    with pytest.raises(ValueError, match="64 MiB"):
        pack_md1img.pack_md1img(stock, oversized_vb, tmp_path / "o2.img")

    bad_ra_vb = tmp_path / "bad_ra_vb.img"
    bad_ra_vb.write_bytes(_make_vendor_boot_v3(ramdisk_addr=0x03A00000))
    with pytest.raises(ValueError, match="ramdisk_addr"):
        pack_md1img.pack_md1img(stock, bad_ra_vb, tmp_path / "o3.img")
