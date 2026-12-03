#!/usr/bin/env python3
"""Splice Boot Header v3 vendor_boot.img into MediaTek MT6768 md1img_a [63 MiB, 127 MiB)."""

from __future__ import annotations

import argparse
import hashlib
from pathlib import Path
import struct

VENDOR_BOOT_MAGIC = b"VNDRBOOT"
HEADER_V3_FMT = "<8sIIIII2048sI16sIIQ"
HEADER_V3_MIN_SIZE = struct.calcsize(HEADER_V3_FMT)
EXPECTED_HEADER_VERSION = 3
EXPECTED_RAMDISK_ADDR = 0x47C80000

MD1IMG_SIZE = 128 * 1024 * 1024
SPLICE_OFFSET = 63 * 1024 * 1024
SPLICE_SIZE = 64 * 1024 * 1024


def pack_md1img(stock_md1img: Path, vendor_boot_img: Path, out_md1img: Path) -> dict[str, int | str]:
    """Splice vendor_boot.img into a copy of stock_md1img at [63 MiB, 127 MiB)."""
    if out_md1img.resolve() == stock_md1img.resolve():
        raise ValueError(f"Refusing to overwrite stock md1img backup in-place: {stock_md1img}")

    stock_bytes = stock_md1img.read_bytes()
    if len(stock_bytes) != MD1IMG_SIZE:
        raise ValueError(
            f"Expected stock md1img size 128 MiB ({MD1IMG_SIZE} bytes), got {len(stock_bytes)} bytes"
        )

    vb_bytes = vendor_boot_img.read_bytes()
    if len(vb_bytes) < HEADER_V3_MIN_SIZE:
        raise ValueError(f"vendor_boot.img too small ({len(vb_bytes)} bytes)")
    if len(vb_bytes) > SPLICE_SIZE:
        raise ValueError(
            f"vendor_boot.img ({len(vb_bytes)} bytes) exceeds 64 MiB ({SPLICE_SIZE} bytes) slot"
        )

    (
        magic,
        header_version,
        _page_size,
        _kernel_addr,
        ramdisk_addr,
        _ramdisk_size,
        _cmdline,
        _tags_addr,
        _name,
        _header_size,
        _dtb_size,
        _dtb_addr,
    ) = struct.unpack_from(HEADER_V3_FMT, vb_bytes, 0)

    if magic != VENDOR_BOOT_MAGIC:
        raise ValueError(f"Invalid vendor_boot magic {magic!r}, expected {VENDOR_BOOT_MAGIC!r}")
    if header_version != EXPECTED_HEADER_VERSION:
        raise ValueError(f"Expected header_version={EXPECTED_HEADER_VERSION}, got {header_version}")
    if ramdisk_addr != EXPECTED_RAMDISK_ADDR:
        raise ValueError(
            f"Expected ramdisk_addr=0x{EXPECTED_RAMDISK_ADDR:x}, got 0x{ramdisk_addr:x}"
        )

    padded_vb = vb_bytes.ljust(SPLICE_SIZE, b"\x00")
    out_buf = bytearray(stock_bytes)
    out_buf[SPLICE_OFFSET : SPLICE_OFFSET + SPLICE_SIZE] = padded_vb

    if out_buf[:SPLICE_OFFSET] != stock_bytes[:SPLICE_OFFSET]:
        raise RuntimeError("Prefix [0, 63 MiB) verification failed after splice")
    if out_buf[SPLICE_OFFSET + SPLICE_SIZE :] != stock_bytes[SPLICE_OFFSET + SPLICE_SIZE :]:
        raise RuntimeError("Tail [127 MiB, 128 MiB) verification failed after splice")

    out_md1img.parent.mkdir(parents=True, exist_ok=True)
    out_bytes = bytes(out_buf)
    out_md1img.write_bytes(out_bytes)
    sha256 = hashlib.sha256(out_bytes).hexdigest()

    return {
        "md1img_size": len(out_bytes),
        "vendor_boot_size": len(vb_bytes),
        "sha256": sha256,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Splice OrangeFox Boot Header v3 vendor_boot.img into MediaTek fire md1img_a"
    )
    parser.add_argument("--stock-md1img", type=Path, required=True, help="Path to clean stock 128 MiB md1img_a backup")
    parser.add_argument("--vendor-boot", type=Path, required=True, help="Path to compiled vendor_boot.img (<= 64 MiB)")
    parser.add_argument("--output", type=Path, required=True, help="Destination 128 MiB md1img_a output path")
    args = parser.parse_args(argv)

    result = pack_md1img(args.stock_md1img, args.vendor_boot, args.output)
    print(
        f"Packed {args.output} ({result['md1img_size']} bytes, vendor_boot {result['vendor_boot_size']} bytes) | "
        f"SHA256: {result['sha256']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
