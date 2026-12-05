# 实现状态与平台覆盖

## 当前实现

- Linux 6.12 V4L2 M2M multi-planar、vb2 MMAP/DMA-BUF 队列及标准编码控制。
- H.264：NV12/YUYV 输入、Constrained Baseline、SPS/PPS/IDR 和 P 帧，
  GOP、强制关键帧及时间戳传递。
- GXM HEVC：WAVE420L 独立引擎，NV12 输入、HEVC Main、VPS/SPS/PPS/IDR。
- H.264/HEVC 在 STREAMON 时锁定初始 I-frame QP，默认 26、范围 0–51；
  所有 I/P 帧保持该值。流中写入 I-QP 对下一会话生效，P-QP 写入不生效。
- 码率、峰值码率、码率模式和 frame-RC-enable 控制保留兼容读写；
  当前无自适应 QP、CBR filler 或 HEVC 固件码控。详见 [驱动源码](../kernel/drivers/media/platform/amlogic/meson-venc/meson-venc.c)。
- 固件 DMA、分辨率相关工作区、动态 Canvas、每作业 DMA 范围检查、
  有界命令等待，以及失败后的 HCODEC 断电重启、固件重载和参考状态恢复。
- GX 解码和编码共享 DOS 资源及硬件互斥锁。S805 玩客云的 VDEC1 和 HCODEC
  共用 DOS 映射，分别锁定各自的流，可并行解码 MJPEG 和编码 H.264。
- 完整集成系列包含 39 个补丁；后面的补丁修正早期行为，部署需应用整个系列。

## 平台覆盖

| 平台 | 当前后端 | 编码格式 |
| --- | --- | --- |
| 玩客云 S805 | Meson8b HCODEC | H.264 |
| OneCloud Pro / VIM2 类 S912 | GXM HCODEC + WAVE420L | H.264、HEVC |
| S905X/P212、斐讯 N1/S905D | GXL HCODEC | H.264 |

## 已知限制

- S805 的 MJPEG 硬解接收 8 位 4:2:0 或 4:2:2 JPEG，Cb、Cr 的采样因子均须为 1×1。
  输出为 YUV420M（三个独立平面）。S805 HCODEC 支持以 DMA-BUF 导入这三个平面。
  One-KVM 默认使用软件解码，可在视频设置中显式启用
  硬件解码。硬解遇到不支持的输入会返回错误。
- 不支持 B 帧、交错输入、RGB 编码输入或 GE2D 缩放；HEVC 仅适用于具有
  WAVE420L 资源的 GXM。
