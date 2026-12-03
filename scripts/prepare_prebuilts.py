#!/usr/bin/env python3
"""Prepare trimmed DTB, patched recovery kernel modules, and Beanpod/touch blobs for Redmi 12 (fire)."""

from __future__ import annotations

import argparse
from pathlib import Path
import shutil
import struct
from typing import Iterable

FDT_MAGIC_BYTES = b"\xd0\x0d\xfe\xed"

ELF_MAGIC = b"\x7fELF"
ELFCLASS64 = 2
ELFDATA2LSB = 1
EM_AARCH64 = 183
SHT_RELA = 4

SCP_INIT_PATCH_OFFSET = 0x16D4
SCP_ORIG_INSN = 0x1400000D  # b 0x1708 (buggy scp_disabled cleanup)
SCP_PATCHED_INSN = 0x17FFFFF3  # b 0x16a0 (mov w0, wzr; return 0)

DEFAULT_RECOVERY_MODULE_TARGETS: list[str] = [
    "xiaomi_touch.ko",
    "fts_8720.ko",
    "nt36672c_spi.ko",
    "regulator-vibrator.ko",
    "flashlight.ko",
    "flashlights-aw3641e.ko",
]

SYSTEM_TEEI_EXECUTABLE = "bin/teei_daemon"

BEANPOD_VENDOR_EXECUTABLES: tuple[str, ...] = (
    "bin/bp_kmsetkey_ca",
    "bin/hw/android.hardware.keymaster@4.1-service.beanpod",
    "bin/hw/android.hardware.gatekeeper-service.beanpod",
)

BEANPOD_LIBRARIES: tuple[str, ...] = (
    "lib64/libTEECommon.so",
    "lib64/libteei_daemon_vfs.so",
    "lib64/libthha.so",
    "lib64/libkmsetkey.so",
    "lib64/hw/kmsetkey.beanpod.so",
)

OPTIONAL_BEANPOD_LIBRARIES: tuple[str, ...] = (
    "lib64/libimsg_log.so",
)

FIRMWARE_FILES: tuple[str, ...] = (
    "firmware/focaltech_8725_fw.bin",
    "firmware/focaltech_8725_2_fw.bin",
    "firmware/focaltech_ts_fw_.bin",
    "firmware/novatek_ts_fw.bin",
    "firmware/novatek_ts_mp.bin",
    "firmware/remoteproc_scp",
)

REQUIRED_KEYMASTER_TA = "08030000000000000000000000000000.ta"
MIN_TA_COUNT = 15


def trim_dtb_image(dtb_path: Path, out_path: Path | None = None) -> tuple[int, int]:
    """Trim trailing zero-padding and AVB footer from a single-FDT dtb.img."""
    data = dtb_path.read_bytes()
    if len(data) < 8 or data[:4] != FDT_MAGIC_BYTES:
        raise ValueError(f"Invalid FDT magic in {dtb_path}")

    totalsize = struct.unpack(">I", data[4:8])[0]
    if totalsize <= 0 or totalsize > len(data):
        raise ValueError(f"Invalid FDT totalsize {totalsize} in {dtb_path} (file size {len(data)})")

    tail = data[totalsize:]
    if FDT_MAGIC_BYTES in tail:
        raise ValueError(f"Unexpected second FDT header found in tail of {dtb_path}")

    dest = out_path if out_path is not None else dtb_path
    dest.write_bytes(data[:totalsize])
    return len(data), totalsize


def parse_elf64_sections(data: bytes) -> dict[str, tuple[int, int, int, int, int]]:
    """Parse ELF64 LE AArch64 section headers into name -> (idx, type, offset, size, info)."""
    if len(data) < 64 or data[:4] != ELF_MAGIC:
        raise ValueError("Not an ELF image")
    e_ident, _e_type, e_machine, _e_ver, _entry, _phoff, e_shoff, _flags, e_ehsize, _, _, e_shentsize, e_shnum, e_shstrndx = struct.unpack_from(
        "<16sHHIQQQIHHHHHH", data, 0
    )
    if e_ident[4] != ELFCLASS64 or e_ident[5] != ELFDATA2LSB or e_machine != EM_AARCH64:
        raise ValueError("Expected little-endian ELF64 AArch64 kernel module")
    if e_ehsize != 64 or e_shentsize != 64 or e_shoff == 0 or e_shoff + e_shnum * 64 > len(data):
        raise ValueError("Invalid ELF64 section header table")

    raw_sections = [
        struct.unpack_from("<IIQQQQIIQQ", data, e_shoff + idx * 64)
        for idx in range(e_shnum)
    ]
    if e_shstrndx >= len(raw_sections):
        raise ValueError("Invalid e_shstrndx in ELF64 header")

    shstr_off = raw_sections[e_shstrndx][4]
    shstr_sz = raw_sections[e_shstrndx][5]
    shstr = data[shstr_off : shstr_off + shstr_sz]

    sections: dict[str, tuple[int, int, int, int, int]] = {}
    for idx, (sh_name, sh_type, _flags, _addr, sh_off, sh_sz, _link, sh_info, _align, _entsz) in enumerate(raw_sections):
        if sh_name >= len(shstr):
            continue
        end = shstr.find(b"\x00", sh_name)
        name = (shstr[sh_name:end] if end != -1 else shstr[sh_name:]).decode("utf-8", errors="replace")
        sections[name] = (idx, sh_type, sh_off, sh_sz, sh_info)
    return sections


