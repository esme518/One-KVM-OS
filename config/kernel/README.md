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

OneCloud 板级补丁来自 hzyitc / Armbian Meson 6.12，Pro DTS 来自 ophub/unifreq（Flippy）。本仓库保留作者与来源头，并补充直接挂载 Btrfs 根分区所需的配置、Meson codec 和 PiKVM 补丁。

## OEC Turbo 与 Seeve

两个板型都从 ophub Rockchip BSP 的 `main` 分支固定提交构建。构建器缓存 Git 对象，
对独立源码工作树依次应用 `make-openwrt/patches/kernel/rockchip/` 和对应板级目录中的补丁，
再编译 Image、模块和 DTB。运行版本为 `6.1.141-ipkvm-release`。[来源锁](sources.lock.json)

```sh
./remake build --board oec-turbo
./remake build --board seeve-rk3399
```

默认导出位于 `output/kernel/<board>-bsp-<commit前12位>/`，导出清单记录固定上游提交。
修改板级配置或补丁后，可用 `build-kernel.sh <board> --export-dir <目录>` 重新导出，再用
`remake build --board <board> --kernel-dir <目录>` 组装。

OECT 使用与原镜像启动载荷相同的 OEC 设备树，`/usb@fcc00000` 用于 gadget，
`/usb@fd000000` 用作 host。Seeve 的设备树配置 RKMPP、VOPB HDMI 路由和独立 USB host。
组装时自动从仓库资源读取原版引导区及 Seeve 无线固件。[资源说明](../../resources/README.md)
