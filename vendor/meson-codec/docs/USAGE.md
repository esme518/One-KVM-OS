# 集成与使用

## 1. 内核集成

从目标 Linux 6.12 源码树按文件名顺序应用完整系列：

```sh
git am /path/to/meson-codec/kernel/patches/linux-6.12/*.patch
```

系列后面的补丁调整早期实现，需全部应用。目标内核的已有补丁可能影响上下文，
构建应使用本项目选定的 source/config/toolchain。相关配置包括：

```text
CONFIG_VIDEO_MESON_VENC=m
CONFIG_DMA_SHARED_BUFFER=y
CONFIG_CMA=y
CONFIG_DMA_CMA=y
```

GX 和支持 MJPEG 硬解的 S805 玩客云还需要启用 `VIDEO_MESON_VDEC`。使用 CMA DMA heap 的应用需要
`CONFIG_DMABUF_HEAPS=y` 和 `CONFIG_DMABUF_HEAPS_CMA=y`；具体依赖由 Kconfig 选择。
HEVC 需要 GXM DTB 中的 WAVE420L 资源及相应固件。

S805 玩客云使用一个 VDEC 父设备映射 `0xd0050000..0xd005ffff`，并提供 HHI
syscon 及 VDEC1、HCODEC 所需的时钟和中断。GX 编码器也通过 VDEC 父设备
获取共享 DOS 资源。设备树细节见板级和内核补丁。

从 One-KVM-OS 构建玩客云镜像时，`./remake build --board onecloud` 会使用
独立的 VDEC 内核导出目录。组装时会检查 `meson-vdec`、`meson-venc`、`v4l2-jpeg`、
共享 DOS 设备树节点和 MJPEG 固件。
用相邻 One-KVM 仓库中已提交的应用代码构建，可指定该仓库的 Git 提交：

```sh
./remake build --board onecloud \
  --application-url "file://$(realpath ../One-KVM)" \
  --application-ref "$(git -C ../One-KVM rev-parse HEAD)"
```

## 2. 安装与启动

内核镜像、DTB 和模块必须来自同一构建，模块安装到
`/lib/modules/<kernel-release>/`。更换启动文件前，从实际 bootloader 配置确认
Image/uImage、DTB 和 initramfs 路径，并保存对应备份。

按照 [固件说明](FIRMWARE.md) 安装根文件系统中的编解码固件，
重新生成模块依赖后重启匹配的内核：

```sh
depmod -a
```

启动后检查实际版本、模块和设备：

```sh
uname -r
modinfo meson-venc
modprobe meson_venc
dmesg | grep -Ei 'meson-vdec|meson-venc|hcodec|wave|firmware'
v4l2-ctl --list-devices
```

视频编号会随采集卡和模块加载顺序变化，应从 `v4l2-ctl --list-devices`
选择编码器，随后用实际节点替换命令中的 `/dev/videoX`：

```sh
v4l2-ctl -d /dev/videoX --all
v4l2-ctl -d /dev/videoX --list-formats-out
v4l2-ctl -d /dev/videoX --list-formats
v4l2-ctl -d /dev/videoX --list-ctrls-menus
```

Meson8b 的 platform 地址应为 `d0050000.video-codec`。没有 CMA heap 时 MMAP
仍可使用；DMA-BUF import 应由使用该队列模式的应用检查。

## 3. 编码与应用接入

本项目的 FFmpeg 库提供 `h264_v4l2m2m`、`hevc_v4l2m2m` 编码功能，
One-KVM 通过 V4L2 M2M 调用驱动。查找编码节点后，停止占用视频设备的旧会话，
再启动 One-KVM；设备服务和数据目录按 OS 的配置管理。

S805 玩客云的 One-KVM 服务启用 V4L2 M2M 编码。使用 MJPEG 采集和 WebRTC
输出时，可在视频设置中选择 V4L2 M2M 编码和硬件解码，同时使用 VDEC1 和
HCODEC。显式选择硬件解码后，设备或固件错误会通过应用报告。

驱动在 STREAMON 前读取初始 I-QP，默认 26。更换质量设置需停止两条队列、
设置对应 codec 的 I-QP，再开始新会话；流中设置码率或 P-QP 不会改变实际编码。
控制项及支持范围见 [状态说明](STATUS.md)。

本项目的最小 FFmpeg 包只安装 avcodec/avutil 库。需要命令行检查时，使用另行安装的、
带相应 V4L2 M2M 编码器的完整 FFmpeg；先查询能力：

```sh
ffmpeg -hide_banner -encoders
```

以下命令使用 NV12 640×480、30 fps 原始文件生成 H.264。FFmpeg 会自动选择
兼容的 V4L2 M2M 节点；多编码器设备应检查日志确认选中的驱动。

```sh
ffmpeg -hide_banner -f rawvideo -pixel_format nv12 -video_size 640x480 \
  -framerate 30 -i /path/to/input.nv12 -frames:v 60 \
  -c:v h264_v4l2m2m -g 30 -f h264 /tmp/output.h264
```

同一完整 FFmpeg 可用 `hevc_v4l2m2m` 和 `-f hevc` 编码 GXM HEVC。
输入尺寸必须满足相应 codec 的范围，输出文件用明确的新路径保存。

## 4. 结果检查与问题定位

独立完整 FFmpeg/FFprobe 可在设备或工作机检查码流：

```sh
ffprobe -v error -count_frames \
  -show_entries stream=codec_name,width,height,nb_read_frames \
  -of default=noprint_wrappers=1 /tmp/output.h264
ffmpeg -v error -i /tmp/output.h264 -f null -
```

比较提交和解码帧数，并保存内核、模块摘要、格式、QP、GOP、时钟、内容类型和
应用版本。记录同时区分纯编码时间与完整采集链路时间。

失败时收集 `dmesg`、`/proc/interrupts`、视频节点的 V4L2 信息，以及存在时的
`/sys/kernel/debug/clk/clk_summary`。固件缺失、CMA 不足、设备树资源不匹配
和其他会话占用硬件应分别排查；`EBUSY` 可能是共享硬件锁仍由解码器持有。

恢复模块或 DTB 前先停止使用视频设备的应用，再恢复准确的备份文件和匹配的
模块集合。不要以通配符覆盖活动 DTB。
