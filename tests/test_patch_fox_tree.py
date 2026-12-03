"""Tests for scripts/patch_fox_tree.py."""

from __future__ import annotations

from pathlib import Path
import sys

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "scripts"))

import patch_fox_tree  # noqa: E402

SAMPLE_BOOT_RC = """service vendor.boot-default /system/bin/hw/android.hardware.boot-service.default_recovery
    class early_hal
    user root
    group root
    seclabel u:r:hal_bootctl_default:s0
    interface aidl android.hardware.boot.IBootControl/default
"""

SAMPLE_HEALTH_RC = """service vendor.health-default /system/bin/hw/android.hardware.health-service.example_recovery
    class hal
    seclabel u:r:hal_health_default:s0
    user system
    group system
    capabilities WAKE_ALARM BLOCK_SUSPEND
    file /dev/kmsg w
"""

SAMPLE_LINKERCONFIG_RECOVERY_CFG = """namespace {
const std::vector<DirToSection> kDirToSection = {
    {"/system/bin", "recovery"},
};
}  // namespace
"""

SAMPLE_LINKERCONFIG_RECOVERY_NS = """Namespace BuildRecoveryDefaultNamespace([[maybe_unused]] const Context& ctx) {
  Namespace ns("default");

  ns.AddSearchPath("/system/${LIB}");

  return ns;
}
"""

SAMPLE_DECRYPT_CPP = """\t\t\tks2::KeyEntryResponse keyEntryResponse;
using ::aidl::android::hardware::security::keymint::HardwareAuthenticatorType;
using ::aidl::android::hardware::security::keymint::HardwareAuthToken;
using ::aidl::android::hardware::security::keymint::km_utils::authToken2AidlVec;
using aidl::android::system::keystore2::IKeystoreService;

void dummy_fn() {
\t\t\t::ndk::SpAIBinder keystoreBinder(AServiceManager_checkService("android.system.keystore2.IKeystoreService/default"));
\t\t\tauto keystore = ks2::IKeystoreService::fromBinder(keystoreBinder);
\t\t\tauto rc = keystore->getKeyEntry(keyDescriptor(keystore_alias), &keyEntryResponse);
\t\t\tif (!begin_rc.isOk()) {
\t\t\t\tprintf("Begin Operation failed\\n");
\t\t\t\treturn disk_decryption_secret_key;
\t\t\t}

\t\t\tGKResponse gkResponse;
\t\t\tif (aidl_gk_device) {
\t\t\t\tAidlGatekeeperVerifyResp rsp;
\t\t\t\tauto result = aidl_gk_device->verify(fakeUid(user_id), 0 /* challenge */, pwd_handle_hidl, gk_pwd_token_hidl, &rsp);
\t\t\t\tfree(gk_pwd_token);

\t\t\t\tif (rsp.statusCode >= AidlIGatekeeper::STATUS_OK) {
\t\t\t\t\t// Serialize HardwareAuthToken to a vector as hw_auth_token_t.
\t\t\t\t\tprintf("GateKeeper status ok\\n");
\t\t\t\t\tgkResponse = GKResponse::ok(authToken2AidlVec(rsp.hardwareAuthToken));
\t\t\t\t} else if (rsp.statusCode == AidlIGatekeeper::ERROR_RETRY_TIMEOUT) {
\t\t\t\t\tprintf("GateKeeper response timeout\\n");
\t\t\t\t\tgkResponse = GKResponse::retry(rsp.timeoutMs);
\t\t\t\t\treturn Free_Return(retval, weaver_key, &pwd);
\t\t\t\t} else {
\t\t\t\t\tgkResponse = GKResponse::error();
\t\t\t\t\tprintf("gatekeeper verification failed\\n");
\t\t\t\t\treturn Free_Return(retval, weaver_key, &pwd);
\t\t\t\t}
\t\t\t}
\t\t\telse if (gk_device) {
\t\t\t}
\t\t\tif (gkResponse.response_code() == GKResponseCode::OK) {
\t\t\t\tif (gkResponse.payload().size() != 0) {
\t\t\t\t\tconst hw_auth_token_t* hwAuthToken =
\t\t\t\t\t\treinterpret_cast<const hw_auth_token_t*>(gkResponse.payload().data());
\t\t\t\t\tHardwareAuthToken authToken;
\t\t\t\t\tauthToken.timestamp.milliSeconds = betoh64(hwAuthToken->timestamp);
\t\t\t\t\tauthToken.challenge = hwAuthToken->challenge;
\t\t\t\t\tauthToken.userId = hwAuthToken->user_id;
\t\t\t\t\tauthToken.authenticatorId = hwAuthToken->authenticator_id;
\t\t\t\t\tauthToken.authenticatorType = static_cast<HardwareAuthenticatorType>(
\t\t\t\t\t\t\tbetoh32(hwAuthToken->authenticator_type));
\t\t\t\t\tauthToken.mac.assign(&hwAuthToken->hmac[0], &hwAuthToken->hmac[32]);
\t\t\t\t\tAIBinder* authzAIBinder = AServiceManager_waitForService("android.security.authorization");
\t\t\t\t\t::ndk::SpAIBinder binder(authzAIBinder);
\t\t\t\t\tauto service = aidl::android::security::authorization::IKeystoreAuthorization::fromBinder(binder);
\t\t\t\t\tif (service == NULL) {
\t\t\t\t\t\tprintf("error: could not connect to keystore service\\n");
\t\t\t\t\t\tALOGE("error: could not connect to keystore service\\n");
\t\t\t\t\t}
\t\t\t\t\tauto binder_result = service->addAuthToken(authToken);
\t\t\t\t}
\t\t\t}
}
"""