def patch_scp_module(scp_path: Path) -> bool:
    """Patch MediaTek scp.ko scp_disabled cleanup branch to return 0 cleanly in recovery mode."""
    buf = bytearray(scp_path.read_bytes())
    sections = parse_elf64_sections(buf)
    if ".init.text" not in sections:
        raise ValueError(f"Missing .init.text section in {scp_path}")

    init_idx, _type, init_off, init_sz, _info = sections[".init.text"]
    if SCP_INIT_PATCH_OFFSET + 4 > init_sz or init_off + init_sz > len(buf):
        raise ValueError(f".init.text too small ({init_sz} bytes) in {scp_path}")

    for sec_name, (_idx, sec_type, sec_off, sec_sz, sec_info) in sections.items():
        if sec_type == SHT_RELA and (sec_name == ".rela.init.text" or sec_info == init_idx):
            for pos in range(sec_off, sec_off + sec_sz - 23, 24):
                r_offset = struct.unpack_from("<Q", buf, pos)[0]
                if r_offset == SCP_INIT_PATCH_OFFSET:
                    raise ValueError(
                        f"Unexpected relocation at .init.text+0x{SCP_INIT_PATCH_OFFSET:x} in {scp_path}"
                    )

    file_offset = init_off + SCP_INIT_PATCH_OFFSET
    insn = struct.unpack_from("<I", buf, file_offset)[0]
    if insn == SCP_PATCHED_INSN:
        return False
    if insn != SCP_ORIG_INSN:
        raise ValueError(
            f"Unexpected instruction at .init.text+0x{SCP_INIT_PATCH_OFFSET:x} in {scp_path}: 0x{insn:08x}"
        )

    struct.pack_into("<I", buf, file_offset, SCP_PATCHED_INSN)
    scp_path.write_bytes(buf)
    return True


def parse_modules_dep(dep_path: Path) -> dict[str, list[str]]:
    """Parse a kernel modules.dep file into basename -> [dependency basenames]."""
    deps: dict[str, list[str]] = {}
    for raw_line in dep_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or ":" not in line:
            continue
        target_str, dep_str = line.split(":", 1)
        mod_name = Path(target_str.strip()).name
        dep_names = [Path(tok).name for tok in dep_str.split() if tok.strip()]
        deps[mod_name] = dep_names
    return deps


def resolve_recovery_modules(
    targets: list[str],
    existing_load: list[str],
    dlkm_deps: dict[str, list[str]],
    ramdisk_deps: dict[str, list[str]],
) -> list[str]:
    """Topologically resolve module dependencies (deps first), excluding existing_load."""
    existing_set = {m.strip() for m in existing_load if m.strip()}
    resolved: list[str] = []
    seen_resolved: set[str] = set()
    visiting: set[str] = set()
    visited: set[str] = set()

    def get_deps(mod: str) -> list[str]:
        if mod in dlkm_deps:
            return dlkm_deps[mod]
        if mod in ramdisk_deps:
            return ramdisk_deps[mod]
        return []

    def dfs(mod: str) -> None:
        if mod in visiting:
            raise ValueError(f"Dependency cycle detected involving {mod}")
        if mod in visited:
            return
        visiting.add(mod)
        for dep in get_deps(mod):
            dfs(dep)
        visiting.remove(mod)
        visited.add(mod)
        if mod not in existing_set and mod not in seen_resolved:
            seen_resolved.add(mod)
            resolved.append(mod)

    for target in targets:
        dfs(target)
    return resolved


