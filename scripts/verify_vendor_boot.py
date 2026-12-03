#!/usr/bin/env python3
"""Verify compiled Boot Header v3 vendor_boot.img for Xiaomi Redmi 12 4G (fire)."""

from __future__ import annotations

import argparse
from collections import deque
import gzip
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import tempfile
from typing import Any

import prepare_prebuilts

MAX_VENDOR_BOOT_SIZE = 67108864  # 64 MiB partition limit
MAX_VENDOR_RAMDISK_SIZE = 63500000  # Leaves headroom for ~3.4 MiB boot_a ramdisk under 64 MiB LK limit
MAX_DTB_SIZE = 1048576  # 1 MiB
EXPECTED_HEADER_VERSION = 3
EXPECTED_PAGE_SIZE = 4096

VENDOR_BOOT_MAGIC = b"VNDRBOOT"
HEADER_V3_FMT = "<8sIIIII2048sI16sIIQ"
HEADER_V3_MIN_SIZE = struct.calcsize(HEADER_V3_FMT)

LZ4_LEGACY_MAGIC = b"\x02\x21\x4c\x18"
LZ4_FRAME_MAGIC = b"\x04\x22\x4d\x18"
GZIP_MAGIC = b"\x1f\x8b"
CPIO_NEWC_MAGIC = b"070701"

NEEDED_RE = re.compile(r"\(NEEDED\)\s+Shared library:\s+\[([^\]]+)\]")

REQUIRED_FILES: tuple[str, ...] = (
    "first_stage_ramdisk/fstab.mt6768",
    "lib/modules/modules.load",
    "lib/modules/modules.load.recovery",
    "vendor/firmware/focaltech_8725_fw.bin",
    "vendor/firmware/focaltech_8725_2_fw.bin",
    "vendor/firmware/focaltech_ts_fw_.bin",
    "vendor/firmware/novatek_ts_fw.bin",
    "vendor/firmware/novatek_ts_mp.bin",
    "vendor/firmware/remoteproc_scp",
    "system/bin/teei_daemon",
    "vendor/bin/bp_kmsetkey_ca",
    "vendor/bin/hw/android.hardware.keymaster@4.1-service.beanpod",
    "vendor/bin/hw/android.hardware.gatekeeper-service.beanpod",
    "vendor/thh/ta/08030000000000000000000000000000.ta",
    "system/bin/recovery",
    "system/etc/recovery.fstab",
    "system/etc/twrp.flags",
    "init.recovery.mt6768.rc",
    "init.microtrust.rc",
    "init.recovery.usb.rc",
)

REQUIRED_RECOVERY_MODULES: tuple[str, ...] = (
    "mediatek-drm.ko",
    "dsi_panel-m19a-42-03-0c-dsc-vdo.ko",
    "fts_8720.ko",
    "nt36672c_spi.ko",
    "xiaomi_touch.ko",
    "regulator-vibrator.ko",
    "flashlights-aw3641e.ko",
    "isee.ko",
    "mcDrvModule.ko",
)

BEANPOD_BINARIES: tuple[str, ...] = (
    "system/bin/teei_daemon",
    "vendor/bin/bp_kmsetkey_ca",
    "vendor/bin/hw/android.hardware.keymaster@4.1-service.beanpod",
    "vendor/bin/hw/android.hardware.gatekeeper-service.beanpod",
)

APEX_BIONIC_LIBS = {"libc.so", "libm.so", "libdl.so", "libdl_android.so"}
LIB_SEARCH_DIRS = (
    "system/lib64",
    "system/lib64/bootstrap",
    "vendor/lib64",
    "vendor/lib64/hw",
    "lib64",
)


