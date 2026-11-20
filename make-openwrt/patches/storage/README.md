# ophub storage patches

`0001-openwrt-install-amlogic-add-s805-onecloud.patch` extends the original
`luci-app-amlogic/root/usr/sbin/openwrt-install-amlogic` shell script pinned by
`config/upstreams.lock.json`. `prepare-ophub-storage.py` checks the upstream
SHA-256 before applying this patch, then applies the existing shared project
adaptations (1 GiB root slots, ext4 SHARED, PARTUUID root selection).

The S805 branch uses local model ID `805`, discovers eMMC via its sysfs MMC
type when boot hardware partitions are not exposed, and preserves the existing
U-Boot. Its BOOT remains at 16–272 MiB with FAT16 / 4 KiB clusters. It backs up
the first 16 MiB to `/root/BackupOldBootloader-S805.img`, checks the reserved
bytes after fdisk, and retains the bootdev-aware ARM `boot.scr` / `uImage`.
Model selection, fdisk, formatting, tar copying and configuration snapshots
continue to use the upstream installation flow. No separate installer is staged.
