"""Tests for scripts/verify_vendor_boot.py."""

from __future__ import annotations

from pathlib import Path
import struct
import subprocess
import sys

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "scripts"))

import prepare_prebuilts  # noqa: E402
import verify_vendor_boot  # noqa: E402


def _build_cpio_newc(entries: list[tuple[str, int, bytes]]) -> bytes:
    """Build an ASCII newc CPIO archive from (name, mode, data) tuples."""
    buf = bytearray()
    for ino, (name, mode, data) in enumerate([*entries, ("TRAILER!!!", 0, b"")], start=1):
        name_bytes = name.encode("utf-8") + b"\x00"
        hdr = (
            f"070701"
            f"{ino:08x}"
            f"{mode:08x}"
            f"{0:08x}"
            f"{0:08x}"
            f"{1:08x}"
            f"{0:08x}"
            f"{len(data):08x}"
            f"{0:08x}{0:08x}{0:08x}{0:08x}"
            f"{len(name_bytes):08x}"
            f"{0:08x}"
        ).encode("ascii")
        buf.extend(hdr)
        buf.extend(name_bytes)
        while len(buf) % 4 != 0:
            buf.append(0)
        buf.extend(data)
        while len(buf) % 4 != 0:
            buf.append(0)
    return bytes(buf)


def _make_scp_elf(init_insn: int) -> bytes:
    """Build a minimal ELF64 LE AArch64 .ko containing .shstrtab and .init.text."""
    e_ident = b"\x7fELF" + bytes([2, 1, 1, 0]) + b"\x00" * 8
    shstr = b"\x00.shstrtab\x00.init.text\x00"
    off_shstr = 64
    off_init = off_shstr + len(shstr)
    patch_off = prepare_prebuilts.SCP_INIT_PATCH_OFFSET
    init_sec = bytearray(patch_off + 0x10)
    struct.pack_into("<I", init_sec, patch_off, init_insn)
    shoff = off_init + len(init_sec)
    ehdr = struct.pack("<16sHHIQQQIHHHHHH", e_ident, 1, 183, 1, 0, 0, shoff, 0, 64, 0, 0, 64, 3, 1)
    sh_null = struct.pack("<IIQQQQIIQQ", 0, 0, 0, 0, 0, 0, 0, 0, 0, 0)
    sh_shstr = struct.pack("<IIQQQQIIQQ", 1, 3, 0, 0, off_shstr, len(shstr), 0, 0, 1, 0)
    sh_init = struct.pack(
        "<IIQQQQIIQQ", shstr.index(b".init.text"), 1, 6, 0, off_init, len(init_sec), 0, 0, 4, 0
    )
    return ehdr + shstr + bytes(init_sec) + sh_null + sh_shstr + sh_init


