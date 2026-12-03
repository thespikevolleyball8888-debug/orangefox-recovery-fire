#!/usr/bin/env python3
"""Patch synced OrangeFox (fox_16.0) tree for Redmi 12 4G (fire) SELinux, linker, and AIDL Gatekeeper."""

from __future__ import annotations

import argparse
from pathlib import Path
import re

BOOT_RC_REL = Path("hardware/interfaces/boot/aidl/default/android.hardware.boot-service.default_recovery.rc")
HEALTH_RC_REL = Path("hardware/interfaces/health/aidl/default/android.hardware.health-service.example_recovery.rc")
LINKERCONFIG_RECOVERY_CFG_REL = Path("system/linkerconfig/contents/configuration/recovery.cc")
LINKERCONFIG_RECOVERY_NS_REL = Path("system/linkerconfig/contents/namespace/recoverydefault.cc")
DECRYPT_CPP_REL = Path("system/vold/Decrypt.cpp")


def _write_if_changed(path: Path, orig: str, updated: str) -> bool:
    if updated == orig:
        return False
    path.write_text(updated, encoding="utf-8")
    return True


def patch_boot_rc(fox_root: Path) -> bool:
    path = fox_root / BOOT_RC_REL
    if not path.is_file():
        raise FileNotFoundError(f"Missing boot HAL init rc: {path}")
    orig = path.read_text(encoding="utf-8")
    if "seclabel u:r:recovery:s0" in orig and "hal_bootctl_default" not in orig:
        return False
    if "seclabel u:r:hal_bootctl_default:s0" not in orig:
        raise ValueError(f"Expected seclabel u:r:hal_bootctl_default:s0 or recovery:s0 in {path}")
    updated = orig.replace("seclabel u:r:hal_bootctl_default:s0", "seclabel u:r:recovery:s0", 1)
    return _write_if_changed(path, orig, updated)


def patch_health_rc(fox_root: Path) -> bool:
    path = fox_root / HEALTH_RC_REL
    if not path.is_file():
        raise FileNotFoundError(f"Missing health HAL init rc: {path}")
    orig = path.read_text(encoding="utf-8")
    already_patched = (
        "seclabel u:r:recovery:s0" in orig
        and "hal_health_default" not in orig
        and re.search(r"(?m)^\s*user\s+root\s*$", orig) is not None
        and re.search(r"(?m)^\s*group\s+root\s*$", orig) is not None
    )
    if already_patched:
        return False
    if "seclabel u:r:hal_health_default:s0" not in orig and "seclabel u:r:recovery:s0" not in orig:
        raise ValueError(f"Expected health HAL seclabel in {path}")

    updated = orig.replace("seclabel u:r:hal_health_default:s0", "seclabel u:r:recovery:s0")
    updated = re.sub(r"(?m)^(\s*)user\s+system(\s*)$", r"\1user root\2", updated)
    updated = re.sub(r"(?m)^(\s*)group\s+system(\s*)$", r"\1group root\2", updated)
    if "seclabel u:r:recovery:s0" not in updated or "user root" not in updated or "group root" not in updated:
        raise ValueError(f"Failed to normalize user/group/seclabel in {path}")
    return _write_if_changed(path, orig, updated)


def patch_linkerconfig_recovery_cfg(fox_root: Path) -> bool:
    path = fox_root / LINKERCONFIG_RECOVERY_CFG_REL
    if not path.is_file():
        raise FileNotFoundError(f"Missing linkerconfig recovery configuration: {path}")
    orig = path.read_text(encoding="utf-8")
    if '{"/vendor/bin", "recovery"}' in orig:
        return False
    target = '{"/system/bin", "recovery"},'
    if target not in orig:
        raise ValueError(f"Expected {target!r} in {path}")
    updated = orig.replace(target, f'{target}\n    {{"/vendor/bin", "recovery"}},', 1)
    return _write_if_changed(path, orig, updated)


def patch_linkerconfig_recovery_ns(fox_root: Path) -> bool:
    path = fox_root / LINKERCONFIG_RECOVERY_NS_REL
    if not path.is_file():
        raise FileNotFoundError(f"Missing linkerconfig recovery default namespace: {path}")
    orig = path.read_text(encoding="utf-8")
    vendor_lib = 'ns.AddSearchPath("/vendor/${LIB}");'
    vendor_hw = 'ns.AddSearchPath("/vendor/${LIB}/hw");'
    if vendor_lib in orig and vendor_hw in orig:
        return False
    target = 'ns.AddSearchPath("/system/${LIB}");'
    if target not in orig:
        raise ValueError(f"Expected {target!r} in {path}")

    insert_lines = [line for line in (f"  {vendor_lib}", f"  {vendor_hw}") if line.strip() not in orig]
    updated = orig.replace(target, target + "\n" + "\n".join(insert_lines), 1)
    return _write_if_changed(path, orig, updated)


