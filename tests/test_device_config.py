"""Regression tests guarding device makefiles against obsolete fox_16.0 build flags."""

from __future__ import annotations

from pathlib import Path
import re

REPO_ROOT = Path(__file__).resolve().parent.parent

CONFIG_FILES = (
    "fox_fire.mk",
    "vendorsetup.sh",
    "BoardConfig.mk",
    "device.mk",
)

FORBIDDEN_FOX16_FLAGS = (
    "FOX_USE_NANO_EDITOR",
    "OF_VENDOR_BOOT_RECOVERY",
    "OF_VIRTUAL_AB_DEVICE",
    "OF_AB_DEVICE",
    "OF_VANILLA_BUILD",
    "OF_PATCH_VBMETA_FLAG",
    "OF_TARGET_DEVICES",
    "FOX_USE_LZMA_COMPRESSION",
    "FOX_USE_LZ4_COMPRESSION",
    "FOX_ADVANCED_SECURITY",
    "FOX_USE_DMCTL",
    "TW_INCLUDE_INJECTTWRP",
    "BOARD_INCLUDE_RECOVERY_RAMDISK_IN_VENDOR_BOOT",
    "android.system.keystore2",
)


def _strip_comments(text: str) -> str:
    lines: list[str] = []
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if line:
            lines.append(line)
    return "\n".join(lines)


def test_device_config_has_no_obsolete_or_unsafe_fox16_flags() -> None:
    """Verify none of the core device config files use obsolete fox_16.0 variables or enable OF_ADVANCED_SECURITY."""
    violations: list[str] = []

    for rel_path in CONFIG_FILES:
        active = _strip_comments((REPO_ROOT / rel_path).read_text(encoding="utf-8"))
        for flag in FORBIDDEN_FOX16_FLAGS:
            pattern = rf"(?<![A-Za-z0-9_.]){re.escape(flag)}(?![A-Za-z0-9_.])"
            if re.search(pattern, active):
                violations.append(f"{rel_path}: forbidden fox_16.0 flag/module {flag}")

    for rel_path in ("fox_fire.mk", "vendorsetup.sh"):
        active = _strip_comments((REPO_ROOT / rel_path).read_text(encoding="utf-8"))
        if re.search(r"OF_ADVANCED_SECURITY\s*(?::=|\?=|=)\s*1\b", active):
            violations.append(f"{rel_path}: OF_ADVANCED_SECURITY must not be set to 1")
        if not re.search(r"OF_ADVANCED_SECURITY\s*(?::=|\?=|=)\s*0\b", active):
            violations.append(f"{rel_path}: OF_ADVANCED_SECURITY must explicitly be set to 0")

    assert not violations, "\n".join(violations)
