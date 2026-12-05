# Linux 6.12 补丁系列

本目录包含 0001～0039。目标 Linux 6.12 源码树中按文件名顺序应用完整系列：

```sh
git am /path/to/meson-codec/kernel/patches/linux-6.12/*.patch
```

| 范围 | 集成内容 |
| --- | --- |
| 0001～0006 | HCODEC 时钟、DT 资源、VDEC 父子设备、共享锁与 V4L2 M2M 框架 |
| 0007～0015 | 电源/固件/IRQ、DMA 工作区、Canvas、H.264 IDR/P/GOP、缓冲区和 YUYV |
| 0016～0020 | 标准控制、三后端及 Meson8b DT、H.264 profile；早期码控后来被 0034 替换 |
| 0021～0026 | P212 USB device 模式、decoder IRQ 生命周期、格式回退及 Meson8b 修复 |
| 0027～0029 | GX reference 等待、固件表顺序和调度修正 |
| 0030～0033 | GXM WAVE420L 资源及 HEVC、QP anchor、667 MHz 时钟 |
| 0034～0036 | 全会话固定 QP、GXM IDR/P 分开调度及实际桌面 P-picture stall 修复 |
| 0037 | Meson8b VDEC1 MJPEG 与 HCODEC H.264 并发 |
| 0038 | Meson8b MJPEG 三平面输出与输入采样校验 |
| 0039 | Meson8b HCODEC 接收三平面 DMA-BUF |

当前控制行为见 [状态说明](../../../docs/STATUS.md)。历史补丁的标题保留其当时的变更含义，
不能当作最终功能说明。

GX 的 VDEC 父设备管理 DOS，编码子设备借用 MMIO、AO、Canvas、clocks、IRQ 和锁。
旧 DTB 缺少可选编码资源时保持 decoder-only 行为。S805 玩客云的板级补丁
使用单个 DOS 节点为 VDEC1 和 HCODEC 提供独立的时钟和中断。完整步骤见 [USAGE](../../../docs/USAGE.md)。
