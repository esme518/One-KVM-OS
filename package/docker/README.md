# 可选 Docker APK

基础镜像不安装 Docker、containerd、runc、Compose 或 Dockerman。N1 的内核配置仍保留 cgroups、namespaces、seccomp、bridge、veth、netfilter 和 overlayfs；OpenWrt 配置显式保留相应 kmod 包的依赖记录。共享数据位置和 Docker 配置继续保留，容器数据使用 `/mnt/shared/docker`。

在完成 `./remake prepare`、`./remake configure` 的锁定工作区运行：

```sh
python3 make-openwrt/scripts/build-docker-apks.py \
  --workspace "$PWD/work/n1-release" \
  --output "$PWD/output/docker-apks" --jobs 6
```

可选参数：

- `--with-compose`：加入 Compose。
- `--with-dockerman`：加入 Dockerman、中文翻译及其依赖的 Compose。

脚本只构建 APK，不生成固件。它与应用构建共用工作区锁，暂时把选中的 Docker 包设为 `m`，退出时恢复 `.config`、`.config.old` 和修改过的 feed 文件。失败也会恢复。输出目录必须不存在，完整构建后才发布输出。

containerd 的打包规则删除 `ctr`、`containerd-stress`，保留 runtime 和 shim；dockerd 的启动脚本增加共享分区就绪检查。这两个定制包的 release 为 r2，修改只在独立打包期间应用，不修改 `../One-KVM` 或上游源提交。

输出包含所选 APK、完整用户态依赖、签名的 `packages.adb`、公开构建密钥、`manifest.json`、`sha256sums` 和 `install.py`。私钥不会导出。依赖使用 APK solver 从同一工作区解析，不手工忽略依赖。

## 安装

基础固件与 APK 必须来自同一工作区、同一配置系列；基础固件已经信任该工作区的 APK 公钥。将整个输出目录复制到 N1，例如 `/mnt/shared/docker-apks`：

```sh
cd /mnt/shared/docker-apks
sha256sum -c sha256sums
python3 install.py
```

安装器核对实际 N1 内核版本、APK 数据库内的 kernel/kmod 依赖版本和 APK/仓库摘要，然后执行离线 APK 安装并启用、启动 Docker。它只使用固件已有的信任密钥，不使用 `--allow-untrusted`、强制覆盖或滚动软件源。

N1 启动的是定制 6.12 内核，OpenWrt 构建工具链的通用内核元数据属于另一套版本；导出的仓库不包含通用内核或 kmod APK，避免覆盖 N1 模块。缺少匹配的基础固件依赖记录时，安装器会拒绝安装，应重新构建配套基础固件和 APK。

系统升级不自动保留后装 APK 的执行文件，升级到基础镜像后需安装配套 Docker APK；容器数据仍保存在 SHARED 分区。Docker 未安装时，镜像组装与固件升级均可正常完成。