def stage_kernel_modules(
    kernel_dir: Path,
    targets: list[str] = DEFAULT_RECOVERY_MODULE_TARGETS,
) -> list[str]:
    """Stage extra recovery modules from vendor_dlkm into vendor_ramdisk and patch scp.ko."""
    ramdisk_dir = kernel_dir / "vendor_ramdisk"
    dlkm_dir = kernel_dir / "vendor_dlkm"

    normal_load_path = ramdisk_dir / "modules.load"
    recovery_load_path = ramdisk_dir / "modules.load.recovery"
    normal_load_snapshot = normal_load_path.read_bytes()

    existing_recovery = [
        line.strip()
        for line in recovery_load_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    dlkm_deps = parse_modules_dep(dlkm_dir / "modules.dep")
    ramdisk_deps = parse_modules_dep(ramdisk_dir / "modules.dep")

    to_add = resolve_recovery_modules(targets, existing_recovery, dlkm_deps, ramdisk_deps)

    for mod in to_add:
        dest = ramdisk_dir / mod
        if not dest.exists():
            src = dlkm_dir / mod
            if not src.exists():
                raise FileNotFoundError(
                    f"Required kernel module not found in vendor_ramdisk or vendor_dlkm: {mod}"
                )
            shutil.copy2(src, dest)

    updated_lines = existing_recovery + to_add
    recovery_load_path.write_text("\n".join(updated_lines) + ("\n" if updated_lines else ""), encoding="utf-8")

    scp_path = ramdisk_dir / "scp.ko"
    if "scp.ko" in updated_lines and scp_path.is_file():
        patch_scp_module(scp_path)

    if normal_load_path.read_bytes() != normal_load_snapshot:
        raise RuntimeError("modules.load was unexpectedly modified!")

    return to_add


def _copy_blob_list(
    prop_vendor: Path,
    dst_root: Path,
    rel_paths: Iterable[str],
    mode: int,
    *,
    optional: bool = False,
) -> list[Path]:
    copied: list[Path] = []
    for rel in rel_paths:
        src = prop_vendor / rel
        if not src.is_file():
            if optional:
                continue
            raise FileNotFoundError(f"Required vendor blob not found: {src}")
        dst = dst_root / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        dst.chmod(mode)
        copied.append(dst)
    return copied


def stage_vendor_blobs(vendor_dir: Path, device_dir: Path) -> list[Path]:
    """Stage teei_daemon into system/bin and Beanpod HALs, libs, TAs & touch firmware into vendor/."""
    prop_vendor = vendor_dir / "proprietary" / "vendor"
    rec_root = device_dir / "recovery" / "root"
    dst_system = rec_root / "system"
    dst_vendor = rec_root / "vendor"

    copied: list[Path] = []
    copied.extend(_copy_blob_list(prop_vendor, dst_system, (SYSTEM_TEEI_EXECUTABLE,), 0o755))
    copied.extend(_copy_blob_list(prop_vendor, dst_vendor, BEANPOD_VENDOR_EXECUTABLES, 0o755))
    copied.extend(_copy_blob_list(prop_vendor, dst_vendor, BEANPOD_LIBRARIES, 0o644))
    copied.extend(_copy_blob_list(prop_vendor, dst_vendor, OPTIONAL_BEANPOD_LIBRARIES, 0o644, optional=True))
    copied.extend(_copy_blob_list(prop_vendor, dst_vendor, FIRMWARE_FILES, 0o644))

    ta_src_dir = prop_vendor / "thh" / "ta"
    if not ta_src_dir.is_dir():
        raise FileNotFoundError(f"Missing Beanpod TA directory: {ta_src_dir}")

    ta_entries = sorted(p for p in ta_src_dir.iterdir() if p.is_file())
    ta_files = [p for p in ta_entries if p.suffix == ".ta"]
    if len(ta_files) < MIN_TA_COUNT:
        raise FileNotFoundError(f"Expected at least {MIN_TA_COUNT} .ta files in {ta_src_dir}, found {len(ta_files)}")
    if not (ta_src_dir / REQUIRED_KEYMASTER_TA).is_file():
        raise FileNotFoundError(f"Missing required Keymaster TA: {ta_src_dir / REQUIRED_KEYMASTER_TA}")

    ta_dst_dir = dst_vendor / "thh" / "ta"
    ta_dst_dir.mkdir(parents=True, exist_ok=True)
    for src in ta_entries:
        dst = ta_dst_dir / src.name
        shutil.copy2(src, dst)
        dst.chmod(0o644)
        copied.append(dst)

    return copied


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Prepare prebuilt kernel, patched modules, and vendor blobs for Redmi 12 (fire)"
    )
    parser.add_argument("--kernel-dir", type=Path, required=True, help="Path to device/xiaomi/fire-kernel")
    parser.add_argument("--vendor-dir", type=Path, required=True, help="Path to proprietary_vendor_xiaomi_fire")
    parser.add_argument("--device-dir", type=Path, required=True, help="Path to device/xiaomi/fire")
    args = parser.parse_args(argv)

    dtb_path = args.kernel_dir / "dtb.img"
    orig_sz, trimmed_sz = trim_dtb_image(dtb_path)
    dtb_dir = args.kernel_dir / "dtb"
    if dtb_dir.exists():
        shutil.rmtree(dtb_dir)
    dtb_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(dtb_path, dtb_dir / "mt6768.dtb")
    added_modules = stage_kernel_modules(args.kernel_dir)
    staged_blobs = stage_vendor_blobs(args.vendor_dir, args.device_dir)

    print(
        f"Prepared prebuilts: dtb.img {orig_sz} -> {trimmed_sz} bytes | "
        f"staged {len(added_modules)} recovery modules | "
        f"staged {len(staged_blobs)} vendor blobs"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
