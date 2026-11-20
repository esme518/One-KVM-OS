# 构建与实机测试记录

本文件合并原综合报告及分平台报告，保留测试环境、有效结果和修复依据。
记录覆盖 2026-08-23 至 2026-09-27，来自早期 Meson Codec / One-KVM 集成项目；
原始日志、码流和镜像未随本 vendor 副本交付。本次整理未运行或复测这些场景。

当前驱动已改为会话内固定 QP。已撤销的 CBR/VBR 反馈算法、动态码率和 filler
测试表已移除。下列其他历史测试也各自对应当时的内核、模块和时钟，
不作为当前完整补丁系列或 One-KVM-OS 镜像的整体验证结论。

## 1. 构建记录（2026-08-23～24）

| 构建对象 | 记录结果 |
| --- | --- |
| Linux 6.12.98 ARM64 encoder/decoder 模块、`W=1` | 编译及 MODPOST 通过，vermagic 为 `6.12.98-ipkvm-release` |
| N1/GXL、VIM2/GXM DTB | 构建通过，原有 pinctrl unit-address 警告仍存在 |
| `VIDEO_MESON_VDEC=y`、`VIDEO_MESON_VENC=m` | 父设备内建、编码器模块的组合构建通过 |
| OneCloud ARMv7 完整首次测试内核 | `6.12.98-meson-codec-onecloud` 的 zImage/uImage、DTB 和六个 encoder/vb2 相关模块完成构建 |
| 三后端合并后的 S912 回归 | 640×480 motion，60 帧，3 IDR + 57 P，完整软件解码 |

这些记录对应早期 16～18 个补丁的集成阶段，不能扩展为当前完整系列的构建结果。
最终 ARMv7 首测构建具有匹配的内核和 Module.symvers；更早的局部临时模块部署说明已移除。

## 2. S805 / Meson8b 玩客云

### 环境与功能（2026-08-24）

| 项目 | 记录值 |
| --- | --- |
| 设备 | 两块 Xunlei OneCloud，S805/Meson8b，ARMv7 |
| 内核 | `6.12.98-ipkvm-release #4`；DMA heap 测试使用 `#5`、GCC 8.3 |
| 编码设备 | `d0050000.video-codec`，V4L2 M2M H.264 |
| 固件 | `meson8b_h264.bin`，9,600 字节 |
| 测试模块 SHA256 | `716b9cb3a226111deff3e43637c56413c246bc04f5816b72cbcb2efd41f87303` |
| USB 输入 | MacroSilicon `534d:2109`，USB 2.0，1080p30 MJPEG |

- 640×480 单 IDR、1280×720 和 1920×1080 编码及软件解码通过。
- GOP 30 的 120 帧输出为 4 IDR + 116 P；帧 37 强制关键帧的 60 帧输出为
  3 IDR + 57 P。
- CMA `reserved` heap DMA-BUF import 通过；MMAP/DMA-BUF 各 50 次开关流，
  合计 100 次，无 timeout、Oops 或 DMA-API 错误。
- DMA heap 测试内核只增加 SYSTEM/CMA heap 配置，保留原 64 MiB CMA 和板端 DTB。
  uImage SHA256：`b2595463e183a8e649585ff9cf51dc418589a01973e041671514f30fe617378e`。

实机修复依据：HCODEC DT 节点必须位于 `d0000000` APB 总线，地址为
`0xd0050000..0xd005ffff`；错误 CBUS 地址会导致挂起。HCODEC 调频不能向共享
FCLK/PLL 传播，后端通过 HHI syscon 选择 318.75 MHz，并保留公共时钟 gate 记账。

### 性能与 One-KVM 链路（2026-08-24～31）

