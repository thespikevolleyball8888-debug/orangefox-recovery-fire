# OrangeFox Recovery (`fox_16.0`) Device Tree for Xiaomi Redmi 12 4G (`fire`)

OrangeFox Recovery (`fox_16.0`, Boot Header v3 `vendor_boot`) configured for **Xiaomi Redmi 12 4G (`fire` / `fire_global`)** running **Android 16 (crDroid 16, GKI kernel 6.6)** with Microtrust Beanpod TEE.

> [!CAUTION]
> This tree targets **Android 16 / GKI 6.6 (`vendor_boot` spliced inside `md1img_a`)**.  
> **DO NOT** use old Android 13 / kernel 4.19 `boot.img` recovery builds (`BOARD_USES_RECOVERY_AS_BOOT`) if you run crDroid 16, TigerKitty kernel, or KernelSU on `boot_a`.

## Key Architectural Differences vs. MIUI/HyperOS Kernel 4.19 Builds

| Component | Legacy MIUI 14 (4.19) | crDroid 16 / GKI 6.6 (`fox_16.0`) |
| --- | --- | --- |
| Recovery container | `boot.img` (Header v2) | `vendor_boot.img` (Header v3, spliced at `[63 MiB, 127 MiB)` inside `md1img_a`) |
| `boot_a` | Overwritten by recovery | **Untouched** (preserves GKI 6.6 / TigerKitty / KernelSU) |
| First-stage fstab | `fstab.emmc` / MIUI overlays | [rootdir/etc/fstab.mt6768](rootdir/etc/fstab.mt6768) (`system`/`system_ext`/`product` `ext4`, `vendor*`/`odm_dlkm` `erofs`) |
| FBE encryption | `wrappedkey=true` | `aes-256-xts:aes-256-cts:v2` inlinecrypt **without** `wrappedkey` |
| Gatekeeper & Keymaster | HIDL `gatekeeper@1.0` | Beanpod AIDL `IGatekeeper/default` + HIDL `keymaster@4.1` (with `Decrypt.cpp` AuthToken fix) |
| TEE daemon & linker | `/system/bin/teei_daemon` | `/system/bin/teei_daemon` + `/vendor/${LIB}` added to `ld.config.txt` |
| Recovery HAL SELinux | Mixed domains | `vendor.boot-default` & `vendor.health-default` forced to `u:r:recovery:s0` |
| Kernel SCP fix | Not needed | `scripts/prepare_prebuilts.py` patches `scp.ko` `.init.text+0x16d4` (`scp_enable == 0` -> return `0`) |

## Build & Preparation Scripts

1. **Stage kernel modules, trimmed DTB, patched `scp.ko` & Beanpod blobs:**
   ```bash
   python3 device/xiaomi/fire/scripts/prepare_prebuilts.py \
     --kernel-dir device/xiaomi/fire-kernel \
     --vendor-dir /path/to/proprietary_vendor_xiaomi_fire \
     --device-dir device/xiaomi/fire
   ```
2. **Apply required `fox_16.0` tree patches (SELinux HAL labels, `ld.config.txt`, `system/vold/Decrypt.cpp`):**
   ```bash
   python3 device/xiaomi/fire/scripts/patch_fox_tree.py --fox-root /path/to/orangefox
   ```
3. **Compile (`fox_16.0`):**
   ```bash
   export ALLOW_MISSING_DEPENDENCIES=true
   export FOX_BUILD_DEVICE=fire
   export LC_ALL=C
   source build/envsetup.sh
   lunch twrp_fire-bp2a-eng
   mka -j2 adbd vendorbootimage
   ```
4. **Verify compiled `vendor_boot.img`:**
   ```bash
   python3 device/xiaomi/fire/scripts/verify_vendor_boot.py \
     out/target/product/fire/vendor_boot.img \
     --expected-modules-load device/xiaomi/fire-kernel/vendor_ramdisk/modules.load
   ```

## Packing & Safe Flashing on `fire` (`md1img_a`)

On MediaTek `fire` with crDroid 16, `lk_a` ignores `vendor_boot_a` and loads recovery's `vendor_boot` from bytes `[66060288, 133169152)` (`[63 MiB, 127 MiB)`) inside `md1img_a` (`128 MiB`), leaving `[0, 63 MiB)` modem firmware and `[127 MiB, 128 MiB)` MTK footer intact.

1. **Back up your working `md1img_a` first** (via root ADB or `mtkclient`):
   ```bash
   adb shell 'su -c "dd if=/dev/block/by-name/md1img_a of=/sdcard/backup_md1img_a.img bs=1M"'
   adb pull /sdcard/backup_md1img_a.img .
   ```
2. **Splice `vendor_boot.img` cleanly into your `md1img_a` backup:**
   ```bash
   python3 scripts/pack_md1img.py \
     --stock-md1img backup_md1img_a.img \
     --vendor-boot out/target/product/fire/vendor_boot.img \
     --output md1img_orangefox.img
   ```
3. **Flash ONLY `md1img_a` in Fastboot (NEVER flash `boot_a`):**
   ```bash
   adb reboot bootloader
   fastboot flash md1img_a md1img_orangefox.img
   ```
   Do **NOT** run `fastboot reboot recovery` (forcing the `boot-recovery` flag into `misc` can trap MediaTek bootloaders in recovery loops if boot fails). Instead, hold **`Vol+`** and run:
   ```bash
   fastboot reboot
   ```
   If you ever get stuck booting recovery, restore `backup_md1img_a.img` to `md1img_a` over MediaTek BROM using `mtkclient`:
   ```bash
   python3 mtk.py w md1img_a backup_md1img_a.img
   ```

## Running Unit Tests

```bash
uv run --with pytest pytest -v
```
