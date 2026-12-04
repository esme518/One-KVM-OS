# Meson 编解码固件

镜像组装将 `rootfs/lib/firmware/meson/` 安装到设备的 `/lib/firmware/meson/`。

- `venc/` 提供平台对应的 H.264 和 HEVC 编码固件。
- `vdec/meson8b_mjpeg.bin` 提供 S805 VDEC1 的 MJPEG 解码固件。它来自
  Amlogic 的 GPL-2.0-or-later `vmjpeg_mc` 数组，按小端 32 位字写出并补零
  至 16 KiB。SHA-256 为
  `fa99f5a7b12f95577c2ba9ff1697d8aa50524ec682df418f80de9f813dd87d34`。
  [Amlogic 固件源码](https://github.com/hardkernel/linux/blob/5aed95d35d252cafc75ce613a3a0052285662de2/drivers/amlogic/amports/m8/ucode/mjpeg/vmjpeg_mc.c)