| 场景 | 帧数 | 实测 fps |
| --- | ---: | ---: |
| 640×480 flat | 300 | 184.63 |
| 1280×720 flat | 120 | 64.41 |
| 1920×1080 flat | 60 | 28.40 |
| 1920×1080 NV12，静态 DMA-BUF 重用 | 120 | 30.40 |
| 1920×1080 YUYV，静态 DMA-BUF 重用 | 120 | 30.97 |
| One-KVM，1.536 GHz，单个 CPU MJPEG decoder | 762 / 30 秒 | 25.4 |
| One-KVM，1.536 GHz，三个 CPU MJPEG decoder | 902 / 30 秒 | 30.1 |

flat 和 DMA-BUF 重用结果测量低复杂度编码；CPU 逐像素生成 motion 帧的旧结果
混入了较大生成开销。采集卡 1080p YUYV 只枚举 5 fps，1080p30 链路使用 MJPEG。

2026-08-31 的 One-KVM 链路使用 libyuv/libjpeg CPU 解码和 `h264_v4l2m2m`
硬编，10,000 帧 RTSP 解码耗时 333.31 秒，平均 30.0 fps，最高温度约 72.2°C。
另完成 10 次 RTSP 建链/取帧/断链，600/600 帧通过。应用二进制 SHA256 为
`58c035f15601dc91214d3ce5c4a28f5a5d1befa229c64d2b0a7b278ebbe887df`。
该性能对应特定 CPU 频率、应用二进制及场景，不代表任意 S805 镜像的默认表现。

### 独立 MJPEG 硬解原型（2026-08-24）

独立 VDEC1 原型接受 MJPEG，输出 NV12M/YUV420M。在 182 MHz 下输入 30 个
原生 1080p JPEG，返回 15 帧，活跃输出约 13 fps；输入突发时固件跳过部分图像，
尚无按输入节奏测得的无丢帧吞吐。255 MHz 实验导致板端无响应。

该原型未接入上述 One-KVM 链路，也未包含在本副本的补丁系列中。其微码为
4,096 个小端 32 位字：1,096 个初始化字后补零，避免原 vendor loader 越界读取。
实验模块 SHA256 为
`de2b58ef14e0fc86d5352e11aacf953b9edf375c2f5dce760e3d9ba49ef9aa4d`；
微码 SHA256 为 `fa99f5a7b12f95577c2ba9ff1697d8aa50524ec682df418f80de9f813dd87d34`。

## 3. S912 / GXM OneCloud-Pro

### H.264、DMA-BUF 与恢复（2026-08-23～24）

环境为 Linux `6.12.98-ipkvm-release`、ARM64、
`meson-gxm-octopus-planet.dtb`。当时 HCODEC 为 500 MHz，固件为
`gxl_h264.bin`，NV12/YUYV 输入、H.264 Baseline 输出。

- VGA、720p、1080p、IDR/P、GOP、强制关键帧和确定性复杂画面通过。
- CMA DMA-BUF、SIGKILL 后恢复、100 次开关流，以及 encoder/decoder
  双向资源互斥和释放后恢复通过。
- 20 帧 VGA 硬解回灌结果在去除 padded rows 后与 FFmpeg 软件解码逐字节一致。
- GOP 300 的 1,004 帧输出为 4 IDR + 1,000 P，完整软件解码。

| 低复杂度 flat、CQP 26 场景 | VGA fps | 720p fps | 1080p fps |
| --- | ---: | ---: | ---: |
| 全 IDR | 439.56 | 177.14 | 85.10 |
| IDR/P | 354.38 | 142.40 | 66.39 |

这些数字是低复杂度稳态结果；复杂内容、CPU 生成和 DMA 同步会降低端到端吞吐。
早期 DMA-BUF/recovery 阶段安装模块 SHA256 为
`22427e26176e2b97187fc9bbc37c36d5f0d9f0ecd7c50431e41badc436575a43`。

实机问题及修复：整个 HCODEC powered interval 必须保持 DOS 总线和内部 gates；
IDR 续写需八字节对齐并清零 padding，避免覆盖 PPS；CAPTURE 容量需覆盖高熵输入，
失败后完整 power-cycle 恢复能避免连续超时。

