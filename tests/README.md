# 通用功能测试

QEMU 板级测试和虚拟机网页管理测试已独立到 `/root/code/ARM-Borad-VM`
（独立项目，包含 `qemu/tests` 和 `web/tests`）。旧 Renode 实验室与拓扑项目已退役并归档。

| 脚本 | 范围 |
| --- | --- |
| `test_boards.py` | 板型隔离、ARM 架构拒绝、Pro 型号选择、ophub eMMC 保留区、玩客云 OTG 启动顺序与角色切换 |
| `test_orangepi_zero.py` | Armbian 引导区及原版启动脚本保留、损坏参考资源拒绝、启动环境切根、补丁顺序和板级覆盖隔离 |
| `test_modalias.py` | USB/HID/SCSI 通用按需加载、开机扫描、无设备不加载、未知设备不阻断启动及官方 procd 配置保留 |
| `test_remote_access.py` | 客户端下载校验、架构拒绝、归档选择与无运行时清单的预装 |
| `test_boot_filesystem.py` | 真实 mkfs FAT16/FAT32 夹具，检查旧玩客云 U-Boot 所需的 BOOT 格式 |
| `test_first_boot_storage.py` | 真实临时 loop 磁盘首次初始化、中断续做、重刷残留签名和拒绝格式化无来源分区 |
| `test_stable_mac.py` | OneCloud / Pro 的 eFuse MAC 派生、随机兜底持久化、已有地址迁移、UCI 失败重试和 N1 隔离 |
| `test_onecloud_install.py` | 对锁定的 ophub 原始脚本应用 S805 补丁，执行分区参数分支，校验来源记录和 shell 语法 |
| `test_build.py` | 工作区保护、身份检查与 feeds 锁 |
| `test_docker_packages.py` | Docker 可选配置、内核支持、失败恢复和离线 APK 安装前校验 |
| `test_luci_profile.py` | 页面错误处理、网页配置和升级 ACL，以及出厂 DHCP、独立网页端口和初始化标记 |
| `test_hdmi_banner.py` | HDMI 横幅先于回车显示、应用 SQLite 配置只读访问、网卡选择和最终 inittab 摘要 |
| `test_luci_profile.py` | 页面错误处理、网页配置和升级 ACL |
| `test_upload.py` | 锁、身份拒绝、设置保留、文件校验及清理、无 Docker 升级 |
| `test_upload_http.py` | 通过真实 ARM uhttpd 验证直写 SHARED 的 IMG/XZ 上传和 CGI 会话传递 |
| `test_vm_upgrade.py` | VM 板型的 x86 镜像选择、packer 版本拒绝与 ARM 隔离；GPT 主备表、旧布局拒绝、GRUB 路径和写入失败恢复、重复挂载及错误磁盘拒绝 |
| `test_upgrade_boards.py` | 三板型身份和 USB/eMMC 布局、S805 U-Boot 校验、Pro 双引导配置及失败恢复、MAC 保留 |
| `test_oect_storage.py` | OECT GPT 主备表和 CRC、真实 XZ 解压、上传容量预算、更大介质上的 GPT 修复及 SHARED 格式化中断恢复 |
| `test_burn.py` | Amlogic 烧录文件名、固定引导资源校验、UUID/Btrfs 启动参数和保留升级程序 |
| `test_burn_layout.py` | 拒绝截断大于目标的 Btrfs；根分区挂载期间缩短范围、在线刷新并创建 ROOTFS2，重新挂载检查数据 |
| `test_root_initramfs.py` | UUID/PARTUUID 等待、挂载及切根流程，重复 UUID/超时/挂载失败处理，拒绝空或损坏的启动载荷 |
| `test_upgrade_slots.py` | 在临时 loop 磁盘执行真实备用槽位写入、配置与 SHARED 保留和启动结果清理；以真实 UCI 验证 USB/TF 与 EMMC_BOOT 标签的启动分区 UUID 绑定，校验当前 rootfs 和保留区未改变 |
| `test_online.py` | 发布站、清单、来源过滤、下载摘要和确认流程 |
| `test_application_features.py` | 全部 11 项应用功能的选择、旧版特性兼容，以及空特性/缺失功能的构建拒绝 |
| `test_sunxi_upgrade.py` | 初代 Zero 的 Armbian 环境切槽、重复升级、启动配置写入失败恢复、原版脚本不变及 `/dev/root` 别名解析 |