def _align_up(value: int, align: int) -> int:
    if align <= 0:
        raise ValueError(f"Invalid alignment: {align}")
    return ((value + align - 1) // align) * align


def parse_vendor_boot_header(image_path: Path) -> dict[str, Any]:
    """Parse Boot Header v3/v4 fields from a vendor_boot.img file."""
    file_size = image_path.stat().st_size
    with image_path.open("rb") as fh:
        raw = fh.read(HEADER_V3_MIN_SIZE)
    if len(raw) < HEADER_V3_MIN_SIZE:
        raise ValueError(f"Image too small ({file_size} bytes) to contain vendor_boot header")

    (
        magic,
        header_version,
        page_size,
        kernel_addr,
        ramdisk_addr,
        vendor_ramdisk_size,
        cmdline_raw,
        tags_addr,
        name_raw,
        header_size,
        dtb_size,
        dtb_addr,
    ) = struct.unpack(HEADER_V3_FMT, raw)

    if magic != VENDOR_BOOT_MAGIC:
        raise ValueError(f"Invalid vendor_boot magic {magic!r}, expected {VENDOR_BOOT_MAGIC!r}")
    if page_size == 0:
        raise ValueError("Invalid page_size 0 in vendor_boot header")

    effective_hdr_size = header_size if header_size >= HEADER_V3_MIN_SIZE else HEADER_V3_MIN_SIZE
    ramdisk_offset = _align_up(effective_hdr_size, page_size)
    dtb_offset = ramdisk_offset + _align_up(vendor_ramdisk_size, page_size)

    return {
        "file_size": file_size,
        "header_version": header_version,
        "page_size": page_size,
        "kernel_addr": kernel_addr,
        "ramdisk_addr": ramdisk_addr,
        "vendor_ramdisk_size": vendor_ramdisk_size,
        "cmdline": cmdline_raw.split(b"\x00", 1)[0].decode("utf-8", errors="replace"),
        "tags_addr": tags_addr,
        "name": name_raw.split(b"\x00", 1)[0].decode("utf-8", errors="replace"),
        "header_size": header_size,
        "dtb_size": dtb_size,
        "dtb_addr": dtb_addr,
        "ramdisk_offset": ramdisk_offset,
        "dtb_offset": dtb_offset,
    }


def _decompress_ramdisk(payload: bytes) -> tuple[bytes, str]:
    if payload.startswith(LZ4_LEGACY_MAGIC) or payload.startswith(LZ4_FRAME_MAGIC):
        lz4_bin = shutil.which("lz4")
        if not lz4_bin:
            raise RuntimeError("lz4 binary is required to decompress LZ4 vendor_ramdisk")
        proc = subprocess.run([lz4_bin, "-d", "-c"], input=payload, capture_output=True)
        if proc.returncode != 0:
            raise RuntimeError(f"lz4 decompression failed: {proc.stderr.decode('utf-8', errors='replace')}")
        return proc.stdout, "lz4"
    if payload.startswith(GZIP_MAGIC):
        return gzip.decompress(payload), "gzip"
    if payload.startswith(CPIO_NEWC_MAGIC):
        return payload, "raw"
    raise ValueError(f"Unsupported vendor_ramdisk format (magic {payload[:8]!r})")


def _safe_relpath(raw_name: str) -> Path | None:
    cleaned = raw_name.lstrip("/")
    if not cleaned or cleaned == ".":
        return None
    parts = [p for p in Path(cleaned).parts if p not in ("", ".")]
    if not parts or any(p == ".." for p in parts):
        raise ValueError(f"Unsafe CPIO path traversal entry: {raw_name!r}")
    return Path(*parts)


def _unpack_cpio_newc(cpio_bytes: bytes, out_dir: Path) -> list[str]:
    extracted: list[str] = []
    pos = 0
    total = len(cpio_bytes)

    while pos < total:
        while pos < total and cpio_bytes[pos : pos + 1] == b"\x00":
            pos += 1
        if pos >= total:
            break
        if pos + 110 > total or cpio_bytes[pos : pos + 6] != CPIO_NEWC_MAGIC:
            raise ValueError(f"Invalid CPIO newc header at offset {pos}: {cpio_bytes[pos:pos + 16]!r}")

        hdr = cpio_bytes[pos : pos + 110].decode("ascii")
        mode = int(hdr[14:22], 16)
        filesize = int(hdr[54:62], 16)
        namesize = int(hdr[94:102], 16)

        name_start = pos + 110
        name_end = name_start + namesize
        if name_end > total:
            raise ValueError(f"Truncated CPIO entry name at offset {pos}")
        name = cpio_bytes[name_start:name_end].rstrip(b"\x00").decode("utf-8", errors="replace")

        data_start = _align_up(name_end, 4)
        data_end = data_start + filesize
        if data_end > total:
            raise ValueError(f"Truncated CPIO entry data for {name!r}")
        data = cpio_bytes[data_start:data_end]
        pos = _align_up(data_end, 4)

        if name == "TRAILER!!!":
            continue

        rel = _safe_relpath(name)
        if rel is None:
            continue

        dest = out_dir / rel
        file_type = mode & 0o170000
        if file_type == 0o040000:
            dest.mkdir(parents=True, exist_ok=True)
        elif file_type == 0o120000:
            dest.parent.mkdir(parents=True, exist_ok=True)
            if os.path.lexists(dest):
                if dest.is_dir() and not dest.is_symlink():
                    shutil.rmtree(dest)
                else:
                    dest.unlink()
            os.symlink(data.decode("utf-8", errors="replace"), dest)
            extracted.append(rel.as_posix())
        elif file_type == 0o100000:
            dest.parent.mkdir(parents=True, exist_ok=True)
            if dest.is_symlink():
                dest.unlink()
            dest.write_bytes(data)
            dest.chmod(mode & 0o777)
            extracted.append(rel.as_posix())

    return extracted


def extract_vendor_ramdisk(image_path: Path, out_dir: Path) -> dict[str, Any]:
    """Extract vendor_ramdisk from a vendor_boot.img into out_dir."""
    header = parse_vendor_boot_header(image_path)
    ramdisk_offset = header["ramdisk_offset"]
    ramdisk_size = header["vendor_ramdisk_size"]

    if ramdisk_offset + ramdisk_size > header["file_size"]:
        raise ValueError(
            f"Truncated vendor_boot image: ramdisk ends at {ramdisk_offset + ramdisk_size}, "
            f"file size is {header['file_size']}"
        )

    with image_path.open("rb") as fh:
        fh.seek(ramdisk_offset)
        payload = fh.read(ramdisk_size)

    cpio_bytes, compression = _decompress_ramdisk(payload)
    out_dir.mkdir(parents=True, exist_ok=True)
    entries = _unpack_cpio_newc(cpio_bytes, out_dir)
    return {
        "header": header,
        "compression": compression,
        "cpio_size": len(cpio_bytes),
        "entry_count": len(entries),
    }


def _resolve_library(root_dir: Path, lib_name: str) -> tuple[bool, Path | None]:
    """Return (found, resolved_file_path_if_regular) for a DT_NEEDED library."""
    for rel_dir in LIB_SEARCH_DIRS:
        cand = root_dir / rel_dir / lib_name
        if cand.is_file() and not cand.is_symlink():
            return True, cand
        if cand.is_symlink():
            target = os.readlink(cand)
            if lib_name in APEX_BIONIC_LIBS and target.startswith("/apex/"):
                return True, None
            resolved = (root_dir / target.lstrip("/")) if target.startswith("/") else (cand.parent / target)
            if resolved.is_file():
                return True, resolved
            if os.path.lexists(resolved):
                return True, None
    return False, None


def _read_dt_needed(elf_path: Path, readelf_bin: str, env: dict[str, str]) -> list[str]:
    proc = subprocess.run([readelf_bin, "-d", str(elf_path)], env=env, capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError(f"readelf failed on {elf_path}: {proc.stderr.strip()}")
    return [m.group(1) for line in proc.stdout.splitlines() if (m := NEEDED_RE.search(line))]


def audit_elf_dependencies(root_dir: Path, binaries: list[str]) -> dict[str, list[str]]:
    """Transitively audit DT_NEEDED shared libraries for ELF binaries inside an unpacked ramdisk."""
    readelf_bin = shutil.which("readelf")
    if not readelf_bin:
        raise RuntimeError("readelf binary is required to audit ELF dependencies")

    results: dict[str, list[str]] = {}
    env = {**os.environ, "LC_ALL": "C"}

    for rel_bin in binaries:
        bin_path = root_dir / rel_bin
        if not bin_path.is_file():
            results[rel_bin] = [f"<missing binary: {rel_bin}>"]
            continue

        queue: deque[Path] = deque([bin_path])
        visited_paths: set[Path] = set()
        missing: list[str] = []
        seen_missing: set[str] = set()

        while queue:
            cur = queue.popleft()
            if cur in visited_paths:
                continue
            visited_paths.add(cur)
            try:
                needed_libs = _read_dt_needed(cur, readelf_bin, env)
            except RuntimeError as exc:
                missing.append(f"<{exc}>")
                continue

            for lib_name in needed_libs:
                found, lib_path = _resolve_library(root_dir, lib_name)
                if not found:
                    if lib_name not in seen_missing:
                        seen_missing.add(lib_name)
                        missing.append(lib_name)
                elif lib_path is not None and lib_path not in visited_paths:
                    queue.append(lib_path)

        results[rel_bin] = missing

    return results


def _read_module_list(path: Path) -> list[str]:
    return [
        Path(line.strip()).name
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]


def _check_scp_module(ramdisk_dir: Path) -> list[str]:
    scp_path = ramdisk_dir / "lib" / "modules" / "scp.ko"
    if not scp_path.is_file():
        return []
    raw = scp_path.read_bytes()
    if raw[:4] != prepare_prebuilts.ELF_MAGIC:
        return []
    try:
        sections = prepare_prebuilts.parse_elf64_sections(raw)
    except ValueError as exc:
        return [f"Invalid lib/modules/scp.ko ELF header: {exc}"]
    if ".init.text" not in sections:
        return []
    _idx, _type, init_off, init_sz, _info = sections[".init.text"]
    off = prepare_prebuilts.SCP_INIT_PATCH_OFFSET
    if off + 4 > init_sz or init_off + init_sz > len(raw):
        return [f"lib/modules/scp.ko .init.text unexpectedly truncated ({init_sz} bytes)"]
    insn = struct.unpack_from("<I", raw, init_off + off)[0]
    if insn != prepare_prebuilts.SCP_PATCHED_INSN:
        return [
            f"Unpatched lib/modules/scp.ko at .init.text+0x{off:x}: 0x{insn:08x} "
            f"(expected 0x{prepare_prebuilts.SCP_PATCHED_INSN:08x})"
        ]
    return []


def _check_hal_seclabels(ramdisk_dir: Path) -> list[str]:
    errors: list[str] = []
    boot_rc = ramdisk_dir / "system" / "etc" / "init" / "android.hardware.boot-service.default_recovery.rc"
    if boot_rc.is_file():
        txt = boot_rc.read_text(encoding="utf-8", errors="replace")
        if "hal_bootctl_default" in txt or "seclabel u:r:recovery:s0" not in txt:
            errors.append(
                f"{boot_rc.relative_to(ramdisk_dir)} must run under seclabel u:r:recovery:s0 (not hal_bootctl_default)"
            )

    health_rc = ramdisk_dir / "system" / "etc" / "init" / "android.hardware.health-service.example_recovery.rc"
    if health_rc.is_file():
        txt = health_rc.read_text(encoding="utf-8", errors="replace")
        if "hal_health_default" in txt or "seclabel u:r:recovery:s0" not in txt:
            errors.append(
                f"{health_rc.relative_to(ramdisk_dir)} must run under seclabel u:r:recovery:s0 (not hal_health_default)"
            )
    return errors


def _check_usb_rc_triggers(ramdisk_dir: Path) -> list[str]:
    usb_rc = ramdisk_dir / "init.recovery.usb.rc"
    if not usb_rc.is_file():
        return []
    errors: list[str] = []
    current_trigger = ""
    for line in usb_rc.read_text(encoding="utf-8", errors="replace").splitlines():
        stripped = line.strip()
        if stripped.startswith("on "):
            current_trigger = stripped
            continue
        if not stripped or stripped.startswith("#"):
            continue
        if "sys.usb.ffs.ready=1" in current_trigger and "UDC" in stripped and '"none"' in stripped:
            errors.append(f'init.recovery.usb.rc writes UDC "none" inside {current_trigger!r}')
    return errors


def _check_ld_config(ramdisk_dir: Path) -> list[str]:
    ld_cfg = ramdisk_dir / "system" / "etc" / "ld.config.txt"
    if not ld_cfg.is_file():
        return []
    txt = ld_cfg.read_text(encoding="utf-8", errors="replace")
    errors: list[str] = []
    if "dir.recovery = /vendor/bin" not in txt:
        errors.append("system/etc/ld.config.txt is missing dir.recovery = /vendor/bin for Beanpod services")
    if "/vendor/${LIB}" not in txt:
        errors.append("system/etc/ld.config.txt is missing /vendor/${LIB} search path for Beanpod services")
    return errors


def verify_vendor_boot(
    image_path: Path,
    expected_modules_load: Path | None = None,
    *,
    report_lines: list[str] | None = None,
) -> list[str]:
    """Validate Boot Header v3 fields, headroom, ramdisk files, kernel modules, init configs & transitive ELF deps."""
    errors: list[str] = []

    try:
        header = parse_vendor_boot_header(image_path)
    except Exception as exc:
        return [f"Failed to parse vendor_boot header: {exc}"]

    if header["file_size"] > MAX_VENDOR_BOOT_SIZE:
        errors.append(
            f"Image file size {header['file_size']} exceeds 64 MiB limit ({MAX_VENDOR_BOOT_SIZE} bytes)"
        )
    if header["vendor_ramdisk_size"] > MAX_VENDOR_RAMDISK_SIZE:
        errors.append(
            f"vendor_ramdisk size {header['vendor_ramdisk_size']} exceeds headroom limit "
            f"({MAX_VENDOR_RAMDISK_SIZE} bytes) for combined LK 64 MiB ramdisk buffer"
        )
    if header["header_version"] != EXPECTED_HEADER_VERSION:
        errors.append(
            f"Unexpected header_version={header['header_version']}, expected {EXPECTED_HEADER_VERSION}"
        )
    if header["page_size"] != EXPECTED_PAGE_SIZE:
        errors.append(f"Unexpected page_size={header['page_size']}, expected {EXPECTED_PAGE_SIZE}")
    if header["dtb_size"] <= 0 or header["dtb_size"] > MAX_DTB_SIZE:
        errors.append(f"Unexpected dtb_size={header['dtb_size']}, expected 1..{MAX_DTB_SIZE} bytes")

    if report_lines is not None:
        report_lines.extend(
            [
                f"Image: {image_path}",
                f"File size: {header['file_size']} / {MAX_VENDOR_BOOT_SIZE} bytes",
                f"Header version: {header['header_version']} | Page size: {header['page_size']}",
                f"Vendor ramdisk size: {header['vendor_ramdisk_size']} / {MAX_VENDOR_RAMDISK_SIZE} bytes | "
                f"DTB size: {header['dtb_size']} bytes",
            ]
        )

    with tempfile.TemporaryDirectory(prefix="verify_vboot_") as tmp_dir_str:
        ramdisk_dir = Path(tmp_dir_str)
        try:
            extract_info = extract_vendor_ramdisk(image_path, ramdisk_dir)
            if report_lines is not None:
                report_lines.append(
                    f"Ramdisk compression: {extract_info['compression']} | "
                    f"Unpacked CPIO: {extract_info['cpio_size']} bytes ({extract_info['entry_count']} entries)"
                )
        except Exception as exc:
            errors.append(f"Failed to extract vendor_ramdisk: {exc}")
            return errors

        for rel in REQUIRED_FILES:
            target = ramdisk_dir / rel
            if not (target.is_file() or target.is_symlink()):
                errors.append(f"Missing required ramdisk file: {rel}")

        mod_dir = ramdisk_dir / "lib" / "modules"
        normal_load_path = mod_dir / "modules.load"
        recovery_load_path = mod_dir / "modules.load.recovery"

        if normal_load_path.is_file():
            normal_mods = _read_module_list(normal_load_path)
            if expected_modules_load is not None:
                expected_mods = _read_module_list(expected_modules_load)
                if normal_mods != expected_mods:
                    errors.append(
                        f"lib/modules/modules.load differs from {expected_modules_load} "
                        f"({len(normal_mods)} vs {len(expected_mods)} modules)"
                    )
            for mod in normal_mods:
                if not (mod_dir / mod).is_file():
                    errors.append(f"Missing kernel module listed in modules.load: lib/modules/{mod}")

        if recovery_load_path.is_file():
            rec_mods = _read_module_list(recovery_load_path)
            rec_set = set(rec_mods)
            for req_mod in REQUIRED_RECOVERY_MODULES:
                if req_mod not in rec_set:
                    errors.append(f"Missing required recovery module in modules.load.recovery: {req_mod}")
            for mod in rec_mods:
                if not (mod_dir / mod).is_file():
                    errors.append(f"Missing kernel module listed in modules.load.recovery: lib/modules/{mod}")

        errors.extend(_check_scp_module(ramdisk_dir))
        errors.extend(_check_hal_seclabels(ramdisk_dir))
        errors.extend(_check_usb_rc_triggers(ramdisk_dir))
        errors.extend(_check_ld_config(ramdisk_dir))

        elf_bins = [
            b
            for b in BEANPOD_BINARIES
            if (ramdisk_dir / b).is_file() and (ramdisk_dir / b).read_bytes()[:4] == b"\x7fELF"
        ]
        if elf_bins:
            audit_map = audit_elf_dependencies(ramdisk_dir, elf_bins)
            for bin_rel, missing_libs in audit_map.items():
                if missing_libs:
                    errors.append(f"Missing shared libraries for {bin_rel}: {', '.join(missing_libs)}")
            if report_lines is not None:
                report_lines.append(f"Transitive ELF dependency audit checked {len(elf_bins)} Beanpod binaries.")

    return errors


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Verify compiled OrangeFox vendor_boot.img for Redmi 12 (fire)")
    parser.add_argument("image", type=Path, help="Path to vendor_boot.img")
    parser.add_argument(
        "--expected-modules-load",
        type=Path,
        default=None,
        help="Path to reference fire-kernel/vendor_ramdisk/modules.load",
    )
    parser.add_argument("--report", type=Path, default=None, help="Optional output path for verification report")
    args = parser.parse_args(argv)

    report_lines: list[str] = []
    errors = verify_vendor_boot(args.image, args.expected_modules_load, report_lines=report_lines)
    if errors:
        report_lines.append("STATUS: FAIL")
        report_lines.extend(f"ERROR: {err}" for err in errors)
    else:
        report_lines.append("STATUS: PASS")

    report_text = "\n".join(report_lines) + "\n"
    print(report_text, end="")
    if args.report is not None:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(report_text, encoding="utf-8")

    return 0 if not errors else 1


if __name__ == "__main__":
    raise SystemExit(main())
