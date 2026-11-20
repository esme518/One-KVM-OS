# Meson Codec

适用于 Linux 6.12 的 Amlogic Meson V4L2 M2M 编码驱动，包含
Meson8b/S805、GXL/S905D/S905X 和 GXM/S912 后端。H.264 接受 NV12/YUYV，
GXM 的 WAVE420L 后端另支持 NV12 → HEVC Main。

当前 H.264/HEVC 均在 STREAMON 时锁定 I-frame QP，整个会话使用同一 QP。
GOP 和强制关键帧有效；码率、CBR/VBR 和 P-frame QP 请求只保留兼容接口。
当前功能和控制行为见 [状态说明](docs/STATUS.md)。

S805、S912 和 S905X/P212 已有历史实机记录；N1/S905D 的完整实测记录仍待补齐。
各记录的日期、板型和版本见 [测试报告](docs/TEST_REPORT.md)，当前实现及覆盖范围见
[状态说明](docs/STATUS.md)。这些记录不代表当前 One-KVM-OS 镜像已完成实机验收。

## 文档

| 文件 | 内容 |
| --- | --- |
| [STATUS.md](docs/STATUS.md) | 当前功能、平台覆盖和已知限制 |
| [TEST_REPORT.md](docs/TEST_REPORT.md) | 按平台整理的构建及实机证据 |
| [USAGE.md](docs/USAGE.md) | 内核集成、部署、设备检查与应用接入 |

## 目录

```text
docs/       文档和合并后的测试记录
kernel/     驱动、设备树绑定和 Linux 6.12 补丁
rootfs/     构建时安装的编码固件
```

集成时按顺序应用完整补丁系列，具体步骤见 [使用说明](docs/USAGE.md)。
本副本的部署步骤使用系统 V4L2/FFmpeg 工具。