def patch_decrypt_cpp(fox_root: Path) -> bool:
    path = fox_root / DECRYPT_CPP_REL
    if not path.is_file():
        raise FileNotFoundError(f"Missing vold Decrypt.cpp: {path}")
    orig = path.read_text(encoding="utf-8")

    if (
        "authToken2AidlVec" not in orig
        and "authToken = rsp.hardwareAuthToken;" in orig
        and "Could not connect to keystore2 service" in orig
        and "Gatekeeper AIDL verify failed" in orig
        and "Keystore addAuthToken failed" in orig
    ):
        return False

    updated = orig

    # 1. Remove broken authToken2AidlVec helper import
    using_line = "using ::aidl::android::hardware::security::keymint::km_utils::authToken2AidlVec;\n"
    if using_line in updated:
        updated = updated.replace(using_line, "", 1)

    # 2. Null-check keystore2 binder before dereferencing
    ks_target = (
        "\t\t\tauto keystore = ks2::IKeystoreService::fromBinder(keystoreBinder);\n"
        "\t\t\tauto rc = keystore->getKeyEntry(keyDescriptor(keystore_alias), &keyEntryResponse);"
    )
    ks_repl = (
        "\t\t\tauto keystore = ks2::IKeystoreService::fromBinder(keystoreBinder);\n"
        "\t\t\tif (!keystore) {\n"
        "\t\t\t\tprintf(\"Could not connect to keystore2 service\\n\");\n"
        "\t\t\t\treturn disk_decryption_secret_key;\n"
        "\t\t\t}\n"
        "\t\t\tauto rc = keystore->getKeyEntry(keyDescriptor(keystore_alias), &keyEntryResponse);"
    )
    if "Could not connect to keystore2 service" not in updated:
        if ks_target not in updated:
            raise ValueError(f"Expected keystore2 lookup sequence not found in {path}")
        updated = updated.replace(ks_target, ks_repl, 1)

    # 3. Surface begin_rc failure reason
    updated = updated.replace(
        '\t\t\t\tprintf("Begin Operation failed\\n");',
        '\t\t\t\tprintf("Begin Operation failed: %s\\n", begin_rc.getDescription().c_str());',
        1,
    )

    # 4. Declare HardwareAuthToken authToken outside AIDL/HIDL branches and preserve AIDL token fields
    gk_block_pattern = re.compile(
        r"(?P<indent>[ \t]*)GKResponse gkResponse;\n"
        r"(?P=indent)if \(aidl_gk_device\) \{(?P<body>.*?)"
        r"auto result = aidl_gk_device->verify\([^\n]+\);\n"
        r"[ \t]*free\(gk_pwd_token\);\n\n"
        r"[ \t]*if \(rsp\.statusCode >= AidlIGatekeeper::STATUS_OK\) \{\n"
        r"(?:[ \t]*//[^\n]*\n)?"
        r"[ \t]*printf\(\"GateKeeper status ok\\n\"\);\n"
        r"[ \t]*gkResponse = GKResponse::ok\(authToken2AidlVec\(rsp\.hardwareAuthToken\)\);\n",
        re.DOTALL,
    )
    m_gk = gk_block_pattern.search(updated)
    if not m_gk:
        raise ValueError(f"Expected AIDL Gatekeeper authToken2AidlVec block not found in {path}")

    ind = m_gk.group("indent")
    gk_repl = (
        f"{ind}GKResponse gkResponse;\n"
        f"{ind}HardwareAuthToken authToken;\n"
        f"{ind}if (aidl_gk_device) {{{m_gk.group('body')}"
        f"auto result = aidl_gk_device->verify(fakeUid(user_id), 0 /* challenge */, pwd_handle_hidl, gk_pwd_token_hidl, &rsp);\n"
        f"{ind}\tfree(gk_pwd_token);\n\n"
        f"{ind}\tif (!result.isOk()) {{\n"
        f"{ind}\t\tprintf(\"Gatekeeper AIDL verify failed: %s\\n\", result.getDescription().c_str());\n"
        f"{ind}\t\treturn Free_Return(retval, weaver_key, &pwd);\n"
        f"{ind}\t}}\n"
        f"{ind}\tif (rsp.statusCode >= AidlIGatekeeper::STATUS_OK) {{\n"
        f"{ind}\t\tprintf(\"GateKeeper status ok\\n\");\n"
        f"{ind}\t\t// AIDL already uses KeyMint HardwareAuthToken; preserve fields directly.\n"
        f"{ind}\t\tauthToken = rsp.hardwareAuthToken;\n"
        f"{ind}\t\tgkResponse = GKResponse::ok({{}});\n"
    )
    updated = updated[: m_gk.start()] + gk_repl + updated[m_gk.end() :]

    # 5. Replace GKResponse::OK auth-token forwarding block safely for both AIDL & HIDL
    ok_block_pattern = re.compile(
        r"\t\t\tif \(gkResponse\.response_code\(\) == GKResponseCode::OK\) \{\n"
        r"\t\t\t\tif \(gkResponse\.payload\(\)\.size\(\) != 0\) \{.*?"
        r"\t\t\t\t\tAIBinder\* authzAIBinder = AServiceManager_(?:waitForService|getService)\(\"android\.security\.authorization\"\);.*?"
        r"\t\t\t\t\tauto binder_result = service->addAuthToken\(authToken\);\n"
        r"\t\t\t\t\}\n"
        r"\t\t\t\}",
        re.DOTALL,
    )
    m_ok = ok_block_pattern.search(updated)
    if not m_ok:
        raise ValueError(f"Expected GKResponseCode::OK authToken forwarding block not found in {path}")

    ok_repl = """\t\t\tif (gkResponse.response_code() != GKResponseCode::OK) {
\t\t\t\tprintf("Gatekeeper did not verify the credential\\n");
\t\t\t\treturn Free_Return(retval, weaver_key, &pwd);
\t\t\t}
\t\t\tif (!aidl_gk_device) {
\t\t\t\tconst auto& payload = gkResponse.payload();
\t\t\t\tif (payload.size() != sizeof(hw_auth_token_t)) {
\t\t\t\t\tprintf("Gatekeeper HIDL returned an invalid auth token size: %zu\\n", payload.size());
\t\t\t\t\treturn Free_Return(retval, weaver_key, &pwd);
\t\t\t\t}
\t\t\t\thw_auth_token_t hwAuthToken;
\t\t\t\tmemcpy(&hwAuthToken, payload.data(), sizeof(hwAuthToken));
\t\t\t\tauthToken.timestamp.milliSeconds = betoh64(hwAuthToken.timestamp);
\t\t\t\tauthToken.challenge = hwAuthToken.challenge;
\t\t\t\tauthToken.userId = hwAuthToken.user_id;
\t\t\t\tauthToken.authenticatorId = hwAuthToken.authenticator_id;
\t\t\t\tauthToken.authenticatorType = static_cast<HardwareAuthenticatorType>(
\t\t\t\t\t\tbetoh32(hwAuthToken.authenticator_type));
\t\t\t\tauthToken.mac.assign(&hwAuthToken.hmac[0], &hwAuthToken.hmac[32]);
\t\t\t}
\t\t\tif (authToken.mac.size() != 32) {
\t\t\t\tprintf("Gatekeeper returned an invalid auth token MAC size: %zu\\n", authToken.mac.size());
\t\t\t\treturn Free_Return(retval, weaver_key, &pwd);
\t\t\t}
\t\t\t::ndk::SpAIBinder binder(AServiceManager_waitForService("android.security.authorization"));
\t\t\tauto service = aidl::android::security::authorization::IKeystoreAuthorization::fromBinder(binder);
\t\t\tif (!service) {
\t\t\t\tprintf("Could not connect to keystore authorization service\\n");
\t\t\t\treturn Free_Return(retval, weaver_key, &pwd);
\t\t\t}
\t\t\tauto binder_result = service->addAuthToken(authToken);
\t\t\tif (!binder_result.isOk()) {
\t\t\t\tprintf("Keystore addAuthToken failed: %s\\n", binder_result.getDescription().c_str());
\t\t\t\treturn Free_Return(retval, weaver_key, &pwd);
\t\t\t}
\t\t\tprintf("Gatekeeper auth token accepted by keystore\\n");"""
    updated = updated[: m_ok.start()] + ok_repl + updated[m_ok.end() :]
    return _write_if_changed(path, orig, updated)


def patch_fox_tree(fox_root: Path) -> list[str]:
    """Apply all Redmi 12 (fire) fox_16.0 platform patches and return list of modified relative paths."""
    changed: list[str] = []
    if patch_boot_rc(fox_root):
        changed.append(BOOT_RC_REL.as_posix())
    if patch_health_rc(fox_root):
        changed.append(HEALTH_RC_REL.as_posix())
    if patch_linkerconfig_recovery_cfg(fox_root):
        changed.append(LINKERCONFIG_RECOVERY_CFG_REL.as_posix())
    if patch_linkerconfig_recovery_ns(fox_root):
        changed.append(LINKERCONFIG_RECOVERY_NS_REL.as_posix())
    if patch_decrypt_cpp(fox_root):
        changed.append(DECRYPT_CPP_REL.as_posix())
    return changed


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Patch synced OrangeFox fox_16.0 tree for Xiaomi Redmi 12 4G (fire)"
    )
    parser.add_argument("--fox-root", type=Path, required=True, help="Root directory of synced OrangeFox manifest")
    args = parser.parse_args(argv)

    changed = patch_fox_tree(args.fox_root)
    print(f"patch_fox_tree completed ({len(changed)} files modified): {', '.join(changed) or 'already up to date'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
