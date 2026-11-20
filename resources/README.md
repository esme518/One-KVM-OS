# 原版构建资源

本目录只保存构建实际需要的原版文件，不保存原版系统分区、完整磁盘镜像、编译后的项目内核或构建缓存。资源数据约 4.2 MiB，加上文件摘要清单约 4.3 MiB；最大单个压缩包约 1.8 MiB，可直接纳入 Git。

| 文件 | 原版内容 | 用途 |
| --- | --- | --- |
| `orangepi-zero-armbian.tar.xz` | 官方 Armbian 镜像的前 4 MiB、原版 boot.cmd/boot.scr、环境文件、图片和主线标记 | Zero 保留 SPL/U-Boot 和启动脚本；约 260 KiB |
| `orangepi-zero-kernel-inputs.tar.xz` | 官方 Armbian v25.11.1 配置、series.conf、459 个启用的原始补丁及 LICENSE | Zero 内核构建；约 385 KiB，无需克隆完整 Armbian build 仓库 |
| `oec-turbo-loader.tar.xz` | OECT 原版前 180 MiB 保留区及 GPT 布局 | OECT 保留厂商引导字节；约 735 KiB |
| `onecloud-burn.tar.xz` | DDR、UBOOT_COMP、bootloader、resource、烧录配置和锁定的 AmlImg 工具 | OneCloud USB Burning Tool 打包；约 833 KiB，不包含原版 boot/rootfs 分区 |
| `upstream-binaries.tar.xz` | N1 U-Boot、N1/Pro overload、N1 Wi-Fi 固件 | 共用的大文件集中压缩，约 1.8 MiB |
| `upstream/` | ophub 原版启动脚本、inittab、设备数据库、TF/eMMC/备份脚本和各来源 LICENSE | 小文件保留原文，便于查看和对比 |

`manifest.json` 记录上游 URL/提交、原始镜像 SHA-256、压缩包及每个展开文件的大小和摘要；所有文件引用使用相对路径。`sha256sums` 用于检查实际存放的文件：

```sh
cd resources
sha256sum -c sha256sums
```

## 构建与迁移

构建器通过 `make-openwrt/scripts/original_resources.py` 校验本目录，直接使用已提取的 ophub 启动脚本、U-Boot 和板级固件。OpenWrt、feeds 和应用源码按各自的锁和构建选项准备。

压缩资源按需展开到 `work/original-resources/`，不写回本目录。可显式把展开缓存放到大硬盘：

```sh
export ONE_KVM_RESOURCE_CACHE=/mnt/sda/one-kvm-cache/original-resources
export TMPDIR=/mnt/sda/one-kvm-cache/tmp
mkdir -p "$ONE_KVM_RESOURCE_CACHE" "$TMPDIR"
```

迁移时复制或克隆项目（包括本目录），在新位置运行 `remake build`。旧编译工作区可能包含工具链生成的绝对路径。内核导出归档使用相对路径，组装器兼容旧清单并优先读取导出目录内的同名文件。

Orange Pi Zero 的内核和引导输入直接从本目录读取。内核锁定版本和原始补丁摘要见 `manifest.json` 中的 `orangepi-zero-kernel-inputs` 条目，历史启动文件及其来源见 `orangepi-zero-armbian` 条目。

OneCloud 线刷打包默认使用拆好的原版部件，无需模板整镜像或单独指定 AmlImg：

```sh
./remake pack-burn --board onecloud \
  --image-manifest output/images/onecloud/image-manifest.json \
  --output output/images/onecloud-burn
```

## 更新原版输入

更新锁定版本后，从对应的干净 checkout 和校验过的参考导出重新提取到新目录；导入器拒绝覆盖已有目录并在全部提取成功后发布结果：

```sh
python3 make-openwrt/scripts/import-original-resources.py \
  --workspace /path/to/prepared-workspace \
  --oect-export /path/to/verified-oect-kernel-export \
  --burn-assets /path/to/verified-onecloud-burn-assets \
  --output /path/to/new-resources
```

导入器保留现有的 Orange Pi Zero 资源包。其他输入的来源锁位于 `config/upstreams.lock.json`、`config/boards/oec-turbo.json` 和 `config/burn/onecloud.json`。上游许可随原始文件和内核资源包保留，AmlImg、DDR 和厂商引导部件由烧录来源锁和摘要校验。
