# 板级内核

本目录保存内核 profile 和配置，构建/导出脚本位于 `make-openwrt/scripts/`。三个 Amlogic 目标均使用 Linux 6.12.111，集成 PiKVM 和 `vendor/meson-codec/` 的完整补丁系列。

初代 Orange Pi Zero 使用全志 ARMv7 配置和 PiKVM 补丁，内核为 Linux 6.12.58，包含回移的 6.12.111 HID 生命周期修复。构建和导出从 [resources/](../../resources/README.md) 读取锁定的原始配置、459 个补丁和启动文件。完整系统通过 `./remake build --board orangepi-zero` 构建，产物使用 OpenWrt rootfs。

`remake build` 会在默认内核导出缺失时自动构建。单独构建并导出时，可从项目根目录运行：

```sh
./make-openwrt/scripts/build-kernel.sh n1 --export-dir output/kernel/n1-release
```

构建器保留源码工作树，缓存默认 `work/kernel/`。导出器将同次构建的内核镜像、DTB 和模块转换成供 OpenWrt 镜像组装使用的归档，生成摘要与来源记录。Debian 内核包用作中间产物。

N1 DTB 的 USB glue 父控制器固定 peripheral，独立 DWC3 子控制器为 host，用于启动 U 盘；DWC2 为 peripheral。GXL MDIO multiplexer 内置，视频模块先加载 `meson-vdec`，再加载 `meson-venc`。

内核导出中的空 initramfs 仅作占位；镜像组装时必须用目标系统的 BusyBox、blkid 和依赖库生成 UUID 解析 initramfs，经 QEMU 运行依赖检查后替换。启动时等待 UUID 对应的块设备，挂载 Btrfs 后 switch_root；升级校验拒绝缺少解析器的旧载荷。内核、DTB、模块和固件必须匹配；节点出现不能替代完整 KVM 功能验证。

用目标名选择对应板级配置：

```sh
./make-openwrt/scripts/build-kernel.sh onecloud --export-dir output/kernel/onecloud
./make-openwrt/scripts/build-kernel.sh onecloud-pro --export-dir output/kernel/onecloud-pro
```

OneCloud 使用 ARM zImage、Meson8b 板级补丁和 HCODEC enablement；直接根分区启动要求 Btrfs、存储、USB 主控制器及 PHY 内置。Pro 额外加入 Octopus Planet DTS，导出时按 GXM USB compatible 检查并固定 glue peripheral；DWC3 host 和 DWC2 peripheral 子节点保持原有角色。导出记录包含板型及 DTB 摘要，不允许把其他板型的导出目录用于组装。

OneCloud 板型配置指定 `cma_mib: 128`，组装时写入 `uEnv.txt` 的 `cma=128M`。1080p 下 FFmpeg 编码队列和 HCODEC 工作区会耗尽内核默认的 64 MiB CMA，表现为 `avcodec_receive_packet` 返回 `-12`、内核 `cma: alloc failed` 和浏览器黑屏。板级 USB helper 由 `S19one-kvm-platform` 在应用启动前执行，通过 `/sys/class/usb_role/c9040000.usb-role-switch/role` 设置 `device`；OpenWrt 的默认 `rc.local` 没有这项设置。

板级补丁和 OneCloud 配置来自本地旧工程 `One-KVM-RUST-build/kernel/`：OneCloud 原始系列来自 hzyitc / Armbian Meson 6.12，保留作者与来源头；Pro DTS 来自 ophub/unifreq（Flippy）。本仓库补充直接挂载 Btrfs 根分区所需配置，继续使用当前 Meson codec 与 PiKVM 补丁系列。

## Seeve RK3399

使用重打包后的 PiKVM 源码 `work/kernel/tarballs/linux-6.1.141.tar.xz`，归档顶层为
`linux-6.1.141/`。Seeve 独立构建 Image、modules 和 dtbs，运行版本为
`6.1.141-ipkvm-release`，Debian 包版本为 `6.1.141`。

```sh
./remake build --board seeve-rk3399 --kernel-reference-dir /path/to/seeve-reference
```

`--kernel-reference-dir` 包含原版 Seeve 固件的前 16 MiB
（`seeve-loader-prefix.bin`），以及该镜像 `lib/firmware/brcm/` 下的
`brcmfmac4356-sdio.bin`、`brcmfmac4356-sdio.txt` 和
`brcmfmac4356-sdio.clm_blob`。四项均按板级配置校验 SHA-256 并随内核导出。
`remake build` 使用 aarch64 musl 和 RKMPP 特性，默认组装 DOS 磁盘镜像到
`output/images/seeve-rk3399-ophub/`。引导区由原版加载器、独立 ext4 BOOT 分区
和 UUID 根分区配置组成。此目标的 OTA 与系统内 eMMC 安装未启用。
