# One-KVM OS

基于 [ophub OpenWrt](https://github.com/ophub/amlogic-s9xxx-openwrt) 的目录和平台资源，原生运行 [One-KVM](https://github.com/mofeng-git/One-KVM)，使用 LuCI / Argon 管理系统。构建和槽位升级支持斐讯 N1、OneCloud（玩客云 S805）和 OneCloud Pro（S912）。初代 Orange Pi Zero（H2+）支持 SD 卡构建及双根分区升级，用户已确认基础使用正常；完整应用功能和升级仍需上板复验，步骤见 [Orange Pi Zero](documents/orangepi-zero.md)。

## 使用

以太网默认 DHCP，从路由器租约中找到设备地址：

| 服务 | HTTP | HTTPS | 登录 |
| --- | --- | --- | --- |
| One-KVM | 8080 | 8443 | 首次设置应用账号 |
| OpenWrt LuCI | 8081 | 8444 | root，出厂密码 `1234` |

两个服务分别管理端口、证书和账号。One-KVM 设置页“扩展”底部的“OpenWRT 系统管理”在新网页打开 LuCI；入口由镜像服务的 `ONE_KVM_OPENWRT=1` 标记启用，并在点击时读取当前 uhttpd 端口。

HDMI 控制台在系统初始化完成后自动显示 One-KVM Logo、版本、主机名、网卡 IPv4、Web UI 地址和帮助链接，按回车进入控制台登录流程。Web UI 协议和端口从应用保存的配置读取；网络或配置暂未就绪时显示等待提示。此横幅只接入 HDMI 的 `tty0`。

各板型镜像预装 GOSTC 客户端 `gostc`、EasyFrp 客户端 `easyfrpc`、EasyTier 的 `easytier-core` / `easytier-cli` 和 FRP 客户端 `frpc`。在 One-KVM 设置页的“扩展”中分别配置和启停，默认关闭自动启动。GOSTC 使用服务器地址、密钥和 TLS 设置；EasyFrp 使用管理端提供的完整连接 URL，每行一个。应用源码需包含 GOSTC 和 EasyFrp 的支持。构建时按 [remote-access.lock.json](config/remote-access.lock.json) 下载固定版本并校验 SHA-256。EasyTier 所需的 TUN 模块随内核导出并自动加载。

无线在 LuCI“网络 → 无线”配置；该菜单不依赖已识别的无线设备，插拔网卡后无需清理 LuCI 菜单缓存即可使用（规避上游菜单缓存不感知 uci 变化的问题，见 openwrt/luci#6422）。N1 采用 256 MiB FAT BOOT、两套各 1 GiB 的 Btrfs ROOTFS 和 ext4 SHARED；首次启动创建备用 rootfs 和共享分区。所有目标预装 htop、usbutils（`lsusb`、`usbreset`）和 USB ID 数据库，Docker、Compose 和 Dockerman 改为按需安装；保留容器所需的内核支持。应用与可选的 Docker 数据分别保存到 `/mnt/shared/one-kvm`、`/mnt/shared/docker`。

系统包管理器为 APK，沿用锁定 OpenWrt `main` 的 `CONFIG_USE_APK=y` 默认配置；OpenWrt 25.12 及之后版本也使用 APK，见[官方说明](https://openwrt.org/docs/guide-user/additional-software/apk)。安装、删除和更新索引分别使用 `apk add <包名>`、`apk del <包名>`、`apk update`。项目构建的应用包、LuCI 包管理和 Docker 离线安装采用同一套 APK 包格式。

三个目标还预装 OpenWrt 拆分的 `net-tools-netstat`、`net-tools-route` 和 `mii-tool`，`netstat` / `route` 通过 alternatives 选择完整 net-tools 实现；`ifconfig`、`arp` 由 BusyBox 提供，显式启用 ARP 命令。

Docker APK 可在已配置的构建工作区单独生成，默认只导出 Docker CLI、daemon 和用户态依赖；`--with-compose` 加入 Compose，`--with-dockerman` 加入管理界面及 Compose：

```sh
python3 make-openwrt/scripts/build-docker-apks.py \
  --workspace "$PWD/work/n1-release" --output "$PWD/output/docker-apks" --jobs 6
```

将完整输出目录复制到同一工作区构建的 N1 固件，运行 `python3 install.py`。安装器验证内核依赖记录和文件摘要，通过 APK 从本地签名仓库安装，不下载滚动源内核模块。详细说明见 [Docker APK 构建与安装](package/docker/README.md)。

One-KVM 在本系统通过 UCI 和 ubus/netifd 管理 USB 有线网络桥接。支持 DHCP、静态 IPv4 以太网上联和已有普通网桥，包含关闭、失败和重启恢复。普通 Wi-Fi 客户端和 VLAN 过滤网桥暂不自动桥接。

## 构建

本项目生成搭载 One-KVM 的 OpenWrt 固件。板级引导文件和补丁从 [resources/](resources/README.md) 校验读取，展开缓存位于 `work/` 或 `ONE_KVM_RESOURCE_CACHE`。

OpenWrt 源码、feeds 和平台资源使用 `config/upstreams.lock.json` 的固定提交。One-KVM 应用代码在独立的 `../One-KVM` 项目维护，本项目不叠加应用补丁；特定板子的硬件适配可在本项目保留。媒体依赖版本沿用 One-KVM ARM64 构建输入，锁定在 `config/native-dependencies.lock.json`，使用 OpenWrt musl 工具链；FFmpeg 使用固定的 `ffmpeg-rockchip` 提交，N1 通过 V4L2 M2M 使用硬件编码。

运行 `remake build` 即可准备和配置工作区、构建或复用板级内核、编译应用和 OpenWrt，再组装镜像。网页构建需要 Node.js 20.19+ 或 22.12+ 和 npm。

```sh
MAKE_JOBS=12 ./remake build --board n1 --workspace "$PWD/work/n1-release" \
  --output "$PWD/output/images/n1-release" --os-version stable-1.0.0 --jobs 6
```

首次构建请指定一个新工作区。再次运行会复用有效的工作区配置和 `output/kernel/<board>/` 下匹配板型的内核导出。可通过 `--kernel-dir` 复用另一个已导出的内核。使用 `ROOTFS_ONLY=1` 可只构建应用和 OpenWrt rootfs。`prepare`、`configure` 和 `pack` 也可以单独运行，内核的独立构建见 [内核说明](config/kernel/README.md)。

默认应用源码来自 `../One-KVM`。构建复制其当前工作树到工作区 `build/one-kvm-source`，包含未提交修改、新文件和删除，排除 Git 忽略的文件及 `.git`。

使用其他本地 clone 时加 `--application-source /path/to/One-KVM`。从远端拉取时使用以下选项替代本地源：

```sh
./remake build --board n1 --workspace "$PWD/work/n1-release" \
  --application-url https://github.com/mofeng-git/One-KVM.git \
  --application-ref 'branch-tag-or-commit' --jobs 6
```

省略 `--application-ref` 时拉取远端 HEAD；正式发布建议指定完整提交。远端版本必须已包含 One-KVM 的 OpenWrt 支持及网页依赖锁。每次构建记录实际提交、本地修改状态和源码快照摘要，组装时校验应用与该快照一致。媒体依赖仍校验实际构建输入摘要，应用提交变化无需重新锁定媒体库。

版本号为示例，可按发布命名调整。镜像组装需要 root 和 loop 挂载权限。APK、ELF 和来源清单输出到 `output/one-kvm/`，镜像及摘要输出到指定目录；日志在工作区 `logs/`。软件包细节见 [package/one-kvm](package/one-kvm/README.md)。

## x86_64 虚拟机

`vm` 目标使用锁定的 OpenWrt `x86/64` 内核和 musl 工具链，生成兼容 BIOS / UEFI 的 4 GiB 磁盘镜像，同时导出 QCOW2（PVE / KVM）、VMDK（VMware）和压缩 RAW。使用软件视频编码，采集卡和串口控制器通过虚拟机平台的 USB 直通连接。

```sh
MAKE_JOBS=12 ./remake build --board vm --workspace "$PWD/work/vm" \
  --os-version testing-vm --jobs 16
```

无需单独导出 ARM 内核。产物位于 `output/images/vm/`，该目录必须尚不存在，以免覆盖已有镜像。也可设置 `IMAGE_OUTPUT_DIR` 指定新的输出目录。已构建的工作区可通过 `./remake pack --board vm --workspace "$PWD/work/vm" --output /path/to/new-output --os-version testing-vm` 再次导出。

建议虚拟机分配 2 个以上 CPU、2 GiB 以上内存及一张网卡，将系统盘放在第一块磁盘，使用 VirtIO 或 SATA；UEFI 关闭 Secure Boot。第一张网卡以 DHCP 获取地址；One-KVM 为 `http://IP:8080`，LuCI 为 `http://IP:8081`，SSH 为 `root` / `1234`。One-KVM 首次启动设置应用账号。

升级版采用 GPT、64 MiB FAT BOOT、两个各 1 GiB 的 ext4 ROOTFS 和独立 ext4 SHARED（`/mnt/shared`），初始虚拟磁盘为 4 GiB。同一份 `.img.xz` 同时用于首次安装和固件升级，不再单独导出升级包：安装时解压为 IMG 写入虚拟磁盘，或使用从该 IMG 转换的 QCOW2 / VMDK 导入；升级时在 LuCI“系统 → 固件升级”上传原来的 `.img.xz`。4 GiB 未压缩 IMG 超过当前网页单次上传限制，网页升级请使用 XZ。

升级只读取镜像中的 BOOT 和第一套 ROOTFS，不复制镜像中的备用槽和数据分区，因此不会用镜像的空数据分区覆盖现有 SHARED。在线发布清单和下载校验使用同一份 `.img.xz`；公网更新服务器需要另行发布 VM 固件，本地构建不会自动发布。旧版精简升级包仍可校验，但新构建只提供统一整盘镜像。

升级校验 GPT 主备表、板型、布局、x86 内核及应用架构，写入备用 ext4 系统槽，回读校验后通过 GRUB 切换 `root=PARTUUID`。仅修改备用系统和 BOOT 中的内核、配置文件，不修改运行磁盘的分区表和引导程序。SHARED、应用账号、SSH 密码和主机密钥保留；网络配置可选择保留或恢复出厂。尚无启动失败自动回滚。

此前单 ROOTFS、数据位于第三分区的 VM 镜像不能直接使用槽位升级，需要先导入新的双槽镜像并迁移原数据；升级程序会拒绝旧布局，不会自动重新分区或格式化数据。

## OneCloud / OneCloud Pro

| `--board` | 架构 | 内核 DTB | 输出 |
| --- | --- | --- | --- |
| `onecloud` | ARMv7 / Cortex-A5 / musl hard-float | `meson8b-onecloud.dtb` | USB/TF 原始磁盘镜像 |
| `onecloud-pro` | AArch64 / musl | `meson-gxm-octopus-planet.dtb` | USB/TF 原始磁盘镜像；ophub eMMC 安装脚本 |

两者使用相同构建命令，将上面的 `--board n1` 和工作区、输出目录替换为对应目标即可。默认工作区为 `work/<board>`。OneCloud 使用 Cortex-A5 工具链和 ARMv7 rootfs，构建前运行 `rustup target add armv7-unknown-linux-musleabihf`。

OneCloud 的标准 ARMv7 硬浮点包架构为 `arm_cortex-a5_vfpv4`，工具链和软件包均按 Cortex-A5 / VFPv4 编译，使用该架构的官方 APK feeds。官方 `armsr/armv7` target 仓库实际提供 Cortex-A15 软件包和另一套内核，因此 OneCloud 镜像不启用它；本机内核与模块由项目匹配导出。旧版 `arm_cortex-a5_neon-vfpv4` 镜像指向了不存在的官方 feeds，不能仅修改仓库 URL 当作标准架构固件使用，应刷入重新编译的标准架构镜像。

USB 外设驱动使用 OpenWrt 官方 hotplug 接口按需加载：USB、HID 和 SCSI 的设备添加事件将 `MODALIAS` 交给官方 `kmod` 包的完整 modprobe，解析设备别名、依赖、参数和黑名单；原有 kmodloader 继续处理 OpenWrt 启动清单。`/etc/modules.conf` 通过 `modprobe.d/00-openwrt.conf` 链接共享给完整 modprobe。开机在 One-KVM 启动前扫描已连接设备的 sysfs 别名，覆盖没有设备节点的 USB 接口。镜像保留匹配内核的驱动文件，不预加载全部 USB 驱动，也不增加常驻进程；摄像头和 USB 音频同样按设备发现加载，gadget 功能模块仍按平台启动要求加载。该机制是本项目基于官方接口的适配，设备仍需相应的内核驱动和固件；拔出设备后不主动卸载共享驱动。

已有 rootfs 和匹配内核时，可以只测试镜像打包：

```sh
./remake pack --board onecloud-pro \
  --workspace "$PWD/work/onecloud-pro" \
  --rootfs "$PWD/work/onecloud-pro/build/openwrt/bin/targets/armsr/armv8/openwrt-armsr-armv8-generic-rootfs.tar.gz" \
  --kernel-dir "$PWD/output/kernel/onecloud-pro" \
  --output "$PWD/output/images/onecloud-pro" \
  --os-version testing-onecloud-pro-1
```

OneCloud 的 rootfs 路径使用 `armsr/armv7/openwrt-armsr-armv7-generic-rootfs.tar.gz`。同架构 rootfs 可复用，组装会重新应用板级文件并校验应用 ELF 架构和来源记录。输出包含 `.img`、`.img.xz`、`image-manifest.json` 和 `sha256sums`。XZ 自动选择线程数，压缩内存上限为 4 GiB。

Pro V1.1 / V1.2 共用同一镜像及 `u-boot-zyxq.bin`。从 USB/TF 启动后，运行 `openwrt-install-amlogic no`，按 ophub 型号表选择 `201`（V1.1）、`213`（V1.2）或 `214`（V1.2 Flash-NewOS）；也可直接传入 ID，例如 `openwrt-install-amlogic no 213 "" ext4`。安装会重新分区并清除 eMMC 原系统；保留区和 BOOT 位置沿用锁定版 ophub OpenWrt 的实际型号分支，ROOTFS1/2 各 1 GiB，SHARED 为 ext4。N1 同样沿用 `openwrt-install-amlogic` 命令，不额外提供项目专用命令别名。

OneCloud S805 的 USB/TF 镜像需要设备已安装支持 `boot.scr` 的 hzyitc OneCloud U-Boot；它使用 ARM `uImage` / `bootm`。BOOT 使用 FAT16、4 KiB 簇和固定根目录，以兼容旧 U-Boot 的 FAT 读取实现；FAT32 根目录跨簇时可能在读取 `boot.scr` 阶段反复报 `Invalid FAT entry`。

首次启动同步初始化 ROOTFS2 和 ext4 SHARED，完成挂载后才启动 One-KVM。初始化记录绑定 ROOTFS1 的 Btrfs 文件系统 UUID 和磁盘布局，中断后可继续未完成步骤；没有初始化记录的异常已有分区不会自动格式化。OneCloud / Pro 在各自的 `rc.local` 中于系统初始化结束时关闭红、蓝灯并点亮绿灯，同时取消设备树默认的灯光活动触发器。

OneCloud / Pro 首次启动在 DHCP 前设置固定 MAC：优先保留已有地址，否则读取 eFuse 的 13 字节序列号（S805 为 `OCP`，S912 为 `ODC`），取 SHA-256 后 5 字节并加上 `02` 前缀。eFuse 不可读时随机生成一次；地址保存在 `/etc/one-kvm-image/eth0.mac` 和 `/etc/config/network` 的 `eth0` device 配置中，普通重启复用。N1 不启用该算法；固定 IP 仍需在 DHCP 服务器绑定租约。

OneCloud Pro 在 OpenWrt 启动模块列表中预加载 `mdio-mux-meson-gxl`，使网口能够连接外部 PHY 并获取 DHCP 地址。此驱动编译为模块时，漏加载会导致 `Cannot attach to PHY (error: -19)` 和 `eth0` 无法启动；镜像验证同时检查加载配置、真实设备别名和目标驱动解析。

从 TF/USB 启动后，S805 复用锁定版本 ophub 原始 `openwrt-install-amlogic` shell 脚本，在其型号表和安装流程中增加 S805 分支，不另写安装器。运行 `openwrt-install-amlogic no` 后选择本项目新增的本地型号 `805`，或直接执行 `openwrt-install-amlogic no 805 "" ext4`。交互选择、fdisk 分区、格式化、tar 复制和初始 `/etc` 快照都沿用 ophub 流程；不再使用独立安装器的 `--install` 参数。

S805 通过 sysfs 的 MMC 类型识别 eMMC，兼容未暴露 `mmcblk*boot0` 的内核；要求现有 BOOT 位于 16–272 MiB，ROOTFS 从 272 MiB 开始。写入前将 eMMC 前 16 MiB 备份到当前 TF/USB 系统的 `/root/BackupOldBootloader-S805.img`。S805 分支保留 U-Boot、环境区和厂商分区数据，校验 fdisk 仅改变 DOS 磁盘 ID 和分区表项；BOOT 使用 FAT16 / 4 KiB 簇，保留 ARM `uImage` 和使用 `${bootdev}` 的启动脚本，根分区通过 `root=UUID=` 的文件系统 UUID 启动。安装会清除 eMMC 原系统，TF/USB 的 SHARED 数据暂不迁移；完成后关机、拔掉启动介质，再从 eMMC 启动。旧版 TF 镜像可单独上传生成的同名 shell 脚本，无需重刷。

S805 普通镜像的安装实现保留现有引导程序，不套用 S9xxx 的写入偏移；另提供独立的 USB Burning Tool 烧录版，见下文。三款板型均显示“系统 → 固件升级”，分别校验板型、架构和 USB/eMMC 布局。S805 升级配对的 `uImage`、initramfs 和 DTB，通过支持 `LINUX` 变量的 `boot.scr` 切换槽位；Pro 同步更新 `uEnv.txt` 和 `extlinux.conf`。打包和本地 loop 安装验证不能替代实机启动、USB gadget 和采集验收。

## 玩客云 USB 线刷版（burn.img）

S805 玩客云可从已组装、带 `image-manifest.json` 的普通镜像生成 Amlogic USB Burning Tool 烧录容器。实现参考 `../One-KVM-RUST-build/lib/package.sh`，保留锁定模板的 DDR、U-Boot 和板级资源，将新的 boot/rootfs 转为 Android sparse 后由 AmlImg 打包。它不是普通镜像改后缀，不用于在线升级，也不直接写入 TF 卡或 U 盘。

```sh
./remake pack-burn \
  --image-manifest /path/to/onecloud/image-manifest.json \
  --output "$PWD/output/images/onecloud-burn" \
  --filename One-KVM-RUST_by-SilentWind_Onecloud_v0.2.9_261029.burn.img
```

默认读取仓库内的 `commands.txt`、六个固定引导资源和 AmlImg，也可通过 `--burn-assets` 提供拆分后的文件。工具与引导资源的 SHA-256 由 `config/burn/onecloud.json` 校验。目前只支持 S805 OneCloud，需要 root、loop/mount、`img2simg`、`simg2img`、cpio、mkimage、文件系统工具和 QEMU ARM。

烧录版与卡刷版共用 Btrfs ROOTFS1/ROOTFS2、独立 ext4 SHARED 和同一套固件升级程序。封装时 `4.bootloader.PARTITION` 保持与原厂模板逐字节一致。此前修改其中 7 字节与线刷失败相关，但尚缺烧录日志或串口证据来确定失败阶段和根因。

原厂分区表中的 ROOTFS1 大于实际写入的 Btrfs 文件系统。首次启动按当前分区和文件系统容量调整第二分区表项的长度，不绑定原厂 MBR 摘要或根 UUID；只检查文件系统能否完整放入目标范围，避免截断数据。修改后用 `partprobe` 在线刷新分区范围，然后按 ophub 的布局创建 ROOTFS2 和 SHARED；刷新失败则报错停止。

三款板型使用配套 initramfs 解析 `root=UUID`，挂载 Btrfs 后进入 OpenWrt；UUID 切槽不依赖 DOS 磁盘 ID，但仍需要正确的分区表。镜像组装会从目标 rootfs 构建并运行检查 initramfs，烧录打包和升级校验均拒绝空占位载荷。One-KVM / Docker 数据仍位于 `/mnt/shared`，固件升级入口保持启用。LuCI 状态继承源镜像，也可通过 `--disable-luci` 关闭。

产物包含 `.burn.img`、`burn-manifest.json` 和 `sha256sums`。打包时自动执行容器解包回读、两分区 sparse 还原摘要校验、bootloader 与原厂模板的摘要一致校验（不修改任何字节），以及 One-KVM、GOSTC 和标准升级载荷的目标运行时检查。日常升级使用普通 `.img` / `.img.xz`，与卡刷版相同；`.burn.img` 仅用于 USB Burning Tool 首次烧录。烧录会覆盖原有 eMMC 系统和数据；这些检查不代表已经完成实机烧录启动、采集或 USB 验收。

## 升级

### OEC Turbo / OECT（RK3566）

OECT 整合镜像使用 OpenWrt / LuCI、One-KVM Rust 和独立的固件升级适配器，板型为 `oec-turbo`。引导区及内核来自本地已锁定的 `Armbian_26.08.0_rockchip_wxy-oect_bookworm_6.1.141-ipkvm-release.img`；这里只复用匹配的内核、模块、设备树和厂商引导字节，根系统为 OpenWrt。导入器校验完整参考镜像 SHA256，使用通用 OEC/OECT 设备树，并将 `/usb@fcc00000` 设为 `peripheral`，保留另一控制器的 `host` 模式。

已有内核导出时可直接运行 `./remake build --board oec-turbo`。首次建立该板的内核导出可使用锁定参考镜像，导入后可独立复用：

```sh
python3 make-openwrt/scripts/import-oect-kernel.py \
  --image /path/to/Armbian_26.08.0_rockchip_wxy-oect_bookworm_6.1.141-ipkvm-release.img \
  --output "$PWD/output/kernel/oec-turbo"
./remake build --board oec-turbo --os-version testing-oec-turbo-1
```

工作区和 ARM64 rootfs 路径可替换为当前构建路径。GPT 的 BOOT 保留在 180 MiB，容量为 511 MiB，使用 ext4；ROOTFS1 从 692 MiB 开始，使用 Btrfs。首次启动修复更大介质上的 GPT 备份表位置，创建等大的 ROOTFS2 和剩余空间上的 ext4 SHARED；初始化中断可继续。GPT 元数据以外的厂商引导字节保持一致，首次安装沿用 OECT 的整盘镜像刷写流程，不提供 Amlogic 的 `openwrt-install-amlogic` 命令。旧 Armbian 的两分区系统需要先安装完整的新镜像，不能直接使用本项目的槽位升级。

网络默认 DHCP；One-KVM 为 `http://IP:8080`，LuCI 为 `http://IP:8081`，SSH 默认 `root` / `1234`。LuCI“系统 → 固件升级”可上传 OECT 的 `.img.xz` 或 `.img`，校验板型、GPT 主备表 CRC、启动载荷和 initramfs 后写入备用槽位，同步切换 `uEnv.txt` 和 `extlinux.conf`。升级保留 SHARED、密码和 SSH 主机密钥，网络配置可选择保留；不改动分区表和厂商引导区。在线发布清单同样支持 OECT，公网版本需要另行发布。

磁盘级测试覆盖 GPT 扩展、中断恢复、XZ 校验、真实槽位写入和配置保留。镜像构建及这些测试不等同于 OECT 实机启动、USB 和升级后重启验收。

LuCI“系统 → 固件升级”支持 `.img` / `.img.xz`，推荐直接上传 `.img.xz`，无需解压。上传和下载均直接写入 SHARED，不经 `/tmp` 中转；上传完成后自动校验。受当前 uhttpd 限制，单次上传需小于 2 GiB，较大的 IMG 请使用 XZ 压缩格式。在线更新预设 `https://update.one-kvm.cn` 的 `stable` 通道，也可改用其他固件网站或 GitHub 仓库；校验通过后确认升级。

升级写入备用 rootfs，保留 SHARED、SSH 密码、主机密钥及 OneCloud 系列已保存的 MAC，网络配置可选择保留。仅操作当前启动磁盘，不改分区表或引导程序；尚无断电自动回滚。旧 OneCloud 镜像的 `boot.scr` 固定加载 `uImage`，需要先刷入新版整合镜像才能使用升级功能。发布网站使用预生成目录和静态文件，无需常驻应用服务；部署及 GitHub 发布方式见 [upgrade-server](upgrade-server/README.md)。

## 目录

| 目录 | 内容 |
| --- | --- |
| `config/` | 板级配置、内核输入、feeds 和来源锁 |
| `make-openwrt/` | 构建脚本、补丁及公共/平台/板级系统文件 |
| `package/` | One-KVM 软件包和媒体库配方 |
| `vendor/meson-codec/` | Meson 驱动、补丁和固件 |
| `upgrade-server/` | 独立固件发布网站 |
| `tests/` | 通用功能测试 |

`work/`、`output/`、`documents/` 为本地资源，不提交。系统覆盖按公共 → 平台 → 板级合并。

已验证 N1 启动、存储、服务和有限无线连接；复杂输入编码仍有超时，完整采集、USB 功能及实机槽位升级尚未完成验收。本次源码整理后需完整构建，现有本地旧产物不代表当前源码。

根目录 [LICENSE](LICENSE) 为 GPL-2.0；One-KVM 应用遵循 AGPL-3.0-only，各依赖和固件保留原有许可及来源。


## QEMU 虚拟机管理

QEMU 模拟器和本地虚拟机管理网页已独立为 `/root/code/ARM-Borad-VM`
（独立项目）。该目录包含 OneCloud / N1 板级模型、CLI、镜像处理和 Web 管理端；
原 One-KVM-OS 仓库不再包含 `simulation/`。