def _align_up(val: int, align: int = 4096) -> int:
    return ((val + align - 1) // align) * align


def _build_minimal_vendor_boot(
    tmp_path: Path,
    *,
    overrides: dict[str, bytes] | None = None,
    vendor_ramdisk_size_override: int | None = None,
    raw_extra_padding: int = 0,
) -> Path:
    entries_map: dict[str, tuple[int, bytes]] = {}
    for req in verify_vendor_boot.REQUIRED_FILES:
        entries_map[req] = (0o100644, b"placeholder\n")

    for mod in (*verify_vendor_boot.REQUIRED_RECOVERY_MODULES, "scp.ko", "alspshub.ko"):
        entries_map[f"lib/modules/{mod}"] = (0o100644, b"MOD")

    entries_map["lib/modules/scp.ko"] = (0o100644, _make_scp_elf(prepare_prebuilts.SCP_PATCHED_INSN))
    entries_map["lib/modules/modules.load"] = (0o100644, b"scp.ko\nalspshub.ko\n")
    entries_map["lib/modules/modules.load.recovery"] = (
        0o100644,
        ("\n".join(["scp.ko", "alspshub.ko", *verify_vendor_boot.REQUIRED_RECOVERY_MODULES]) + "\n").encode(),
    )

    entries_map["init.recovery.usb.rc"] = (
        0o100644,
        (
            "on property:sys.usb.config=none && property:sys.usb.configfs=1\n"
            '    write /config/usb_gadget/g1/UDC "none"\n\n'
            "on property:sys.usb.ffs.ready=1 && property:sys.usb.config=adb && property:sys.usb.configfs=1\n"
            "    write /config/usb_gadget/g1/UDC ${sys.usb.controller}\n"
        ).encode(),
    )
    entries_map["system/etc/ld.config.txt"] = (
        0o100644,
        b"dir.recovery = /system/bin\ndir.recovery = /vendor/bin\n[recovery]\nnamespace.default.search.paths += /vendor/${LIB}:/vendor/${LIB}/hw\n",
    )
    entries_map["system/etc/init/android.hardware.boot-service.default_recovery.rc"] = (
        0o100644,
        b"service vendor.boot-default /system/bin/hw/x\n    seclabel u:r:recovery:s0\n",
    )
    entries_map["system/etc/init/android.hardware.health-service.example_recovery.rc"] = (
        0o100644,
        b"service vendor.health-default /system/bin/hw/y\n    seclabel u:r:recovery:s0\n",
    )

    if overrides:
        for k, v in overrides.items():
            entries_map[k] = (0o100755, v)

    cpio = _build_cpio_newc([(k, m, d) for k, (m, d) in sorted(entries_map.items())])
    lz4_payload = subprocess.check_output(["lz4", "-l", "-9", "-c"], input=cpio) + (b"\x00" * raw_extra_padding)
    ramdisk_sz = vendor_ramdisk_size_override if vendor_ramdisk_size_override is not None else len(lz4_payload)

    dtb = b"\xd0\x0d\xfe\xed" + struct.pack(">I", 64) + b"\x00" * 56
    hdr = bytearray(4096)
    struct.pack_into(
        verify_vendor_boot.HEADER_V3_FMT,
        hdr,
        0,
        b"VNDRBOOT",
        3,
        4096,
        0x40080000,
        0x47C80000,
        ramdisk_sz,
        b"bootopt=64S3".ljust(2048, b"\x00"),
        0x4BC80000,
        b"".ljust(16, b"\x00"),
        2112,
        len(dtb),
        0x4BC80000,
    )
    img = bytes(hdr) + lz4_payload.ljust(_align_up(len(lz4_payload)), b"\x00") + dtb.ljust(4096, b"\x00")
    img_path = tmp_path / "vendor_boot.img"
    img_path.write_bytes(img)
    return img_path


def test_verify_vendor_boot_passes_on_valid_image(tmp_path: Path) -> None:
    img = _build_minimal_vendor_boot(tmp_path)
    expected_mods = tmp_path / "expected_modules.load"
    expected_mods.write_text("scp.ko\nalspshub.ko\n", encoding="utf-8")

    errors = verify_vendor_boot.verify_vendor_boot(img, expected_mods)
    assert errors == []


def test_verify_vendor_boot_rejects_unpatched_scp_and_bad_rc_and_ldconfig(tmp_path: Path) -> None:
    img = _build_minimal_vendor_boot(
        tmp_path,
        overrides={
            "lib/modules/scp.ko": _make_scp_elf(prepare_prebuilts.SCP_ORIG_INSN),
            "system/etc/init/android.hardware.boot-service.default_recovery.rc": b"service x\n    seclabel u:r:hal_bootctl_default:s0\n",
            "init.recovery.usb.rc": (
                b"on property:sys.usb.ffs.ready=1 && property:sys.usb.config=adb\n"
                b'    write /config/usb_gadget/g1/UDC "none"\n'
            ),
            "system/etc/ld.config.txt": b"dir.recovery = /system/bin\n",
        },
    )

    errors = verify_vendor_boot.verify_vendor_boot(img)
    joined = "\n".join(errors)
    assert "scp.ko" in joined
    assert "recovery:s0" in joined
    assert "UDC" in joined
    assert "/vendor/bin" in joined
    assert "/vendor/${LIB}" in joined


def test_verify_vendor_boot_rejects_ramdisk_headroom_overflow(tmp_path: Path) -> None:
    img = _build_minimal_vendor_boot(
        tmp_path,
        vendor_ramdisk_size_override=verify_vendor_boot.MAX_VENDOR_RAMDISK_SIZE + 1,
    )
    # Pad file slightly only if needed; check header size validation happens before/or cleanly
    errors = verify_vendor_boot.verify_vendor_boot(img)
    assert any("headroom" in e.lower() or "exceeds" in e.lower() for e in errors)


def test_audit_elf_dependencies_catches_transitive_missing_lib(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = tmp_path / "ramdisk"
    (root / "system" / "bin").mkdir(parents=True)
    (root / "vendor" / "lib64").mkdir(parents=True)
    (root / "system" / "bin" / "teei_daemon").write_bytes(b"\x7fELFdummy")
    (root / "vendor" / "lib64" / "libdirect.so").write_bytes(b"\x7fELFdummy")

    fake_needed = {
        str(root / "system" / "bin" / "teei_daemon"): " 0x1 (NEEDED) Shared library: [libdirect.so]\n",
        str(root / "vendor" / "lib64" / "libdirect.so"): " 0x1 (NEEDED) Shared library: [libmissing_trans.so]\n",
    }

    class _FakeProc:
        def __init__(self, stdout: str) -> None:
            self.returncode = 0
            self.stdout = stdout
            self.stderr = ""

    monkeypatch.setattr(
        verify_vendor_boot.subprocess,
        "run",
        lambda cmd, **kw: _FakeProc(fake_needed[cmd[2]]),
    )
    monkeypatch.setattr(verify_vendor_boot.shutil, "which", lambda name: "/usr/bin/readelf")

    res = verify_vendor_boot.audit_elf_dependencies(root, ["system/bin/teei_daemon"])
    assert "libmissing_trans.so" in res["system/bin/teei_daemon"]