`verify_vm_upgrade.py` 是手动整机升级测试，需要 QEMU x86、OVMF、qemu-img 和 Python Paramiko。它仅修改以 `--base` 为只读后备盘创建的临时 QCOW2，并分别验证 LuCI 会话上传、在线目录下载、2→3→2 切槽、配置保留/重置、账号与密码保留以及引导区和 GPT 不变。传入不同版本的 `--base` QCOW2、`--update` 统一整盘 IMG 的 XZ 压缩包、`--catalog` 本地发布目录、`--firmware bios` 或 `uefi`；使用 `--output` 指定尚不存在的测试目录。默认使用 TCG 软件仿真，不代表已经完成 PVE、VMware 或物理 USB 采集验收。

测试使用临时 UCI 模拟程序、本地 HTTP 服务和不可刷写的 XZ 夹具。`test_upgrade_slots.py` 需要真实 `uci` 命令（可将宿主机构建的 UCI 加入 PATH），以验证升级后的 OpenWrt 挂载配置。`test_first_boot_storage.py` 仅写本次创建的临时 loop 磁盘，需要 root 和文件系统工具，条件不足时跳过。需要 Python 3、Node.js、Git 和常见 Linux shell 工具。

`test_hdmi_banner.py` 的真实终端检查会编译准备好的 OpenWrt `askfirst` 源码，确认提示信息先于按回车和登录出现；缺少 `work/onecloud-pack-test/build/openwrt` 中的 procd 源码或本机 C 编译器时只跳过该项。

`test_upload_http.py` 需要准备好的 OneCloud ARM rootfs 和 `qemu-arm-static`；可用 `ONE_KVM_UHTTPD_ROOT` 指定 rootfs。只在宿主临时目录收发测试数据，设备探测、权限服务和升级执行均使用夹具。

```sh
python3 -m unittest discover -s tests -p 'test_*.py'
```

应用源码准备与 ELF 校验测试位于 `package/one-kvm/tests/`，CI 单独运行。通用功能测试不替代硬件验收。

`test_onecloud_install.py` 默认使用 `resources/` 中的原版 ophub 脚本，校验 SHA-256 后应用实际补丁，不再要求已有 ophub checkout。可通过 `ONE_KVM_OPHUB_SOURCES=/path/to/workspace/sources` 指定原始 checkout 作对照。`test_original_resources.py` 验证项目迁移、压缩资源和展开缓存的损坏拒绝、原版线刷部件，以及不克隆 Armbian 仓库准备 459 个补丁的路径。

镜像打包后的真实分区与载荷可用以下命令只读验证（需要 root、loop 和挂载权限）：

```sh
python3 tests/verify_image.py --manifest output/images/onecloud-pro/image-manifest.json
```

检查原始/压缩镜像摘要、解压一致性、分区大小、引导载荷、应用架构、板级覆盖和实际 Pro 安装脚本的型号分支；通过 `qemu-arm-static` / `qemu-aarch64-static` 运行镜像内完整 kmod 的别名解析和依赖查询，确认真实 USB 别名可匹配，而不插入模块。输出同目录 `image-verification.json`。只挂载本次建立的只读 loop，不执行安装或写盘命令；`hardware_verified` 保持 false。

验证真实 APK 软件源、签名、`usbutils` 可见性以及 `strace` 下载和安装依赖解析：

```sh
python3 tests/verify_apk_repositories.py \
  --manifest output/images/n1/image-manifest.json \
  --apk work/n1-20261018/build/openwrt/staging_dir/host/bin/apk
```

此检查需要网络和同系列构建的宿主机 APK 3 工具。它只读挂载镜像，将 APK 配置和数据库复制到临时目录，在临时副本中运行 `apk update`、查询、`apk add --simulate strace`，并由 `apk fetch` 对照已签名仓库索引校验下载内容；不安装到宿主机或镜像。结果保存到镜像目录的 `apk-online-verification.json`。官方 buildbot 软件包不一定带单独的包签名，信任由仓库签名与索引中的包摘要建立。
