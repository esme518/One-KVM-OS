# 实现状态与平台覆盖

本文件描述仓库当前驱动；实测数据按其原始日期和版本保存在
[测试报告](TEST_REPORT.md)。报告来源覆盖 2026-08-23 至 2026-09-27，
本次文档整理没有新增实机测试。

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
- GX 解码/编码共享 DOS 资源及硬件互斥锁；Meson8b 使用独立 HCODEC DT 节点。
- 完整集成系列包含 36 个补丁；后面的补丁修正早期行为，部署需应用整个系列。

## 平台覆盖

| 平台 | 当前后端 | 保留的证据 | 覆盖边界 |
| --- | --- | --- | --- |
| 玩客云 S805 | Meson8b HCODEC | ARMv7 构建；MMAP、DMA-BUF、GOP、1080p 和开关流实测；特定应用版本达到 1080p30 | 早期驱动及应用版本的记录，当前源码仍需按同一场景复测 |
| OneCloud-Pro / VIM2 类 S912 | GXM HCODEC + WAVE420L | H.264、DMA-BUF、USB HDMI、恢复及硬解回灌；后续 HEVC 参数和实际桌面回归记录 | 后续修复与早期性能表分开记录；缺少全部功能的同版本长时测试 |
| S905X/P212 | GXL HCODEC | Linux 6.12.107 下编码、硬解回灌、资源切换和 USB gadget 实测 | P212 结果不能直接归为 N1 结果 |
| 斐讯 N1/S905D | GXL HCODEC | ARM64 模块及 N1 DTB 构建；补丁 0027 描述 N1 复杂画面专项修复 | 尚缺完整板端测试环境、结果和长时记录 |

## 已知限制

- S805 MJPEG VDEC1 原型仅有独立解码证据，未包含在本副本的驱动系列中，
  也未接入所记录的 One-KVM 链路；该链路仍使用 libyuv/libjpeg CPU 解码。
- 历史 USB 采集链路采用两个 CMA DMA-BUF 池和一次同步 CPU copy；
  直接 UVC → 编码器零拷贝未获得稳定性结论。
- 不支持 B 帧、交错输入、RGB 编码输入或 GE2D 缩放；HEVC 仅适用于具有
  WAVE420L 资源的 GXM。
- 尚缺当前完整系列在各板型上的统一回归，以及 24/72 小时稳定性、
  suspend/resume 和多次断电重启等记录。
- 历史性能受内容复杂度、CPU 生成画面的成本和时钟影响；纯编码吞吐与
  USB → 解码 → 编码端到端吞吐分别记录。
