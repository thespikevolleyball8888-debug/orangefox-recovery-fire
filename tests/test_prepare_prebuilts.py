"""Tests for scripts/prepare_prebuilts.py."""

from __future__ import annotations

from pathlib import Path
import struct
import sys

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "scripts"))

import prepare_prebuilts  # noqa: E402


def _make_elf64_ko(
    init_insn: int = 0x1400000D,
    patch_offset: int = 0x16D4,
    rela_offsets: tuple[int, ...] = (),
) -> bytes:
    """Build a minimal valid ELF64 LE AArch64 ET_REL (.ko) image with .init.text and .rela.init.text."""
    e_ident = b"\x7fELF" + bytes([2, 1, 1, 0]) + b"\x00" * 8  # ELF64, LE, v1
    shstr_names = b"\x00.shstrtab\x00.init.text\x00.rela.init.text\x00"
    off_shstr = 64  # right after Ehdr (64 bytes)
    off_init = off_shstr + len(shstr_names)
    init_size = patch_offset + 0x10
    init_sec = bytearray(init_size)
    struct.pack_into("<I", init_sec, patch_offset, init_insn)

    off_rela = off_init + len(init_sec)
    rela_sec = bytearray()
    for roff in rela_offsets:
        rela_sec.extend(struct.pack("<QQq", roff, 0x117, 0))  # R_AARCH64_JUMP26

    shoff = off_rela + len(rela_sec)
    ehdr = struct.pack(
        "<16sHHIQQQIHHHHHH",
        e_ident,
        1,        # ET_REL
        183,      # EM_AARCH64
        1,        # EV_CURRENT
        0, 0,
        shoff,
        0,
        64,       # e_ehsize
        0, 0,
        64,       # e_shentsize
        4,        # e_shnum
        1,        # e_shstrndx
    )

    sh_null = struct.pack("<IIQQQQIIQQ", 0, 0, 0, 0, 0, 0, 0, 0, 0, 0)
    sh_shstr = struct.pack("<IIQQQQIIQQ", 1, 3, 0, 0, off_shstr, len(shstr_names), 0, 0, 1, 0)
    sh_init = struct.pack(
        "<IIQQQQIIQQ",
        shstr_names.index(b".init.text"),
        1,  # SHT_PROGBITS
        6,  # SHF_ALLOC | SHF_EXECINSTR
        0,
        off_init,
        len(init_sec),
        0,
        0,
        4,
        0,
    )
    sh_rela = struct.pack(
        "<IIQQQQIIQQ",
        shstr_names.index(b".rela.init.text"),
        4,  # SHT_RELA
        0,
        0,
        off_rela,
        len(rela_sec),
        0,
        2,  # sh_info -> section index 2 (.init.text)
        8,
        24,
    )
    return ehdr + shstr_names + bytes(init_sec) + bytes(rela_sec) + sh_null + sh_shstr + sh_init + sh_rela


def test_trim_dtb_image_strips_padding_and_avb(tmp_path: Path) -> None:
    dtb = tmp_path / "dtb.img"
    fdt_body = b"\xd0\x0d\xfe\xed" + struct.pack(">I", 64) + b"\xaa" * 56
    padded = fdt_body + b"\x00" * 100 + b"AVBf" + b"\xbb" * 32
    dtb.write_bytes(padded)

    orig_sz, trimmed_sz = prepare_prebuilts.trim_dtb_image(dtb)

    assert orig_sz == len(padded)
    assert trimmed_sz == 64
    assert dtb.read_bytes() == fdt_body


def test_trim_dtb_image_rejects_second_fdt_in_tail(tmp_path: Path) -> None:
    dtb = tmp_path / "dtb.img"
    fdt1 = b"\xd0\x0d\xfe\xed" + struct.pack(">I", 32) + b"\x11" * 24
    fdt2 = b"\xd0\x0d\xfe\xed" + struct.pack(">I", 32) + b"\x22" * 24
    dtb.write_bytes(fdt1 + fdt2)

    with pytest.raises(ValueError, match="second FDT"):
        prepare_prebuilts.trim_dtb_image(dtb)


def test_patch_scp_module_patches_and_is_idempotent(tmp_path: Path) -> None:
    scp = tmp_path / "scp.ko"
    scp.write_bytes(_make_elf64_ko(init_insn=0x1400000D))

    assert prepare_prebuilts.patch_scp_module(scp) is True
    patched = scp.read_bytes()
    # Second call sees already-patched instruction and returns False
    assert prepare_prebuilts.patch_scp_module(scp) is False
    assert scp.read_bytes() == patched