### USB HDMI 采集（2026-08-23）

MacroSilicon `534d:2109` 的 YUYV 输入使用两个 CMA DMA-BUF 池及一次同步 CPU copy。

| 场景 | 输出帧数 | 实际输入 fps | USB gaps / 编码丢帧 |
| --- | ---: | ---: | --- |
| 720×480 YUYV 30 fps | 1,000 | 29.91 | 0 / 0 |
| 1280×720 YUYV 10 fps | 100 | 9.77 | 0 / 0 |

码流完整软件解码。首帧色条转为 4:2:0 后与独立 YUYV 参考逐字节一致，
验证 packed byte order 和硬件色度下采样。直接单池零拷贝未获得稳定结论。

### 后续 WAVE420L 与实际桌面修复（2026-09-27）

该阶段历史记录包含以下专项证据：

- GXM HCODEC、WAVE BCLK/CCLK 的固定 PLL / 3 配置在板端报告
  666,666,666 Hz；当前驱动请求 nominal 667 MHz。
- HEVC 请求 QP 10/40 时的 slice QP delta、宽度对齐 8、最小 256×128 和
  偶数高度裁剪获得实际命令验证。
- 补丁 0035 修正 GXM IDR/P 的 IE/quant 调度，0036 处理真实桌面 P-picture
  stall：20 帧 A/B 重放为“仅 0035 第 6 帧失败 → 组合补丁 20 帧通过 →
  仅 0035 第 6 帧失败 → 组合补丁 20 帧通过”；组合补丁的 725 帧记录完整解码。

上述专项结果不能替代全功能统一回归；早期 500 MHz 性能表也未在 667 MHz 下重新测量。
这次后续修复记录没有声明 GXL 实机复测结果。

## 4. S905X / GXL P212（2026-09-06）

环境为 `unifreq/linux-6.12.y` 提交 `272625c02`、Linux
`6.12.107-ipkvm-release`、GCC 14.2，使用当时 23 个 Meson 补丁，
另集成 PiKVM HID、DVD/存储和 UAC 修复。Image、DTB 和 2,897 个模块构建通过。

- 100 次 decoder STREAMOFF → DMA-BUF encoder 切换在 22 秒内完成，
  IRQ 生命周期修复后无失败或 panic。
- 20 次 MMAP/DMA 会话累计编码 3,600 帧，无 HCODEC timeout；
  当时使用的自适应码控策略已经撤销。
- 900 帧硬解回灌测得 480p/720p/1080p 约 295/290/151 fps。
- 640×480 硬解输出去除 padding 后与 FFmpeg 软件结果逐字节一致。
- 1080p motion 整体约 19 fps；扣除 CPU 生成成本估算 HCODEC 部分约 60.8 fps。
  该估算不是完整采集链路达到 1080p60 的证明。
- P212 USB glue 和 DWC2 均设为 peripheral。HID 在物理主机上以 high speed
  枚举并接受 8 字节报告；HID、DVD、UAC2 可组合绑定。无 host VBUS 时保持
  `not attached`，不能据此认定完整复合设备已在主机侧工作。

对应旧 CumeBox2 镜像 SHA256：
`751c38995e52896f709d4769bd095dacadcf875ce2098a7cecd8bf335361632b`。
它属于当时的 Armbian 集成结果，不是本项目当前 OpenWrt 镜像。

## 5. N1 / S905D GXL

2026-08-24 记录确认独立 GXL variant、ARM64 模块 `W=1` 及 N1 DTB 构建通过。
当时没有 N1 实机编码结果。

当前补丁 0027 的说明记载 N1 复杂画面 reproducer 的 reference-busy 和
QDCT_ADV_CONFIG 修正。该专项说明没有配套的完整板端报告，因此本文件
不据此标记 N1 的 GOP、DMA-BUF、USB、性能或稳定性为通过。
后续结果应记录实际内核、模块摘要、输入场景和输出帧数。