def _populate_mock_fox_tree(root: Path) -> dict[str, Path]:
    paths = {
        "boot_rc": root / "hardware/interfaces/boot/aidl/default/android.hardware.boot-service.default_recovery.rc",
        "health_rc": root / "hardware/interfaces/health/aidl/default/android.hardware.health-service.example_recovery.rc",
        "linker_cfg": root / "system/linkerconfig/contents/configuration/recovery.cc",
        "linker_ns": root / "system/linkerconfig/contents/namespace/recoverydefault.cc",
        "decrypt_cpp": root / "system/vold/Decrypt.cpp",
    }
    contents = {
        "boot_rc": SAMPLE_BOOT_RC,
        "health_rc": SAMPLE_HEALTH_RC,
        "linker_cfg": SAMPLE_LINKERCONFIG_RECOVERY_CFG,
        "linker_ns": SAMPLE_LINKERCONFIG_RECOVERY_NS,
        "decrypt_cpp": SAMPLE_DECRYPT_CPP,
    }
    for key, p in paths.items():
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(contents[key], encoding="utf-8")
    return paths


def test_patch_fox_tree_applies_all_patches_and_is_idempotent(tmp_path: Path) -> None:
    paths = _populate_mock_fox_tree(tmp_path)

    changed_first = patch_fox_tree.patch_fox_tree(tmp_path)
    assert len(changed_first) == 5

    boot_rc = paths["boot_rc"].read_text(encoding="utf-8")
    assert "seclabel u:r:recovery:s0" in boot_rc
    assert "hal_bootctl_default" not in boot_rc

    health_rc = paths["health_rc"].read_text(encoding="utf-8")
    assert "seclabel u:r:recovery:s0" in health_rc
    assert "user root" in health_rc
    assert "group root" in health_rc
    assert "hal_health_default" not in health_rc

    linker_cfg = paths["linker_cfg"].read_text(encoding="utf-8")
    assert '{"/vendor/bin", "recovery"},' in linker_cfg

    linker_ns = paths["linker_ns"].read_text(encoding="utf-8")
    assert 'ns.AddSearchPath("/vendor/${LIB}");' in linker_ns
    assert 'ns.AddSearchPath("/vendor/${LIB}/hw");' in linker_ns

    decrypt = paths["decrypt_cpp"].read_text(encoding="utf-8")
    assert "authToken2AidlVec" not in decrypt
    assert "authToken = rsp.hardwareAuthToken;" in decrypt
    assert "Could not connect to keystore2 service" in decrypt
    assert "Gatekeeper AIDL verify failed" in decrypt
    assert "Keystore addAuthToken failed" in decrypt

    changed_second = patch_fox_tree.patch_fox_tree(tmp_path)
    assert changed_second == []
    assert paths["linker_cfg"].read_text(encoding="utf-8").count('{"/vendor/bin", "recovery"}') == 1
    assert paths["linker_ns"].read_text(encoding="utf-8").count('"/vendor/${LIB}"') == 1


def test_patch_fox_tree_fails_loudly_on_missing_or_unrecognized_pattern(tmp_path: Path) -> None:
    paths = _populate_mock_fox_tree(tmp_path)
    paths["boot_rc"].write_text("service broken\n", encoding="utf-8")

    with pytest.raises(ValueError, match="hal_bootctl_default|recovery:s0"):
        patch_fox_tree.patch_fox_tree(tmp_path)

    paths2 = _populate_mock_fox_tree(tmp_path / "bad_linker")
    paths2["linker_cfg"].write_text("// malformed\n", encoding="utf-8")
    with pytest.raises(ValueError, match="/system/bin"):
        patch_fox_tree.patch_fox_tree(tmp_path / "bad_linker")