def test_patch_scp_module_rejects_unexpected_opcode_or_relocation(tmp_path: Path) -> None:
    scp_bad_op = tmp_path / "scp_bad_op.ko"
    scp_bad_op.write_bytes(_make_elf64_ko(init_insn=0xD503201F))
    with pytest.raises(ValueError, match="Unexpected instruction"):
        prepare_prebuilts.patch_scp_module(scp_bad_op)

    scp_rel = tmp_path / "scp_rel.ko"
    scp_rel.write_bytes(_make_elf64_ko(init_insn=0x1400000D, rela_offsets=(0x16D4,)))
    with pytest.raises(ValueError, match="relocation"):
        prepare_prebuilts.patch_scp_module(scp_rel)


def test_stage_kernel_modules_preserves_normal_load_and_patches_ramdisk_scp(tmp_path: Path) -> None:
    kdir = tmp_path / "fire-kernel"
    rdir = kdir / "vendor_ramdisk"
    ddir = kdir / "vendor_dlkm"
    rdir.mkdir(parents=True)
    ddir.mkdir(parents=True)

    scp_orig = _make_elf64_ko(init_insn=0x1400000D)
    (rdir / "scp.ko").write_bytes(scp_orig)
    (ddir / "scp.ko").write_bytes(scp_orig)
    (rdir / "alspshub.ko").write_bytes(b"ALS")
    (rdir / "modules.load").write_text("scp.ko\n", encoding="utf-8")
    (rdir / "modules.load.recovery").write_text("scp.ko\n", encoding="utf-8")
    (rdir / "modules.dep").write_text("alspshub.ko: scp.ko\nscp.ko:\n", encoding="utf-8")

    (ddir / "tpd_notify.ko").write_bytes(b"TPD")
    (ddir / "fts_8720.ko").write_bytes(b"FTS")
    (ddir / "modules.dep").write_text("fts_8720.ko: alspshub.ko tpd_notify.ko\n", encoding="utf-8")

    added = prepare_prebuilts.stage_kernel_modules(kdir, targets=["fts_8720.ko"])

    assert added == ["alspshub.ko", "tpd_notify.ko", "fts_8720.ko"]
    assert (rdir / "modules.load").read_text(encoding="utf-8") == "scp.ko\n"
    assert (rdir / "modules.load.recovery").read_text(encoding="utf-8") == (
        "scp.ko\nalspshub.ko\ntpd_notify.ko\nfts_8720.ko\n"
    )
    assert (rdir / "fts_8720.ko").read_bytes() == b"FTS"
    assert (rdir / "tpd_notify.ko").read_bytes() == b"TPD"
    # ramdisk scp.ko patched, vendor_dlkm scp.ko untouched
    assert prepare_prebuilts.patch_scp_module(rdir / "scp.ko") is False
    assert (ddir / "scp.ko").read_bytes() == scp_orig


def test_stage_vendor_blobs_stages_teei_into_system_bin_and_beanpod_into_vendor(tmp_path: Path) -> None:
    vdir = tmp_path / "vendor"
    pvendor = vdir / "proprietary" / "vendor"
    ddir = tmp_path / "device"

    for rel in (
        list(prepare_prebuilts.BEANPOD_VENDOR_EXECUTABLES)
        + ["bin/teei_daemon"]
        + list(prepare_prebuilts.BEANPOD_LIBRARIES)
        + list(prepare_prebuilts.OPTIONAL_BEANPOD_LIBRARIES)
        + list(prepare_prebuilts.FIRMWARE_FILES)
    ):
        p = pvendor / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(f"blob:{rel}".encode())

    ta_dir = pvendor / "thh" / "ta"
    ta_dir.mkdir(parents=True, exist_ok=True)
    (ta_dir / prepare_prebuilts.REQUIRED_KEYMASTER_TA).write_bytes(b"TA0")
    for idx in range(1, 16):
        (ta_dir / f"dummy{idx:02d}.ta").write_bytes(b"TA")

    copied = prepare_prebuilts.stage_vendor_blobs(vdir, ddir)

    assert (ddir / "recovery" / "root" / "system" / "bin" / "teei_daemon").is_file()
    assert not (ddir / "recovery" / "root" / "vendor" / "bin" / "teei_daemon").exists()
    assert (ddir / "recovery" / "root" / "vendor" / "bin" / "hw" / "android.hardware.gatekeeper-service.beanpod").is_file()
    assert (ddir / "recovery" / "root" / "vendor" / "lib64" / "libimsg_log.so").is_file()
    assert (ddir / "recovery" / "root" / "vendor" / "thh" / "ta" / prepare_prebuilts.REQUIRED_KEYMASTER_TA).is_file()
    assert len(copied) >= 30
