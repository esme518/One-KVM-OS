# One-KVM OpenWrt 软件包

`build-openwrt.sh` 使用锁定的 OpenWrt musl 工具链编译网页、媒体库和 One-KVM，再由本目录配方安装 ELF、来源清单、UCI 配置及 procd 服务。完整构建命令见 [项目 README](../../README.md#构建)。

## 源码与依赖

应用功能、跨系统适配和通用硬件后端在独立的 `../One-KVM` 项目维护，本目录不存放应用补丁。只有特定板子的硬件适配可留在 OS 项目。

`./remake build` 默认从 `../One-KVM` 复制当前工作树，包括未提交修改、新文件和删除；通过 `--application-source` 指定其他本地 clone，或通过 `--application-url` 和可选的 `--application-ref` 从远端拉取。源项目不参与编译，构建使用工作区 `build/one-kvm-source` 的独立快照，记录提交、来源、本地修改状态、每个源码文件的摘要和整体摘要。远端源码须已包含所需的 OpenWrt 支持及 `web/package-lock.json`。

也可单独准备和校验快照：

```sh
python3 package/one-kvm/prepare-source.py --output work/one-kvm-source
python3 package/one-kvm/prepare-source.py \
  --source-url https://github.com/mofeng-git/One-KVM.git --ref 'commit' \
  --output work/one-kvm-source-remote
python3 package/one-kvm/prepare-source.py --output work/one-kvm-source --verify
```

本地复制排除 Git 忽略文件与 `.git`。已有输出默认拒绝覆盖；`--refresh` 仅更新本工具创建的快照，网页输入未变时复用网页产物。直接调用 `build-openwrt.sh` 时第二个参数为本地源，远端输入使用 `ONE_KVM_SOURCE_URL` 和可选的 `ONE_KVM_SOURCE_REF`。

媒体依赖以 One-KVM 的 `build/cross/Dockerfile.arm64` 和 FFmpeg 补丁的文件摘要为依据，固定版本、参考应用提交和归档摘要见 [依赖锁](../../config/native-dependencies.lock.json)。应用提交可以独立变化，媒体输入变化时必须更新依赖锁。FFmpeg 使用 `nyanmisaka/ffmpeg-rockchip` 和上游 V4L2 缓冲补丁。

当前应用使用独立 Cargo 特性，构建器显式启用全部 11 项功能：`airferry,rustdesk,easytier,vnc,rtsp,redfish,mcp,terminal,gostc,easyfrp,frpc`，不选择 Rockchip 专用的 `rkmpp` 后端。旧源码仍兼容 `desktop/openwrt-system`；未知或缺失部分功能的特性表会终止构建，避免静默生成不含可选功能的程序。实际特性写入应用 manifest 的 `features` 和 `feature_profile`。

镜像组装安装锁定版本的 ARM/ARM64 静态远程客户端，包含 `gostc`、`easyfrpc`、`easytier-core`、`easytier-cli`、`frpc`，`ttyd` 由 OpenWrt 软件包提供。客户端版本、发布包摘要和实际 ELF 摘要写入镜像 manifest；验收在目标用户态执行版本查询。编译启用表示功能可用，需要服务地址、凭据或端口的功能由用户在应用中配置并启动。

ALSA、DRM、udev、OpenSSL、sodium 和 zlib 由锁定 OpenWrt 提供。应用与媒体库使用同一 musl sysroot 和共享库包。依赖指纹写入应用及镜像清单，输入变化时隔离旧缓存，组装拒绝不一致的应用。

OneCloud ARMv7 使用 musl 1.2 的 64 位时间 ABI，构建器为目标 Rust crate 启用 `--cfg=libc_unstable_musl_v1_2_3`，让 `libc` 的时间类型和符号重定向与 bindgen 使用的 C 头文件一致；需要支持该选项的 Rust `libc`（0.2.187 起，见 [上游变更](https://github.com/rust-lang/libc/blob/0.2.189/CHANGELOG.md#02187---2026-07-20)）。参数记录在应用清单的 `rust_flags` 中。

应用的 ALSA 依赖也须兼容 time64：`alsa 0.11.0` 的 `timespec { tv_sec: 0, tv_nsec: 0 }` 初始化缺少 ARM32 填充字段，需要在应用源码或其依赖中改为 `timespec::default()`。OS 构建器不修改应用依赖源码；应通过 `--application-source` 传入包含此修复的应用工作树。

## 配方与产物校验

OpenWrt 配方接收源码构建阶段生成的文件：

```text
CONFIG_ONE_KVM_PREBUILT_BINARY="/absolute/path/one-kvm"
CONFIG_ONE_KVM_PREBUILT_MANIFEST="/absolute/path/manifest.json"
CONFIG_ONE_KVM_VENTOY_RESOURCES="/absolute/path/One-KVM/libs/ventoy-img-rs/resources"
```

媒体运行库依赖由 `CONFIG_ONE_KVM_RUNTIME_DEPENDS` 指定；配方另声明网络控制所需的 `ip-full`、`uci`、`ubus` 和 `rpcd`。`validate-prebuilt.py` 通过目标 readelf 核对 ELF 摘要、架构、musl 解释器、DT_NEEDED 和运行库包声明；不执行传入的程序。

构建器不按应用源码中的文件名、类型名或字符串判断功能是否齐全；网页依赖和编译错误由 npm/Cargo 报告。ELF 校验统一在 OpenWrt 配方的 `Build/Prepare` 执行，构建结束不自动执行 QEMU/chroot 冒烟测试。`configure` 保留命令失败与明确错误检测，普通 defconfig 警告写入日志，不单独阻断构建。

manifest 记录应用版本、摘要、架构、libc、解释器、NEEDED、运行依赖、源码快照和 native 依赖。镜像组装校验安装的应用对应当前构建快照，OpenWrt 包安装及依赖检查仍由标准 package.mk 处理。

Ventoy 的 `boot.img`、`core.img` 和 `ventoy.disk.img` 从同一应用源码快照打包，构建时解压并检查大小，预置于 `/usr/share/one-kvm/ventoy`。SHARED 在首次启动时创建，服务确认持久分区挂载后，将这三个文件复制到 `/etc/config/one-kvm` 指定的 `data_dir/ventoy`，再以同一 `data_dir` 启动应用。应用只读取指定目录，不搜索其他路径。缺少资源或复制失败时，启动脚本记录具体路径并报错。

rootfs、内核、DTB、模块及引导资源同样由实际读取、解压、复制和 depmod 操作报告缺失错误，不额外扫描归档或核对镜像文件存在清单。架构、摘要、版本、引导驱动配置和引导空间布局检查仍保留。

## 服务与网页

配置文件为 `/etc/config/one-kvm`。独立安装软件包时服务默认禁用，需先配置可写持久挂载和数据目录；镜像在 SHARED 初始化后启用服务。默认数据目录为 `/mnt/shared/one-kvm`，挂载不可写时拒绝启动。

One-KVM 默认 8080/8443，LuCI 默认 8081/8444；各自管理登录、端口和证书。procd 不覆盖应用数据库里的网页设置。服务设置 `ONE_KVM_OPENWRT=1`，通过已认证的 `/api/info` 控制系统管理侧栏入口；未设置运行标记时隐藏入口，跳转 API 返回 404。

基础镜像不预装 Docker、Compose 和 Dockerman，但保留容器内核支持与 `/mnt/shared/docker` 配置。独立 APK 构建及按需安装见 [Docker 说明](../docker/README.md)。

构建日志位于工作区 `logs/`，状态在 `application-build.status`；可用 `ROOTFS_ONLY=1` 仅生成 rootfs。`output/one-kvm/` 保存 APK、ELF、libyuv、公钥和校验清单。

## License boundary

One-KVM 保持 **AGPL-3.0-only**，发布二进制时携带相应源码和许可。OS 配方与准备工具使用项目 GPL-2.0 许可，不重新授权应用或第三方组件。
