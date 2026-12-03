# OrangeFox build configuration for Xiaomi Redmi 12 4G (fire) - Android 16 GKI 6.6.

# Build identity
export FOX_BUILD_DEVICE="fire"
export FOX_BUILD_TYPE="${FOX_BUILD_TYPE:-Unofficial}"
export OF_MAINTAINER="danhcng3822f"
export BUILD_USERNAME="danhcng3822f"
export BUILD_HOSTNAME="OrangeFox"

# Build environment
export ALLOW_MISSING_DEPENDENCIES=true
export LC_ALL="C"

# Security
export OF_ADVANCED_SECURITY=0

# Virtual A/B, vendor_boot recovery & AIDL boot control
export FOX_VIRTUAL_AB_DEVICE=1
export FOX_VENDOR_BOOT_RECOVERY=1
export OF_USE_AIDL_BOOT_CONTROL=1
export OF_DYNAMIC_FULL_SIZE=9126141952
export OF_IGNORE_LOGICAL_MOUNT_ERRORS=1
export OF_NO_REFLASH_CURRENT_ORANGEFOX=1
export OF_ENABLE_ALL_PARTITION_TOOLS=1
export OF_ENABLE_LPTOOLS=1
export OF_USE_LZ4_COMPRESSION=1

# Encryption and data format handling (do not patch TigerKitty + KernelSU boot_a)
export OF_DONT_PATCH_ENCRYPTED_DEVICE=1
export OF_KEEP_FORCED_ENCRYPTION=1
export OF_DEFAULT_KEYMASTER_VERSION="4.1"
export OF_WIPE_METADATA_AFTER_DATAFORMAT=1
export OF_FORCE_DATA_FORMAT_F2FS=1
export OF_UNBIND_SDCARD_F2FS=1
export OF_BIND_MOUNT_SDCARD_ON_FORMAT=1
export OF_USE_DMCTL=1
export OF_FORCE_CASEFOLDING=1
export OF_NO_RELOAD_AFTER_DECRYPTION=1

# Screen and status bar
export OF_SCREEN_H=2460
export OF_STATUS_H=104
export OF_STATUS_INDENT_LEFT=110
export OF_STATUS_INDENT_RIGHT=110
export OF_HIDE_NOTCH=1
export OF_ALLOW_DISABLE_NAVBAR=0
export OF_CLOCK_POS=1

# Flashlight (aw3641e on kernel 6.6)
export OF_FLASHLIGHT_ENABLE=1
export OF_FL_PATH1="/sys/class/leds/torch-light0"
export OF_FL_PATH2="/sys/class/leds/flashlight"
export OF_USE_GREEN_LED=0

# Installer behavior
export OF_NO_TREBLE_COMPATIBILITY_CHECK=1
export OF_DISABLE_MIUI_OTA_BY_DEFAULT=1
export OF_NO_SPLASH_CHANGE=1
export FOX_INSTALLER_DISABLE_AUTOREBOOT=1

# Backup defaults
export OF_QUICK_BACKUP_LIST="/boot;/md1img;/dtbo;/persist_image;"

# Extra tools
export FOX_DELETE_AROMAFM=1
export FOX_USE_BASH_SHELL=1
export FOX_USE_NANO_EDITOR=1
