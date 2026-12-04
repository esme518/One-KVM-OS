# Linux 6.12 内核集成

本目录包含 Meson V4L2 M2M 编码驱动、内部资源接口、Meson8b DT 绑定及
完整的 [37 个补丁](patches/linux-6.12/README.md)。集成与部署步骤见
[USAGE](../docs/USAGE.md)，格式和控制项见 [状态说明](../docs/STATUS.md)。

GX 和 S805 玩客云的 meson-vdec 父设备负责管理共享的 DOS MMIO。
S805 玩客云上的 MJPEG 解码和 H.264 编码可同时运行。H.264 支持 NV12/YUYV、GOP、强制 IDR，GXM 另有 WAVE420L HEVC。
当前 H.264/HEVC 均采用会话内固定 QP，码率控制接口仅用于兼容。

应用补丁必须遵循文件名顺序；后续补丁修改早期行为，不能按某个历史报告中的
补丁数量截断。源码镜像由构建脚本与最终集成结果比对，勿分别改动两套实现。
