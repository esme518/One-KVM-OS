// SPDX-License-Identifier: GPL-2.0-only
/*
 * Amlogic Meson V4L2 memory-to-memory H.264 encoder
 *
 * Copyright (C) 2026 Meson Codec contributors
 *
 * The SoC backends are derived from the register protocols used by
 * Amlogic's GPL-2.0 Linux 4.9 encoder driver.  The userspace ABI is V4L2 M2M;
 * no vendor character-device ABI is retained.
 */

#include <linux/align.h>
#include <linux/clk.h>
#include <linux/completion.h>
#include <linux/delay.h>
#include <linux/dma-buf.h>
#include <linux/dma-mapping.h>
#include <linux/errno.h>
#include <linux/firmware.h>
#include <linux/iopoll.h>
#include <linux/interrupt.h>
#include <linux/kernel.h>
#include <linux/mfd/syscon.h>
#include <linux/module.h>
#include <linux/mutex.h>
#include <linux/of.h>
#include <linux/platform_device.h>
#include <linux/platform_data/media/meson-codec.h>
#include <linux/sizes.h>
#include <linux/slab.h>
#include <linux/regmap.h>
#include <linux/soc/amlogic/meson-canvas.h>

#include <media/v4l2-ctrls.h>
#include <media/v4l2-device.h>
#include <media/v4l2-event.h>
#include <media/v4l2-fh.h>
#include <media/v4l2-ioctl.h>
#include <media/v4l2-mem2mem.h>
#include <media/media-device.h>
#include <media/videobuf2-dma-contig.h>
#include <media/videobuf2-v4l2.h>

#define MESON_VENC_NAME		"meson-venc"
#define MESON_VENC_MIN_WIDTH	64U
#define MESON_VENC_MIN_HEIGHT	64U
#define MESON_VENC_MAX_WIDTH	1920U
#define MESON_VENC_MAX_HEIGHT	1088U
#define MESON_VENC_DEF_WIDTH	640U
#define MESON_VENC_DEF_HEIGHT	480U
#define MESON_VENC_STRIDE_ALIGN	32U
#define MESON_VENC_MIN_CODED_SIZE SZ_1M
#define MESON_VENC_MC_SIZE	SZ_32K
#define MESON_VENC_MC_DMA_COUNT	0x1000
#define MESON_VENC_DMA_TIMEOUT_US 1000000
#define MESON_VENC_ASSIST_SIZE	(768 * SZ_1K)
#define MESON_VENC_DUMP_BYTES_PER_MB 80U
#define MESON_VENC_CBR_SIZE	SZ_8K
#define MESON_VENC_CBR_TABLE_SIZE	SZ_2K
#define MESON_VENC_CBR_TABLE_COUNT	16U
#define MESON_VENC_CBR_TABLE_STRIDE	128U
#define MESON_VENC_WORK_ALIGN	SZ_64K
#define MESON_VENC_CANVAS_COUNT	9
#define MESON_VENC_INPUT_CANVAS_Y 6
#define MESON_VENC_INPUT_CANVAS_UV 7
#define MESON_VENC_CQP		26U
#define MESON_VENC_DEFAULT_GOP	30U
#define MESON_VENC_MAX_GOP	300U
#define MESON_VENC_DEFAULT_FPS	30U
#define MESON_VENC_MAX_FPS	120U
#define MESON_VENC_DEFAULT_BITRATE	4000000U
#define MESON_VENC_DEFAULT_PEAK_BITRATE	8000000U
#define MESON_VENC_MIN_BITRATE	64000U
#define MESON_VENC_MAX_BITRATE	50000000U
#define MESON_VENC_CMD_TIMEOUT_MS	2000U
#define MESON8B_HCODEC_BASE		0xd0050000ULL
#define MESON8B_HCODEC_SIZE		SZ_64K

#define HCODEC_PWR_SLEEP_MASK	GENMASK(1, 0)
#define HCODEC_PWR_ISO_MASK	GENMASK(5, 4)
#define HHI_VDEC_CLK_CNTL	0x1e0
#define HHI_VDEC_HCODEC_MASK	(GENMASK(26, 24) | GENMASK(22, 16))
#define HHI_VDEC_HCODEC_319M	(BIT(24) | BIT(16))

#define HCODEC_CORE_RESET_MASK	(BIT(2) | BIT(6) | BIT(7) | BIT(8) | \
				 BIT(14) | BIT(16) | BIT(17))
#define HCODEC_CPU_RESET_MASK	(BIT(11) | BIT(12))
#define HCODEC_STOP_RESET_MASK	(HCODEC_CORE_RESET_MASK | \
				 HCODEC_CPU_RESET_MASK)
#define DOS_GCLK_EN0_HCODEC	GENMASK(26, 12)

/* HCODEC register window inside the parent-owned DOS mapping. */
#define HCODEC_ASSIST_MMC_CTRL1		0x4008
#define HCODEC_ASSIST_MBOX2_CLR_REG	0x41e4
#define HCODEC_ASSIST_MBOX2_MASK		0x41e8
#define HCODEC_MPSR			0x4c04
#define HCODEC_CPSR			0x4c84
#define HCODEC_IMEM_DMA_CTRL		0x4d00
#define HCODEC_IMEM_DMA_ADR		0x4d04
#define HCODEC_IMEM_DMA_COUNT		0x4d08
#define HCODEC_HENC_SCRATCH_0		0x6b00
#define HCODEC_HENC_SCRATCH_1		0x6b04
#define HCODEC_HENC_SCRATCH_3		0x6b0c
#define HCODEC_HENC_SCRATCH_4		0x6b10
#define HCODEC_HENC_SCRATCH_5		0x6b14
#define HCODEC_HENC_SCRATCH_6		0x6b18
#define HCODEC_HENC_SCRATCH_7		0x6b1c
#define HCODEC_HENC_SCRATCH_8		0x6b20
#define HCODEC_HENC_SCRATCH_9		0x6b24
#define HCODEC_HENC_SCRATCH_A		0x6b28
#define HCODEC_HENC_SCRATCH_B		0x6b2c
#define HCODEC_HENC_SCRATCH_D		0x6b34
#define HCODEC_HENC_SCRATCH_E		0x6b38
#define HCODEC_HENC_SCRATCH_F		0x6b3c
#define HCODEC_HENC_SCRATCH_G		0x6b40
#define HCODEC_HENC_SCRATCH_I		0x6b48
#define HCODEC_HENC_SCRATCH_J		0x6b4c
#define HCODEC_HENC_SCRATCH_K		0x6b50
#define HCODEC_HENC_SCRATCH_L		0x6b54
#define HCODEC_HENC_SCRATCH_M		0x6b58
#define HCODEC_HENC_SCRATCH_N		0x6b5c
#define HCODEC_IE_DATA_FEED_BUFF_INFO	0x6b60
#define HCODEC_HDEC_MC_OMEM_AUTO	0x64c0
#define HCODEC_CURR_CANVAS_CTRL		0x66cc
#define HCODEC_ANC0_CANVAS_ADDR		0x6640
#define HCODEC_DBKR_CANVAS_ADDR		0x66c0
#define HCODEC_DBKW_CANVAS_ADDR		0x66c4
#define HCODEC_REC_CANVAS_ADDR		0x66c8
#define HCODEC_VLC_HCMD_CONFIG		0x7550
#define HCODEC_VLC_CONFIG		0x7404
#define HCODEC_VLC_TOTAL_BYTES		0x7468
#define HCODEC_VLC_ADV_CONFIG		0x7494
#define HCODEC_VLC_INT_CONTROL		0x74c0
#define HCODEC_VLC_PIC_SIZE		0x74c4
#define HCODEC_VLC_PIC_POSITION		0x74cc
#define HCODEC_VLC_VB_START_PTR		0x7440
#define HCODEC_VLC_VB_END_PTR		0x7444
#define HCODEC_VLC_VB_WR_PTR		0x7448
#define HCODEC_VLC_VB_SW_RD_PTR		0x7450
#define HCODEC_VLC_VB_CONTROL		0x7458
#define HCODEC_VLC_VB_MEM_CTL		0x745c
#define HCODEC_QDCT_MB_START_PTR	0x7c40
#define HCODEC_QDCT_MB_END_PTR		0x7c44
#define HCODEC_QDCT_MB_WR_PTR		0x7c48
#define HCODEC_QDCT_MB_RD_PTR		0x7c4c
#define HCODEC_QDCT_MB_BUFF		0x7c5c
#define HCODEC_IGNORE_CONFIG		0x7c08
#define HCODEC_IGNORE_CONFIG_2		0x7c0c
#define HCODEC_QDCT_MB_CONTROL		0x7c54
#define HCODEC_QDCT_Q_QUANT_I		0x7c70
#define HCODEC_QDCT_Q_QUANT_P		0x7c74
#define HCODEC_QDCT_ADV_CONFIG		0x7cd0
#define HCODEC_IE_WEIGHT		0x7cd4
#define HCODEC_Q_QUANT_CONTROL		0x7cd8
#define HCODEC_QUANT_TABLE_DATA		0x7ce4
#define HCODEC_SAD_CONTROL_0		0x7ce8
#define HCODEC_SAD_CONTROL_1		0x7cec
#define HCODEC_QDCT_VLC_QUANT_CTL_0	0x7cf0
#define HCODEC_QDCT_VLC_QUANT_CTL_1	0x7cf4
#define HCODEC_IE_CONTROL		0x7d00
#define HCODEC_SAD_CONTROL		0x7d0c
#define HCODEC_IE_RESULT_BUFFER		0x7d10
#define HCODEC_ME_SKIP_LINE		0x7d34
#define HCODEC_ME_SAD_ENOUGH_01		0x7d40
#define HCODEC_ME_SAD_ENOUGH_23		0x7d44
#define HCODEC_ME_STEP0_CLOSE_MV	0x7d48
#define HCODEC_ME_F_SKIP_SAD		0x7d4c
#define HCODEC_ME_F_SKIP_WEIGHT		0x7d50
#define HCODEC_ME_MV_MERGE_CTL		0x7d54
#define HCODEC_ME_MV_WEIGHT_01		0x7d58
#define HCODEC_ME_MV_WEIGHT_23		0x7d5c
#define HCODEC_ME_SAD_RANGE_INC		0x7d60
#define HCODEC_ME_WEIGHT		0x7d80
#define HCODEC_ADV_MV_CTL0		0x7da4
#define HCODEC_ADV_MV_CTL1		0x7da8
#define HCODEC_V3_SKIP_CONTROL		0x7db0
#define HCODEC_V3_SKIP_WEIGHT		0x7dc0
#define HCODEC_V3_L1_SKIP_MAX_SAD	0x7dc4
#define HCODEC_V3_L2_SKIP_WEIGHT	0x7dc8
#define HCODEC_V3_MV_SAD_TABLE		0x7dcc
#define HCODEC_V3_F_ZERO_CTL_0		0x7dd0
#define HCODEC_V3_F_ZERO_CTL_1		0x7dd4
#define HCODEC_V3_IPRED_TYPE_WEIGHT_0	0x7de0
#define HCODEC_V3_IPRED_TYPE_WEIGHT_1	0x7de4
#define HCODEC_V3_LEFT_SMALL_MAX_SAD	0x7de8
#define HCODEC_V4_FORCE_SKIP_CFG	0x7dec

/* Meson8b MFDIN register bank. */
#define HCODEC_MFDIN_CTRL_MESON8B	0x4044
#define HCODEC_MFDIN_CANVAS_MESON8B	0x404c
#define HCODEC_MFDIN_LINEAR0_MESON8B	0x4050
#define HCODEC_MFDIN_LINEAR1_MESON8B	0x4054
#define HCODEC_MFDIN_SIZE_MESON8B	0x4060
#define HCODEC_MFDIN_ENDIAN_MESON8B	0x4064

/* GXL/GXM move the MFDIN register bank eight word addresses down. */
#define HCODEC_MFDIN_CTRL_GXL		0x4024
#define HCODEC_MFDIN_CANVAS_GXL		0x402c
#define HCODEC_MFDIN_LINEAR0_GXL	0x4030
#define HCODEC_MFDIN_LINEAR1_GXL	0x4034
#define HCODEC_MFDIN_SIZE_GXL		0x4040
#define HCODEC_MFDIN_ENDIAN_GXL		0x4044

#define HCODEC_ASSIST_AMR1_INT0		0x4094
#define HCODEC_ASSIST_AMR1_INT1		0x4098
#define HCODEC_ASSIST_AMR1_INT2		0x409c
#define HCODEC_ASSIST_AMR1_INT3		0x40a0

enum meson_venc_command {
	MESON_VENC_CMD_IDLE = 0,
	MESON_VENC_CMD_SEQUENCE = 1,
	MESON_VENC_CMD_PICTURE = 2,
	MESON_VENC_CMD_IDR = 3,
	MESON_VENC_CMD_NON_IDR = 4,
	MESON_VENC_STATUS_SEQUENCE_DONE = 7,
	MESON_VENC_STATUS_PICTURE_DONE = 8,
	MESON_VENC_STATUS_IDR_DONE = 9,
	MESON_VENC_STATUS_NON_IDR_DONE = 10,
	MESON_VENC_STATUS_ERROR = 0xff,
};

/* DOS top-level registers. */
#define DOS_GEN_CTRL0			0xfc08
#define DOS_SW_RESET1			0xfc1c
#define DOS_GCLK_EN0			0xfc04
#define DOS_MEM_PD_HCODEC		0xfcc8

enum meson_venc_queue_id {
	MESON_VENC_QUEUE_OUTPUT,
	MESON_VENC_QUEUE_CAPTURE,
	MESON_VENC_QUEUE_COUNT,
};

struct meson_venc_q_data {
	u32 fourcc;
	u32 width;
	u32 height;
	struct v4l2_plane_pix_format plane[3];
	u32 num_planes;
	u32 sequence;
};

struct meson_venc_workspace {
	void *vaddr;
	dma_addr_t dma;
	size_t size;
	size_t dct_offset;
	size_t dct_size;
	size_t recon_offset[2];
	size_t recon_size;
	size_t assist_offset;
	size_t dump_offset;
	size_t dump_size;
	size_t cbr_offset;
	u32 stride;
	u32 height;
	u8 canvas[MESON_VENC_CANVAS_COUNT];
	u8 canvas_count;
	u32 recon_canvas[2];
	u32 input_canvas;
};

struct meson_venc_mfdin_regs {
	u32 ctrl;
	u32 canvas;
	u32 linear0;
	u32 linear1;
	u32 size;
	u32 endian;
	u8 width_shift;
};

struct meson_venc_variant {
	const char *name;
	const char *firmware;
	size_t firmware_min_size;
	unsigned long clock_rate;
	u32 ao_sleep_reg;
	u32 ao_iso_reg;
	u32 ao_pwr_mask;
	struct meson_venc_mfdin_regs mfdin;
	bool has_cbr_tables;
	bool wait_ie_reference;
	bool wait_intra_quant;
	bool disable_p_force_skip;
	bool has_gx_protocol;
	bool full_power_reset;
	bool direct_hhi_clock;
	bool planar_input;
};

struct meson_venc_dev {
	struct device *dev;
	const struct meson_codec_child_data *core;
	struct meson_codec_child_data core_data;
	const struct meson_venc_variant *variant;
	/* Serializes the standalone Meson8b DOS register owner. */
	struct mutex hw_lock;
	/* Serializes video-device ioctls and device removal. */
	struct mutex dev_lock;
	struct v4l2_device v4l2_dev;
	struct media_device mdev;
	struct video_device vdev;
	struct v4l2_m2m_dev *m2m_dev;
	struct completion irq_done;
	struct regmap *regmap_hhi;
	u32 irq_status;
	bool powered;
	bool wave_powered;
	struct completion wave_done;
	u32 wave_irq_status;
};

static bool meson_venc_trace_power;
module_param_named(trace_power, meson_venc_trace_power, bool, 0600);
MODULE_PARM_DESC(trace_power, "log HCODEC power and firmware stages");

static void meson_venc_trace_stage(struct meson_venc_dev *venc,
				   const char *stage)
{
	if (meson_venc_trace_power)
		dev_info(venc->dev, "trace: %s\n", stage);
}

static const struct meson_venc_variant meson_venc_meson8b_variant = {
	.name = "meson8b",
	.firmware = "meson/venc/meson8b_h264.bin",
	.firmware_min_size = 2400 * sizeof(u32),
	.clock_rate = 319000000UL,
	.ao_sleep_reg = 0x08,
	.ao_iso_reg = 0x0c,
	.ao_pwr_mask = 0x18,
	.full_power_reset = true,
	.direct_hhi_clock = true,
	.planar_input = true,
	.mfdin = {
		.ctrl = HCODEC_MFDIN_CTRL_MESON8B,
		.canvas = HCODEC_MFDIN_CANVAS_MESON8B,
		.linear0 = HCODEC_MFDIN_LINEAR0_MESON8B,
		.linear1 = HCODEC_MFDIN_LINEAR1_MESON8B,
		.size = HCODEC_MFDIN_SIZE_MESON8B,
		.endian = HCODEC_MFDIN_ENDIAN_MESON8B,
		.width_shift = 12,
	},
};

static const struct meson_venc_variant meson_venc_gxl_variant = {
	.name = "gxl",
	.firmware = "meson/venc/gxl_h264.bin",
	.firmware_min_size = 24 * SZ_1K,
	.clock_rate = 500000000UL,
	.ao_sleep_reg = 0xe8,
	.ao_iso_reg = 0xec,
	.mfdin = {
		.ctrl = HCODEC_MFDIN_CTRL_GXL,
		.canvas = HCODEC_MFDIN_CANVAS_GXL,
		.linear0 = HCODEC_MFDIN_LINEAR0_GXL,
		.linear1 = HCODEC_MFDIN_LINEAR1_GXL,
		.size = HCODEC_MFDIN_SIZE_GXL,
		.endian = HCODEC_MFDIN_ENDIAN_GXL,
		.width_shift = 14,
	},
	.has_cbr_tables = true,
	.wait_ie_reference = true,
	.has_gx_protocol = true,
};

static const struct meson_venc_variant meson_venc_gxm_variant = {
	.name = "gxm",
	.firmware = "meson/venc/gxl_h264.bin",
	.firmware_min_size = 24 * SZ_1K,
	.clock_rate = 667000000UL,
	.ao_sleep_reg = 0xe8,
	.ao_iso_reg = 0xec,
	.mfdin = {
		.ctrl = HCODEC_MFDIN_CTRL_GXL,
		.canvas = HCODEC_MFDIN_CANVAS_GXL,
		.linear0 = HCODEC_MFDIN_LINEAR0_GXL,
		.linear1 = HCODEC_MFDIN_LINEAR1_GXL,
		.size = HCODEC_MFDIN_SIZE_GXL,
		.endian = HCODEC_MFDIN_ENDIAN_GXL,
		.width_shift = 14,
	},
	.has_cbr_tables = true,
	.wait_ie_reference = true,
	.wait_intra_quant = true,
	.disable_p_force_skip = true,
	.has_gx_protocol = true,
};

static const struct meson_venc_variant *
meson_venc_variant_from_revision(enum meson_codec_revision revision)
{
	switch (revision) {
	case MESON_CODEC_REVISION_MESON8B:
		return &meson_venc_meson8b_variant;
	case MESON_CODEC_REVISION_GXL:
	case MESON_CODEC_REVISION_GXLX:
		return &meson_venc_gxl_variant;
	case MESON_CODEC_REVISION_GXM:
		return &meson_venc_gxm_variant;
	case MESON_CODEC_REVISION_GXBB:
	default:
		return NULL;
	}
}

struct meson_wave_ctx;

struct meson_venc_ctx {
	struct meson_venc_dev *venc;
	/* Serializes the two vb2 queues belonging to this context. */
	struct mutex q_lock;
	struct v4l2_fh fh;
	struct v4l2_ctrl_handler ctrl_handler;
	struct meson_venc_q_data q_data[MESON_VENC_QUEUE_COUNT];
	struct meson_venc_workspace workspace;
	struct meson_wave_ctx *wave;
	u32 gop_size;
	u32 h264_initial_qp;
	u32 hevc_initial_qp;
	u32 frame_rate;
	u32 stream_qp;
	u32 frame_count;
	u32 frame_number;
	u32 pic_order_cnt_lsb;
	u32 idr_pic_id;
	u8 recon_index;
	u8 reference_index;
	bool streaming_output;
	bool streaming_capture;
	bool owns_hw;
	bool aborting;
	bool force_keyframe;
	bool hcodec_needs_start;
};

#include "meson-wave420l.h"

static bool meson_venc_is_hevc(struct meson_venc_ctx *ctx)
{
	return ctx->q_data[MESON_VENC_QUEUE_CAPTURE].fourcc == V4L2_PIX_FMT_HEVC;
}

static u32 meson_venc_read(struct meson_venc_dev *venc, u32 reg)
{
	return readl_relaxed(venc->core->dos_base + reg);
}

static void meson_venc_write(struct meson_venc_dev *venc, u32 reg, u32 val)
{
	writel_relaxed(val, venc->core->dos_base + reg);
}

static const u32 meson_venc_v3_mv_sad[64] = {
	0x00000004, 0x00010008, 0x00020010, 0x00030018,
	0x00040020, 0x00050028, 0x00060038, 0x00070048,
	0x00080058, 0x00090068, 0x000a0080, 0x000b0098,
	0x000c00b0, 0x000d00c8, 0x000e00e8, 0x000f0110,
	0x00100002, 0x00110004, 0x00120008, 0x0013000c,
	0x00140010, 0x00150014, 0x0016001c, 0x00170024,
	0x0018002c, 0x00190034, 0x001a0044, 0x001b0054,
	0x001c0064, 0x001d0074, 0x001e0094, 0x001f00b4,
	0x00200006, 0x0021000c, 0x0022000c, 0x00230018,
	0x00240018, 0x00250018, 0x00260018, 0x00270030,
	0x00280030, 0x00290030, 0x002a0030, 0x002b0030,
	0x002c0030, 0x002d0030, 0x002e0030, 0x002f0050,
	0x00300001, 0x00310002, 0x00320002, 0x00330004,
	0x00340004, 0x00350004, 0x00360004, 0x00370006,
	0x00380006, 0x00390006, 0x003a0006, 0x003b0006,
	0x003c0006, 0x003d0006, 0x003e0006, 0x003f0006,
};

static u32 meson_venc_chroma_qp(u32 qp)
{
	static const u8 map[] = {
		0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14,
		15, 16, 17, 18, 19, 20, 21, 22, 23, 24, 25, 26, 27,
		28, 29, 29, 30, 31, 32, 32, 33, 34, 34, 35, 35, 36,
		36, 37, 37, 37, 38, 38, 38, 39, 39, 39,
	};

	return map[min_t(u32, qp, ARRAY_SIZE(map) - 1)];
}

static void meson_venc_program_quant_table(struct meson_venc_dev *venc,
					   u32 start, u32 qp)
{
	u32 packed = qp * 0x01010101;
	unsigned int i;

	meson_venc_write(venc, HCODEC_Q_QUANT_CONTROL,
			 start << 23 | BIT(22));
	for (i = 0; i < 8; i++)
		meson_venc_write(venc, HCODEC_QUANT_TABLE_DATA, packed);
}

static void meson_venc_program_cbr_tables(struct meson_venc_ctx *ctx, u32 qp)
{
	struct meson_venc_workspace *ws = &ctx->workspace;
	u8 *base = ws->vaddr + ws->cbr_offset;
	u16 *risc = (u16 *)base;
	unsigned int i;

	/* The full GXL microcode selects macroblock QP and mode costs from
	 * sixteen 128-byte tables. Leaving this workspace zeroed silently forces
	 * QP 0 even when the slice header advertises another value.
	 */
	for (i = 0; i < MESON_VENC_CBR_TABLE_COUNT; i++) {
		u8 *table = base + i * MESON_VENC_CBR_TABLE_STRIDE;
		u16 *weight = (u16 *)(table + 96);
		u16 step = i >= 13 ? i - 13 : 0;

		memset(table, qp, 96);
		weight[0] = 0x655 + step * 0x380;
		weight[1] = 0x560;
		weight[2] = 0x520 + step * 0x200;
		weight[3] = 0x675 + step * 0x480;
		weight[4] = 0x570 + step * 0x200;
		weight[5] = 0x530 + step * 0x280;
		weight[6] = 0x55aa;
		weight[7] = 0xaa55;
	}

	/* No previous-frame spatial weighting is available to the V4L2 backend
	 * yet. 0xffff matches the BSP's uniform first-frame budget.
	 */
	memset(base + MESON_VENC_CBR_TABLE_SIZE, 0xff,
	       MESON_VENC_CBR_SIZE - MESON_VENC_CBR_TABLE_SIZE);

	/* Match the BSP's ConvertTable2Risc(): the firmware reads four
	 * 16-bit entries in reverse order within each 64-bit word. Uniform
	 * QP/budget entries hide this requirement, but mode weights do not.
	 */
	for (i = 0; i < MESON_VENC_CBR_SIZE / sizeof(*risc); i += 4) {
		swap(risc[i], risc[i + 3]);
		swap(risc[i + 1], risc[i + 2]);
	}
}

static void meson_venc_program_mfdin(struct meson_venc_ctx *ctx)
{
	struct meson_venc_workspace *ws = &ctx->workspace;
	struct meson_venc_dev *venc = ctx->venc;
	struct meson_venc_q_data *out;
	u32 width;
	u32 height;
	u32 canvas;
	const struct meson_venc_mfdin_regs *regs = &venc->variant->mfdin;

	out = &ctx->q_data[MESON_VENC_QUEUE_OUTPUT];
	width = ALIGN(out->width, 16);
	height = out->height;
	canvas = BIT(28) | BIT(26) | BIT(24);
	if (out->fourcc == V4L2_PIX_FMT_YUYV) {
		/* Canvas-backed packed YUYV (iformat 0), downsampled to 4:2:0. */
		canvas = ws->input_canvas | BIT(28) | BIT(26) | 2 << 24;
		meson_venc_write(venc, regs->ctrl, BIT(6));
		meson_venc_write(venc, regs->canvas, canvas);
		meson_venc_write(venc, regs->linear0, 0);
		meson_venc_write(venc, regs->linear1, 0);
	} else {
		bool planar = out->fourcc == V4L2_PIX_FMT_YUV420M;

		/* I420 uses three canvases and half-width chroma samples. */
		if (planar) {
			canvas &= ~BIT(26);
			height = ws->height;
		}
		canvas |= ws->input_canvas;
		meson_venc_write(venc, regs->ctrl, planar ? 4 : 3);
		meson_venc_write(venc, regs->canvas, canvas);
		meson_venc_write(venc, regs->linear0, 0);
		meson_venc_write(venc, regs->linear1, 0);
	}
	meson_venc_write(venc, regs->size,
			 width << regs->width_shift | height);
	meson_venc_write(venc, regs->endian,
			 7 | 6 << 3 | 5 << 6 | 4 << 9 |
			 3 << 12 | 2 << 15 | 1 << 18);
}

static u32 meson_venc_gx_qdct_config(struct meson_venc_ctx *ctx, bool idr)
{
	const struct meson_venc_variant *variant = ctx->venc->variant;
	u32 config = GENMASK(29, 24) | BIT(22) | BIT(21) |
		     BIT(18) | BIT(14) | BIT(12) | BIT(10) | BIT(9) |
		     BIT(8) | BIT(6) | BIT(5) | BIT(4) | BIT(2) | 3;

	/* The GX firmware needs different IE/quant scheduling for I and P.
	 * On GXM, starting intra prediction while quant is merely "not full"
	 * can deadlock at MB_HEADER (QDCT_Q_STATUS=0x69a5, INT_STATUS=9).
	 * Wait for quant on IDRs. P pictures must retain the overlapping
	 * schedule: clearing bit 19 for them stalls at their first macroblock.
	 */
	if (!variant->wait_intra_quant || !idr)
		config |= BIT(19); /* ie_start_when_quant_not_full */
	if (!variant->wait_ie_reference)
		config |= BIT(3); /* ie_not_wait_ref_busy */

	return config;
}

static u32 meson_venc_gx_skip_config(struct meson_venc_ctx *ctx, bool idr)
{
	u32 config = BIT(28) | BIT(27) | 0x60 << 12 | 0x10;

	/* GXM's V3 force-skip shortcut can strand quant at MB_HEADER on
	 * mixed moving/static desktop blocks. Disable only that shortcut on
	 * P pictures, retaining the MV/IPRED weights and normal inter coding.
	 */
	if (idr || !ctx->venc->variant->disable_p_force_skip)
		config |= BIT(31);

	return config;
}

static void meson_venc_protocol_init(struct meson_venc_ctx *ctx, bool idr)
{
	struct meson_venc_dev *venc = ctx->venc;
	struct meson_venc_q_data *out;
	u32 qp = ctx->stream_qp;
	u32 chroma_qp = meson_venc_chroma_qp(qp);
	u32 quant;
	unsigned int i;

	out = &ctx->q_data[MESON_VENC_QUEUE_OUTPUT];
	if (venc->variant->has_cbr_tables)
		meson_venc_program_cbr_tables(ctx, qp);

	meson_venc_write(venc, HCODEC_VLC_TOTAL_BYTES, 0);
	meson_venc_write(venc, HCODEC_VLC_CONFIG, 0x07);
	meson_venc_write(venc, HCODEC_VLC_INT_CONTROL, 0);
	meson_venc_write(venc, HCODEC_ASSIST_AMR1_INT0, 0x15);
	if (venc->variant->has_gx_protocol)
		meson_venc_write(venc, HCODEC_ASSIST_AMR1_INT1, 0x08);
	else
		meson_venc_write(venc, HCODEC_ASSIST_AMR1_INT2, 0x08);
	meson_venc_write(venc, HCODEC_ASSIST_AMR1_INT3, 0x14);
	meson_venc_write(venc, HCODEC_HENC_SCRATCH_5, ctx->idr_pic_id);
	meson_venc_write(venc, HCODEC_HENC_SCRATCH_6,
			 idr ? 0 : ctx->frame_number);
	meson_venc_write(venc, HCODEC_HENC_SCRATCH_7,
			 idr ? 0 : ctx->pic_order_cnt_lsb);
	meson_venc_write(venc, HCODEC_HENC_SCRATCH_8, 4);
	meson_venc_write(venc, HCODEC_HENC_SCRATCH_9, 4);
	meson_venc_write(venc, HCODEC_HENC_SCRATCH_A, 0);
	/* QPPICTURE is the PPS anchor, not the per-picture quantizer. */
	meson_venc_write(venc, HCODEC_HENC_SCRATCH_B, ctx->stream_qp);
	if (venc->variant->has_gx_protocol) {
		meson_venc_write(venc, HCODEC_HENC_SCRATCH_E, 12);
		meson_venc_write(venc, HCODEC_HENC_SCRATCH_F, 0);
		meson_venc_write(venc, HCODEC_HENC_SCRATCH_K, 0x8410);
		meson_venc_write(venc, HCODEC_HENC_SCRATCH_L, 0);
		meson_venc_write(venc, HCODEC_HDEC_MC_OMEM_AUTO,
				 BIT(31) |
				 (((out->width + 15) / 16 - 1) << 16));
		meson_venc_write(venc, HCODEC_VLC_ADV_CONFIG,
				 BIT(9) | BIT(8) | BIT(5) | BIT(4) |
				 BIT(3) | BIT(2) | BIT(1));
		meson_venc_write(venc, HCODEC_QDCT_ADV_CONFIG,
				 meson_venc_gx_qdct_config(ctx, idr));
		meson_venc_write(venc, HCODEC_IE_WEIGHT, 0x5600655);
		meson_venc_write(venc, HCODEC_ME_WEIGHT, 0x520);
		meson_venc_write(venc, HCODEC_SAD_CONTROL_0, 0x5600655);
		meson_venc_write(venc, HCODEC_SAD_CONTROL_1, 0x11100520);
		meson_venc_write(venc, HCODEC_ADV_MV_CTL0,
				 BIT(31) | BIT(30) | 0x240 << 16 | 0x3000);
		meson_venc_write(venc, HCODEC_ADV_MV_CTL1,
				 0x80 << 16 | BIT(15) | 0xe0);
		meson_venc_program_quant_table(venc, 0, qp);
		meson_venc_program_quant_table(venc, 8, qp);
		meson_venc_program_quant_table(venc, 16, qp);
		meson_venc_write(venc, HCODEC_QDCT_VLC_QUANT_CTL_0,
				 qp << 13 | qp);
		meson_venc_write(venc, HCODEC_QDCT_VLC_QUANT_CTL_1,
				 14 << 6 | 13);
	} else {
		meson_venc_write(venc, HCODEC_HENC_SCRATCH_D,
				 idr ? 0x9 : 0xffff00ff);
		meson_venc_write(venc, HCODEC_HENC_SCRATCH_E, 3);
		meson_venc_write(venc, HCODEC_HENC_SCRATCH_F, 0x3300);
		meson_venc_write(venc, HCODEC_HENC_SCRATCH_G,
				 30 << 16 | 0xffff);
		meson_venc_write(venc, HCODEC_HENC_SCRATCH_I,
				 20 << 16 | qp << 8 | qp);
		meson_venc_write(venc, HCODEC_HENC_SCRATCH_J,
				 20 << 24 | 15 << 16 | 10 << 8 | 5);
		meson_venc_write(venc, HCODEC_HENC_SCRATCH_K,
				 60 << 24 | 40 << 16 | 30 << 8 | 20);
		meson_venc_write(venc, HCODEC_HENC_SCRATCH_L, 0);
	}
	meson_venc_write(venc, HCODEC_VLC_PIC_SIZE,
			 out->width | out->height << 16);
	meson_venc_write(venc, HCODEC_VLC_PIC_POSITION, 0);

	quant = chroma_qp << 22 | qp << 16 |
		(chroma_qp % 6) << 12 | (chroma_qp / 6) << 8 |
		(qp % 6) << 4 | qp / 6;
	meson_venc_write(venc, HCODEC_QDCT_Q_QUANT_I, quant);
	meson_venc_write(venc, HCODEC_QDCT_Q_QUANT_P, quant);
	if (venc->variant->has_gx_protocol) {
		/* The GX BSP leaves ENABLE_IGNORE_FUNCTION disabled. The
		 * Meson8b coefficient-discard thresholds can deadlock GX quant
		 * when combined with its V3 force-skip path on moving desktops.
		 * Keep V3 prediction/skip, but do not discard coefficients here.
		 */
		meson_venc_write(venc, HCODEC_IGNORE_CONFIG, 0);
		meson_venc_write(venc, HCODEC_IGNORE_CONFIG_2, 0);
	} else {
		meson_venc_write(venc, HCODEC_IGNORE_CONFIG,
				 BIT(31) | BIT(26) | BIT(21) | 2 << 16 |
				 BIT(15) | BIT(10) | BIT(5) | 2);
		meson_venc_write(venc, HCODEC_IGNORE_CONFIG_2,
				 BIT(31) | BIT(26) | BIT(21) | 5 << 16);
	}

	meson_venc_write(venc, HCODEC_QDCT_MB_CONTROL, BIT(9) | BIT(0));
	meson_venc_write(venc, HCODEC_QDCT_MB_CONTROL,
			 BIT(29) |
			 (venc->variant->has_gx_protocol ? BIT(28) : 0) |
			 BIT(20) | BIT(19) |
			 BIT(18) | BIT(17) | BIT(14) | BIT(13) |
			 BIT(12) | BIT(10));
	meson_venc_write(venc, HCODEC_SAD_CONTROL, BIT(2) | BIT(0));
	meson_venc_write(venc, HCODEC_IE_RESULT_BUFFER, 0);
	meson_venc_write(venc, HCODEC_SAD_CONTROL, BIT(3) | BIT(1));
	meson_venc_write(venc, HCODEC_IE_CONTROL,
			 (venc->variant->has_gx_protocol ? BIT(30) : 0) |
			 BIT(0));
	meson_venc_write(venc, HCODEC_IE_CONTROL,
			 venc->variant->has_gx_protocol ? BIT(30) : 0);

	meson_venc_write(venc, HCODEC_ME_SKIP_LINE,
			 venc->variant->has_gx_protocol ?
			 8 << 24 | 8 << 18 | 2 << 12 :
			 4 << 24 | 4 << 18 | 2 << 12);
	meson_venc_write(venc, HCODEC_ME_MV_MERGE_CTL, 0xff4ab080);
	meson_venc_write(venc, HCODEC_ME_STEP0_CLOSE_MV, 0x40042);
	meson_venc_write(venc, HCODEC_ME_SAD_ENOUGH_01,
			 venc->variant->has_gx_protocol ? 0x4000 : 0);
	meson_venc_write(venc, HCODEC_ME_SAD_ENOUGH_23,
			 venc->variant->has_gx_protocol ? 0x20011 : 0);
	meson_venc_write(venc, HCODEC_ME_F_SKIP_SAD,
			 venc->variant->has_gx_protocol ? 0 : 0x40303010);
	meson_venc_write(venc, HCODEC_ME_F_SKIP_WEIGHT,
			 venc->variant->has_gx_protocol ? 0 : 0x18181818);
	meson_venc_write(venc, HCODEC_ME_MV_WEIGHT_01,
			 venc->variant->has_gx_protocol ? 0 : 0x40302030);
	meson_venc_write(venc, HCODEC_ME_MV_WEIGHT_23,
			 venc->variant->has_gx_protocol ? 0 : 0x4030);
	meson_venc_write(venc, HCODEC_ME_SAD_RANGE_INC,
			 venc->variant->has_gx_protocol ? 1 : 0x03030303);

	if (venc->variant->has_gx_protocol) {
		meson_venc_write(venc, HCODEC_V4_FORCE_SKIP_CFG,
				 qp << 26 | qp << 20 | 5 << 16 | 6 << 12);
		meson_venc_write(venc, HCODEC_V3_SKIP_CONTROL,
				 meson_venc_gx_skip_config(ctx, idr));
		meson_venc_write(venc, HCODEC_V3_SKIP_WEIGHT, 0x00080010);
		meson_venc_write(venc, HCODEC_V3_L1_SKIP_MAX_SAD, 0x00000006);
		meson_venc_write(venc, HCODEC_V3_L2_SKIP_WEIGHT, 0x02500003);
		meson_venc_write(venc, HCODEC_V3_F_ZERO_CTL_0, 0x05700675);
		meson_venc_write(venc, HCODEC_V3_F_ZERO_CTL_1, 0x00030530);
		for (i = 0; i < ARRAY_SIZE(meson_venc_v3_mv_sad); i++)
			meson_venc_write(venc, HCODEC_V3_MV_SAD_TABLE,
					 meson_venc_v3_mv_sad[i]);
		meson_venc_write(venc, HCODEC_V3_IPRED_TYPE_WEIGHT_0,
				 0x08042818);
		meson_venc_write(venc, HCODEC_V3_IPRED_TYPE_WEIGHT_1,
				 0x0c08040c);
		meson_venc_write(venc, HCODEC_V3_LEFT_SMALL_MAX_SAD,
				 0x00400000);
	}
	meson_venc_write(venc, HCODEC_IE_DATA_FEED_BUFF_INFO, 0);
	meson_venc_write(venc, HCODEC_CURR_CANVAS_CTRL, 0);
	meson_venc_write(venc, HCODEC_VLC_CONFIG,
			 meson_venc_read(venc, HCODEC_VLC_CONFIG) | BIT(0));
	meson_venc_write(venc, HCODEC_ASSIST_MBOX2_CLR_REG, 1);
}

static void meson_venc_workspace_free(struct meson_venc_ctx *ctx)
{
	struct meson_venc_workspace *ws = &ctx->workspace;
	unsigned int i;

	for (i = 0; i < ws->canvas_count; i++)
		meson_canvas_free(ctx->venc->core->canvas, ws->canvas[i]);

	if (ws->vaddr)
		dma_free_coherent(ctx->venc->core->dma_dev, ws->size,
				  ws->vaddr, ws->dma);

	memset(ws, 0, sizeof(*ws));
}

static int meson_venc_workspace_config_canvas(struct meson_venc_ctx *ctx)
{
	struct meson_venc_workspace *ws = &ctx->workspace;
	struct meson_canvas *canvas = ctx->venc->core->canvas;
	unsigned int frame;
	unsigned int plane;
	unsigned int count = ctx->q_data[MESON_VENC_QUEUE_OUTPUT].fourcc ==
			     V4L2_PIX_FMT_YUV420M ? MESON_VENC_CANVAS_COUNT :
			     MESON_VENC_INPUT_CANVAS_UV + 1;
	int ret;

	for (plane = 0; plane < count; plane++) {
		ret = meson_canvas_alloc(canvas, &ws->canvas[plane]);
		if (ret)
			return ret;
		ws->canvas_count++;
	}

	for (frame = 0; frame < ARRAY_SIZE(ws->recon_offset); frame++) {
		dma_addr_t y = ws->dma + ws->recon_offset[frame];
		dma_addr_t uv = y + (size_t)ws->stride * ws->height;
		u8 *id = &ws->canvas[frame * 3];

		ret = meson_canvas_config(canvas, id[0], lower_32_bits(y),
					  ws->stride, ws->height,
					  MESON_CANVAS_WRAP_NONE,
					  MESON_CANVAS_BLKMODE_LINEAR, 0);
		if (ret)
			return ret;

		ret = meson_canvas_config(canvas, id[1], lower_32_bits(uv),
					  ws->stride, ws->height / 2,
					  MESON_CANVAS_WRAP_NONE,
					  MESON_CANVAS_BLKMODE_LINEAR, 0);
		if (ret)
			return ret;

		ret = meson_canvas_config(canvas, id[2], lower_32_bits(uv),
					  ws->stride, ws->height / 2,
					  MESON_CANVAS_WRAP_NONE,
					  MESON_CANVAS_BLKMODE_LINEAR, 0);
		if (ret)
			return ret;

		ws->recon_canvas[frame] = id[0] | (id[1] << 8) |
					  (id[2] << 16);
	}

	return 0;
}

static int meson_venc_workspace_alloc(struct meson_venc_ctx *ctx)
{
	struct meson_venc_q_data *out;
	struct meson_venc_workspace *ws = &ctx->workspace;
	size_t pixels;
	int ret;

	if (ws->vaddr)
		return 0;

	out = &ctx->q_data[MESON_VENC_QUEUE_OUTPUT];
	ws->stride = ALIGN(out->width, MESON_VENC_STRIDE_ALIGN);
	ws->height = ALIGN(out->height, 16);
	pixels = (size_t)ws->stride * ws->height;

	ws->dct_offset = 0;
	ws->dct_size = ALIGN(pixels * 4, MESON_VENC_WORK_ALIGN);
	ws->recon_offset[0] = ws->dct_size;
	ws->recon_size = ALIGN(pixels * 3 / 2, MESON_VENC_WORK_ALIGN);
	ws->recon_offset[1] = ws->recon_offset[0] + ws->recon_size;
	ws->assist_offset = ALIGN(ws->recon_offset[1] + ws->recon_size +
				  MESON_VENC_WORK_ALIGN,
				  MESON_VENC_WORK_ALIGN);
	ws->dump_offset = ALIGN(ws->assist_offset + MESON_VENC_ASSIST_SIZE,
				MESON_VENC_WORK_ALIGN);
	ws->dump_size = ALIGN(DIV_ROUND_UP(out->width, 16) *
			      DIV_ROUND_UP(out->height, 16) *
			      MESON_VENC_DUMP_BYTES_PER_MB,
			      MESON_VENC_WORK_ALIGN);
	ws->cbr_offset = ws->dump_offset + ws->dump_size;
	ws->size = ALIGN(ws->cbr_offset +
			 (ctx->venc->variant->has_cbr_tables ?
			  MESON_VENC_CBR_SIZE : 0),
			 MESON_VENC_WORK_ALIGN);

	ws->vaddr = dma_alloc_coherent(ctx->venc->core->dma_dev, ws->size,
				       &ws->dma, GFP_KERNEL);
	if (!ws->vaddr)
		return -ENOMEM;

	if (upper_32_bits(ws->dma) ||
	    upper_32_bits(ws->dma + ws->size - 1)) {
		dev_err(ctx->venc->dev,
			"workspace DMA range exceeds 32 bits\n");
		ret = -ERANGE;
		goto free_workspace;
	}

	memset(ws->vaddr, 0, ws->size);
	ret = meson_venc_workspace_config_canvas(ctx);
	if (ret) {
		dev_err(ctx->venc->dev, "failed to configure recon Canvas: %d\n",
			ret);
		goto free_workspace;
	}

	dev_dbg(ctx->venc->dev,
		"workspace %zu bytes for %ux%u, DMA %pad\n",
		ws->size, out->width, out->height, &ws->dma);

	return 0;

free_workspace:
	meson_venc_workspace_free(ctx);
	return ret;
}

static void meson_venc_workspace_program(struct meson_venc_ctx *ctx)
{
	struct meson_venc_workspace *ws = &ctx->workspace;
	struct meson_venc_dev *venc = ctx->venc;
	u32 dct = lower_32_bits(ws->dma + ws->dct_offset);
	u32 assist = lower_32_bits(ws->dma + ws->assist_offset);
	u32 dump = lower_32_bits(ws->dma + ws->dump_offset);

	meson_venc_write(venc, HCODEC_QDCT_MB_START_PTR, dct);
	meson_venc_write(venc, HCODEC_QDCT_MB_END_PTR,
			 dct + ws->dct_size - 1);
	meson_venc_write(venc, HCODEC_QDCT_MB_WR_PTR, dct);
	meson_venc_write(venc, HCODEC_QDCT_MB_RD_PTR, dct);
	meson_venc_write(venc, HCODEC_QDCT_MB_BUFF, 0);
	meson_venc_write(venc, HCODEC_HENC_SCRATCH_1, assist);
	if (venc->variant->has_gx_protocol) {
		meson_venc_write(venc, HCODEC_HENC_SCRATCH_I, dump);
	} else {
		u32 macroblocks = DIV_ROUND_UP(ws->stride, 16) *
				  DIV_ROUND_UP(ws->height, 16);
		u32 bits_size = ALIGN(macroblocks * sizeof(u32), SZ_8K);

		meson_venc_write(venc, HCODEC_HENC_SCRATCH_M, dump);
		meson_venc_write(venc, HCODEC_HENC_SCRATCH_N, dump + bits_size);
	}
	if (venc->variant->has_cbr_tables) {
		u32 cbr = lower_32_bits(ws->dma + ws->cbr_offset);

		meson_venc_write(venc, HCODEC_HENC_SCRATCH_3, cbr);
		meson_venc_write(venc, HCODEC_HENC_SCRATCH_4, cbr + SZ_2K);
		meson_venc_write(venc, HCODEC_HENC_SCRATCH_G,
				 8 << 28 | 12 << 24 | 2 << 16 | 4);
		meson_venc_write(venc, HCODEC_HENC_SCRATCH_J, 16 << 16 | 9);
	}

	meson_venc_write(venc, HCODEC_REC_CANVAS_ADDR,
			 ws->recon_canvas[ctx->recon_index]);
	meson_venc_write(venc, HCODEC_DBKR_CANVAS_ADDR,
			 ws->recon_canvas[ctx->recon_index]);
	meson_venc_write(venc, HCODEC_DBKW_CANVAS_ADDR,
			 ws->recon_canvas[ctx->recon_index]);
	meson_venc_write(venc, HCODEC_ANC0_CANVAS_ADDR,
			 ws->recon_canvas[ctx->reference_index]);
	meson_venc_write(venc, HCODEC_VLC_HCMD_CONFIG, 0);
}

static int meson_venc_program_planar_input(struct meson_venc_ctx *ctx,
					   struct vb2_buffer *vb)
{
	struct meson_venc_workspace *ws = &ctx->workspace;
	const struct meson_venc_q_data *out = &ctx->q_data[MESON_VENC_QUEUE_OUTPUT];
	const u8 *canvas = &ws->canvas[MESON_VENC_INPUT_CANVAS_Y];
	unsigned int i;
	int ret;

	for (i = 0; i < out->num_planes; i++) {
		dma_addr_t addr = vb2_dma_contig_plane_dma_addr(vb, i);
		u32 height = i ? ws->height / 2 : ws->height;

		if (upper_32_bits(addr) ||
		    upper_32_bits((u64)addr + out->plane[i].sizeimage - 1) ||
		    !IS_ALIGNED(addr, 8))
			return -ERANGE;

		ret = meson_canvas_config(ctx->venc->core->canvas, canvas[i],
					  lower_32_bits(addr),
					  out->plane[i].bytesperline, height,
					  MESON_CANVAS_WRAP_NONE,
					  MESON_CANVAS_BLKMODE_LINEAR, 0);
		if (ret)
			return ret;
	}

	ws->input_canvas = canvas[0] | canvas[1] << 8 | canvas[2] << 16;
	return 0;
}

static int meson_venc_job_program_buffers(struct meson_venc_ctx *ctx,
					  struct vb2_v4l2_buffer *src,
					  struct vb2_v4l2_buffer *dst,
					  size_t dst_offset)
{
	struct meson_venc_workspace *ws = &ctx->workspace;
	struct meson_venc_dev *venc = ctx->venc;
	struct meson_venc_q_data *out;
	dma_addr_t src_dma;
	dma_addr_t dst_dma;
	dma_addr_t dst_write_dma;
	size_t src_y_size;
	size_t src_size;
	size_t dst_size;
	u8 canvas_y = ws->canvas[MESON_VENC_INPUT_CANVAS_Y];
	u8 canvas_uv = ws->canvas[MESON_VENC_INPUT_CANVAS_UV];
	int ret;

	out = &ctx->q_data[MESON_VENC_QUEUE_OUTPUT];
	dst_dma = vb2_dma_contig_plane_dma_addr(&dst->vb2_buf, 0);
	dst_size = vb2_plane_size(&dst->vb2_buf, 0);

	if (dst_size < ctx->q_data[MESON_VENC_QUEUE_CAPTURE].plane[0].sizeimage ||
	    dst_offset >= dst_size)
		return -EINVAL;

	dst_write_dma = dst_dma + dst_offset;

	if (upper_32_bits(dst_dma) || upper_32_bits(dst_dma + dst_size - 1) ||
	    upper_32_bits(dst_write_dma))
		return -ERANGE;

	if (out->fourcc == V4L2_PIX_FMT_YUV420M) {
		ret = meson_venc_program_planar_input(ctx, &src->vb2_buf);
		if (ret)
			return ret;
		goto program_capture;
	}

	src_dma = vb2_dma_contig_plane_dma_addr(&src->vb2_buf, 0);
	src_y_size = (size_t)out->plane[0].bytesperline * out->height;
	src_size = out->fourcc == V4L2_PIX_FMT_YUYV ? src_y_size :
		   src_y_size * 3 / 2;
	if (vb2_plane_size(&src->vb2_buf, 0) < src_size)
		return -EINVAL;
	if (upper_32_bits(src_dma) || upper_32_bits(src_dma + src_size - 1))
		return -ERANGE;

	if (out->fourcc == V4L2_PIX_FMT_YUYV) {
		ret = meson_canvas_config(venc->core->canvas, canvas_y,
					  lower_32_bits(src_dma),
					  out->plane[0].bytesperline, out->height,
					  MESON_CANVAS_WRAP_NONE,
					  MESON_CANVAS_BLKMODE_LINEAR, 0);
		if (ret)
			return ret;
		ws->input_canvas = canvas_y;
		goto program_capture;
	}

	ret = meson_canvas_config(venc->core->canvas, canvas_y,
				  lower_32_bits(src_dma), ws->stride,
				  out->height, MESON_CANVAS_WRAP_NONE,
				  MESON_CANVAS_BLKMODE_LINEAR, 0);
	if (ret)
		return ret;

	ret = meson_canvas_config(venc->core->canvas, canvas_uv,
				  lower_32_bits(src_dma + src_y_size),
				  ws->stride, out->height / 2,
				  MESON_CANVAS_WRAP_NONE,
				  MESON_CANVAS_BLKMODE_LINEAR, 0);
	if (ret)
		return ret;

	ws->input_canvas = canvas_y | (canvas_uv << 8);

program_capture:
	meson_venc_write(venc, HCODEC_VLC_VB_MEM_CTL,
			 BIT(31) | (0x3f << 24) | (0x20 << 16) | 2);
	meson_venc_write(venc, HCODEC_VLC_VB_START_PTR,
			 lower_32_bits(dst_dma));
	meson_venc_write(venc, HCODEC_VLC_VB_END_PTR,
			 lower_32_bits(dst_dma + dst_size - 1));
	meson_venc_write(venc, HCODEC_VLC_VB_WR_PTR,
			 lower_32_bits(dst_write_dma));
	meson_venc_write(venc, HCODEC_VLC_VB_SW_RD_PTR,
			 lower_32_bits(dst_dma));
	meson_venc_write(venc, HCODEC_VLC_VB_CONTROL, 1);
	meson_venc_write(venc, HCODEC_VLC_VB_CONTROL,
			 (7 << 3) | BIT(1));

	return 0;
}

static void meson_venc_pulse_reset(struct meson_venc_dev *venc, u32 mask)
{
	meson_venc_read(venc, DOS_SW_RESET1);
	meson_venc_write(venc, DOS_SW_RESET1, mask);
	meson_venc_write(venc, DOS_SW_RESET1, 0);
	meson_venc_read(venc, DOS_SW_RESET1);
}

static void meson_venc_reset(struct meson_venc_dev *venc)
{
	meson_venc_pulse_reset(venc, HCODEC_CORE_RESET_MASK);
}

static void meson_venc_start_cpu(struct meson_venc_dev *venc)
{
	meson_venc_pulse_reset(venc, HCODEC_CPU_RESET_MASK);
	meson_venc_write(venc, HCODEC_MPSR, 1);
}

static int meson_venc_power_on(struct meson_venc_dev *venc)
{
	u32 val;
	int ret;

	meson_venc_trace_stage(venc, "entering HCODEC power-on");
	ret = clk_prepare_enable(venc->core->dos_clk);
	if (ret)
		return dev_err_probe(venc->dev, ret,
				     "failed to enable DOS clock\n");
	meson_venc_trace_stage(venc, "DOS clock enabled");

	if (venc->variant->direct_hhi_clock) {
		ret = regmap_update_bits(venc->regmap_hhi, HHI_VDEC_CLK_CNTL,
					 HHI_VDEC_HCODEC_MASK,
					 HHI_VDEC_HCODEC_319M);
	} else {
		ret = clk_set_rate(venc->core->hcodec_clk,
				   venc->variant->clock_rate);
	}
	if (ret)
		goto disable_dos;
	meson_venc_trace_stage(venc, "HCODEC rate configured");
	if (venc->variant->ao_pwr_mask) {
		regmap_update_bits(venc->core->regmap_ao, 0,
				   venc->variant->ao_pwr_mask, 0);
		usleep_range(10, 20);
		meson_venc_trace_stage(venc, "AO power control enabled");
	}

	regmap_update_bits(venc->core->regmap_ao, venc->variant->ao_sleep_reg,
			   HCODEC_PWR_SLEEP_MASK, 0);
	usleep_range(10, 20);
	meson_venc_trace_stage(venc, "AO sleep cleared");

	meson_venc_trace_stage(venc, "asserting full HCODEC reset");
	meson_venc_pulse_reset(venc, venc->variant->full_power_reset ?
			       U32_MAX : HCODEC_STOP_RESET_MASK);
	meson_venc_trace_stage(venc, "full HCODEC reset complete");

	ret = clk_prepare_enable(venc->core->hcodec_clk);
	if (ret) {
		regmap_update_bits(venc->core->regmap_ao,
				   venc->variant->ao_sleep_reg,
				   HCODEC_PWR_SLEEP_MASK,
				   HCODEC_PWR_SLEEP_MASK);
		goto disable_dos;
	}
	meson_venc_trace_stage(venc, "HCODEC clock enabled");

	if (venc->core->dos_reg_lock)
		mutex_lock(venc->core->dos_reg_lock);
	val = meson_venc_read(venc, DOS_GCLK_EN0);
	meson_venc_write(venc, DOS_GCLK_EN0, val | DOS_GCLK_EN0_HCODEC);
	if (venc->core->dos_reg_lock)
		mutex_unlock(venc->core->dos_reg_lock);
	meson_venc_trace_stage(venc, "HCODEC internal gates enabled");

	meson_venc_write(venc, DOS_MEM_PD_HCODEC, 0);
	meson_venc_trace_stage(venc, "HCODEC memory powered");
	regmap_update_bits(venc->core->regmap_ao, venc->variant->ao_iso_reg,
			   HCODEC_PWR_ISO_MASK, 0);
	usleep_range(10, 20);
	meson_venc_trace_stage(venc, "HCODEC isolation cleared");

	if (venc->core->dos_reg_lock)
		mutex_lock(venc->core->dos_reg_lock);
	val = meson_venc_read(venc, DOS_GEN_CTRL0);
	meson_venc_write(venc, DOS_GEN_CTRL0, val | BIT(0));
	meson_venc_write(venc, DOS_GEN_CTRL0, val & ~BIT(0));
	if (venc->core->dos_reg_lock)
		mutex_unlock(venc->core->dos_reg_lock);
	meson_venc_trace_stage(venc, "HCODEC automatic gate reset");
	if (!venc->variant->has_gx_protocol)
		usleep_range(10000, 11000);
	meson_venc_trace_stage(venc, "HCODEC power stable");

	meson_venc_write(venc, HCODEC_ASSIST_MBOX2_MASK, 0);
	meson_venc_write(venc, HCODEC_ASSIST_MBOX2_CLR_REG, 1);
	WRITE_ONCE(venc->powered, true);
	meson_venc_trace_stage(venc, "HCODEC mailbox initialized");

	return 0;

disable_dos:
	clk_disable_unprepare(venc->core->dos_clk);
	return dev_err_probe(venc->dev, ret,
			     "failed to configure HCODEC clocks\n");
}

static int meson_venc_stop_cpu(struct meson_venc_dev *venc)
{
	u32 val;
	int ret;

	meson_venc_trace_stage(venc, "stopping HCODEC CPU");
	meson_venc_write(venc, HCODEC_ASSIST_MBOX2_MASK, 0);
	meson_venc_write(venc, HCODEC_ASSIST_MBOX2_CLR_REG, 1);
	meson_venc_write(venc, HCODEC_MPSR, 0);
	meson_venc_write(venc, HCODEC_CPSR, 0);

	ret = readl_relaxed_poll_timeout(venc->core->dos_base +
					 HCODEC_IMEM_DMA_CTRL, val,
					 !(val & BIT(15)), 10,
					 MESON_VENC_DMA_TIMEOUT_US);
	meson_venc_pulse_reset(venc, HCODEC_STOP_RESET_MASK);
	meson_venc_trace_stage(venc, "HCODEC CPU stopped");

	return ret;
}

static void meson_venc_power_off(struct meson_venc_dev *venc)
{
	u32 val;
	int ret;

	if (!READ_ONCE(venc->powered))
		return;
	meson_venc_trace_stage(venc, "powering HCODEC off");

	ret = meson_venc_stop_cpu(venc);
	if (ret)
		dev_warn(venc->dev, "HCODEC DMA did not become idle\n");

	WRITE_ONCE(venc->powered, false);
	regmap_update_bits(venc->core->regmap_ao, venc->variant->ao_iso_reg,
			   HCODEC_PWR_ISO_MASK, HCODEC_PWR_ISO_MASK);
	meson_venc_write(venc, DOS_MEM_PD_HCODEC, U32_MAX);
	if (venc->core->dos_reg_lock)
		mutex_lock(venc->core->dos_reg_lock);
	val = meson_venc_read(venc, DOS_GCLK_EN0);
	meson_venc_write(venc, DOS_GCLK_EN0, val & ~DOS_GCLK_EN0_HCODEC);
	if (venc->core->dos_reg_lock)
		mutex_unlock(venc->core->dos_reg_lock);
	clk_disable_unprepare(venc->core->hcodec_clk);
	regmap_update_bits(venc->core->regmap_ao, venc->variant->ao_sleep_reg,
			   HCODEC_PWR_SLEEP_MASK, HCODEC_PWR_SLEEP_MASK);
	clk_disable_unprepare(venc->core->dos_clk);
	meson_venc_trace_stage(venc, "HCODEC powered off");
}

static int meson_venc_load_firmware(struct meson_venc_dev *venc)
{
	const struct firmware *fw;
	dma_addr_t mc_dma;
	void *mc_addr;
	u32 val;
	int ret;

	meson_venc_trace_stage(venc, "requesting firmware");
	ret = request_firmware(&fw, venc->variant->firmware, venc->dev);
	if (ret)
		return dev_err_probe(venc->dev, ret,
				     "failed to request %s\n",
				     venc->variant->firmware);

	if (fw->size < venc->variant->firmware_min_size ||
	    fw->size > MESON_VENC_MC_SIZE) {
		dev_err(venc->dev,
			"firmware is %zu bytes; expected %zu..%u byte raw microcode\n",
			fw->size, venc->variant->firmware_min_size,
			MESON_VENC_MC_SIZE);
		ret = -EINVAL;
		goto release_firmware;
	}

	mc_addr = dma_alloc_coherent(venc->core->dma_dev,
				     MESON_VENC_MC_SIZE, &mc_dma,
				     GFP_KERNEL);
	if (!mc_addr) {
		ret = -ENOMEM;
		goto release_firmware;
	}

	if (upper_32_bits(mc_dma)) {
		dev_err(venc->dev, "firmware DMA address exceeds 32 bits\n");
		ret = -ERANGE;
		goto free_dma;
	}

	memset(mc_addr, 0, MESON_VENC_MC_SIZE);
	memcpy(mc_addr, fw->data, fw->size);
	dma_wmb();
	meson_venc_trace_stage(venc, "starting firmware DMA");
	meson_venc_write(venc, HCODEC_MPSR, 0);
	meson_venc_write(venc, HCODEC_CPSR, 0);
	meson_venc_write(venc, HCODEC_ASSIST_MMC_CTRL1, 0x32);
	meson_venc_write(venc, HCODEC_IMEM_DMA_ADR, lower_32_bits(mc_dma));
	meson_venc_write(venc, HCODEC_IMEM_DMA_COUNT,
			 MESON_VENC_MC_DMA_COUNT);
	meson_venc_write(venc, HCODEC_IMEM_DMA_CTRL,
			 BIT(15) | (7 << 16));

	ret = readl_relaxed_poll_timeout(venc->core->dos_base +
					 HCODEC_IMEM_DMA_CTRL, val,
					 !(val & BIT(15)), 10,
					 MESON_VENC_DMA_TIMEOUT_US);
	if (ret)
		dev_err(venc->dev, "firmware DMA timed out\n");
	else
		meson_venc_trace_stage(venc, "firmware DMA complete");

free_dma:
	dma_free_coherent(venc->core->dma_dev, MESON_VENC_MC_SIZE,
			  mc_addr, mc_dma);
release_firmware:
	release_firmware(fw);
	return ret;
}

static int meson_venc_hw_prepare(struct meson_venc_ctx *ctx)
{
	struct meson_venc_dev *venc = ctx->venc;
	int ret;

	meson_venc_trace_stage(venc, "preparing HCODEC hardware");
	ret = meson_venc_power_on(venc);
	if (ret)
		return ret;

	ret = meson_venc_load_firmware(venc);
	if (ret) {
		meson_venc_power_off(venc);
		return ret;
	}

	meson_venc_reset(venc);
	meson_venc_workspace_program(ctx);

	return 0;
}

static int meson_venc_prepare_command(struct meson_venc_ctx *ctx,
				      struct vb2_v4l2_buffer *src,
				      struct vb2_v4l2_buffer *dst,
				      size_t dst_offset, bool idr)
{
	struct meson_venc_dev *venc = ctx->venc;
	int ret;

	meson_venc_write(venc, HCODEC_ASSIST_MBOX2_MASK, 0);
	meson_venc_write(venc, HCODEC_MPSR, 0);
	meson_venc_write(venc, HCODEC_CPSR, 0);
	meson_venc_reset(venc);
	meson_venc_workspace_program(ctx);

	ret = meson_venc_job_program_buffers(ctx, src, dst, dst_offset);
	if (ret)
		return ret;

	meson_venc_program_mfdin(ctx);
	meson_venc_protocol_init(ctx, idr);
	dma_wmb();
	meson_venc_write(venc, HCODEC_HENC_SCRATCH_0,
			 MESON_VENC_CMD_IDLE);
	ctx->hcodec_needs_start = true;

	return 0;
}

static int meson_venc_command(struct meson_venc_ctx *ctx, u32 command,
			      u32 expected)
{
	struct meson_venc_dev *venc = ctx->venc;
	unsigned long timeout;
	u32 status;

	reinit_completion(&venc->irq_done);
	WRITE_ONCE(venc->irq_status, MESON_VENC_CMD_IDLE);
	if (venc->variant->has_gx_protocol) {
		u32 mb_type = 0;

		/* BSP IE_ME_MB_TYPE: automatic skip run in bits 31:16,
		 * automatic inter/intra modes in bits 7:4 and 3:0. Bits 15:8
		 * are not part of either mode. Header commands use no MB mode.
		 */
		if (command == MESON_VENC_CMD_IDR)
			mb_type = 0x9;
		else if (command == MESON_VENC_CMD_NON_IDR)
			mb_type = 0xffff00ff;
		meson_venc_write(venc, HCODEC_HENC_SCRATCH_D, mb_type);
	}
	meson_venc_write(venc, HCODEC_ASSIST_MBOX2_MASK, 1);
	meson_venc_write(venc, HCODEC_HENC_SCRATCH_0, command);
	/* Publish parameters and the command before releasing the RISC CPU,
	 * as in the BSP. Only SEQUENCE -> PICTURE continues without reset.
	 */
	if (ctx->hcodec_needs_start) {
		meson_venc_start_cpu(venc);
		ctx->hcodec_needs_start = false;
	}

	timeout = msecs_to_jiffies(MESON_VENC_CMD_TIMEOUT_MS);
	timeout = wait_for_completion_timeout(&venc->irq_done, timeout);
	if (!timeout) {
		dev_err(venc->dev,
			"command %u timeout: status %#x bytes %#x VLC %#x/%#x DCT %#x/%#x\n",
			command,
			meson_venc_read(venc, HCODEC_HENC_SCRATCH_0),
			meson_venc_read(venc, HCODEC_VLC_TOTAL_BYTES),
			meson_venc_read(venc, HCODEC_VLC_VB_WR_PTR),
			meson_venc_read(venc, HCODEC_VLC_VB_END_PTR),
			meson_venc_read(venc, HCODEC_QDCT_MB_WR_PTR),
			meson_venc_read(venc, HCODEC_QDCT_MB_RD_PTR));
		return -ETIMEDOUT;
	}

	if (READ_ONCE(ctx->aborting))
		return -ECANCELED;

	status = READ_ONCE(venc->irq_status);
	if (status != expected) {
		dev_err(venc->dev,
			"command %u completed with status %#x, expected %#x\n",
			command, status, expected);
		return status == MESON_VENC_STATUS_ERROR ? -EIO : -EPROTO;
	}

	return 0;
}

static int meson_venc_finalize_headers(struct vb2_v4l2_buffer *dst,
				       size_t headers, size_t header_span)
{
	struct dma_buf *dbuf = dst->vb2_buf.planes[0].dbuf;
	u8 *data;
	size_t offset;
	bool found_sps = false;
	int ret = 0;

	if (dbuf) {
		ret = dma_buf_begin_cpu_access(dbuf, DMA_BIDIRECTIONAL);
		if (ret)
			return ret;
	}

	data = vb2_plane_vaddr(&dst->vb2_buf, 0);
	if (!data) {
		ret = -EFAULT;
		goto end_access;
	}

	/*
	 * The Amlogic firmware emits Baseline syntax but leaves both Baseline
	 * constraint bits clear. FFmpeg consequently classifies the stream as
	 * unrestricted Baseline, while its DXVA/D3D11 hardware path accepts
	 * Constrained Baseline, Main and High only. The generated stream already
	 * obeys Constrained Baseline (CAVLC, no B slices, one reference frame), so
	 * make the SPS declaration match the actual bitstream capabilities.
	 */
	for (offset = 0; offset + 7 <= headers; offset++) {
		size_t nal;

		if (data[offset] || data[offset + 1])
			continue;
		if (data[offset + 2] == 1)
			nal = offset + 3;
		else if (offset + 4 <= headers && !data[offset + 2] &&
			 data[offset + 3] == 1)
			nal = offset + 4;
		else
			continue;

		if (nal + 4 > headers || (data[nal] & 0x1f) != 7)
			continue;
		if (data[nal + 1] != 66) {
			ret = -EPROTO;
			goto end_access;
		}

		data[nal + 2] |= BIT(7) | BIT(6);
		found_sps = true;
		break;
	}

	if (!found_sps) {
		ret = -EPROTO;
		goto end_access;
	}

	memset(data + headers, 0, header_span - headers);

end_access:
	if (dbuf) {
		int end_ret;

		end_ret = dma_buf_end_cpu_access(dbuf, DMA_BIDIRECTIONAL);
		if (!ret)
			ret = end_ret;
	}

	return ret;
}

static void meson_venc_advance_reference(struct meson_venc_ctx *ctx, bool idr)
{
	u8 index = ctx->recon_index;

	ctx->recon_index = ctx->reference_index;
	ctx->reference_index = index;
	if (idr) {
		ctx->idr_pic_id = (ctx->idr_pic_id + 1) & 0xffff;
		ctx->frame_number = 1;
		ctx->pic_order_cnt_lsb = 2;
	} else {
		ctx->frame_number = (ctx->frame_number + 1) & 0xf;
		ctx->pic_order_cnt_lsb =
			(ctx->pic_order_cnt_lsb + 2) & 0xf;
	}
	ctx->frame_count++;
}

static int meson_venc_encode_idr(struct meson_venc_ctx *ctx,
				 struct vb2_v4l2_buffer *src,
				 struct vb2_v4l2_buffer *dst,
				 size_t *payload)
{
	struct meson_venc_dev *venc = ctx->venc;
	size_t dst_size = vb2_plane_size(&dst->vb2_buf, 0);
	u32 headers;
	u32 header_span;
	u32 frame;
	int ret;

	/* Emit SPS and PPS into the beginning of this capture buffer. */
	ret = meson_venc_prepare_command(ctx, src, dst, 0, true);
	if (ret)
		return ret;
	ret = meson_venc_command(ctx, MESON_VENC_CMD_SEQUENCE,
				 MESON_VENC_STATUS_SEQUENCE_DONE);
	if (ret)
		return ret;
	ret = meson_venc_command(ctx, MESON_VENC_CMD_PICTURE,
				 MESON_VENC_STATUS_PICTURE_DONE);
	if (ret)
		return ret;

	headers = meson_venc_read(venc, HCODEC_VLC_TOTAL_BYTES);
	if (!headers || headers >= dst_size) {
		dev_err(venc->dev, "invalid SPS/PPS size %u (buffer %zu)\n",
			headers, dst_size);
		return -EOVERFLOW;
	}
	header_span = ALIGN(headers, 8);

	/* The BSP resets HCODEC after PICTURE_DONE. Preserve the headers and
	 * resume at the next hardware-supported write-pointer boundary. Annex-B
	 * permits zero padding between NAL units, so clear the alignment gap.
	 */
	ret = meson_venc_prepare_command(ctx, src, dst, header_span, true);
	if (ret)
		return ret;
	ret = meson_venc_command(ctx, MESON_VENC_CMD_IDR,
				 MESON_VENC_STATUS_IDR_DONE);
	if (ret)
		return ret;

	frame = meson_venc_read(venc, HCODEC_VLC_TOTAL_BYTES);
	if (!frame || frame > dst_size - header_span) {
		dev_err(venc->dev, "invalid IDR size %u (remaining %zu)\n",
			frame, dst_size - header_span);
		return -EOVERFLOW;
	}
	ret = meson_venc_finalize_headers(dst, headers, header_span);
	if (ret)
		return ret;

	*payload = header_span + frame;
	meson_venc_advance_reference(ctx, true);
	return 0;
}

static int meson_venc_encode_p(struct meson_venc_ctx *ctx,
			       struct vb2_v4l2_buffer *src,
			       struct vb2_v4l2_buffer *dst,
			       size_t *payload)
{
	struct meson_venc_dev *venc = ctx->venc;
	size_t dst_size = vb2_plane_size(&dst->vb2_buf, 0);
	u32 frame;
	int ret;

	ret = meson_venc_prepare_command(ctx, src, dst, 0, false);
	if (ret)
		return ret;
	/* The GXL full microcode reports IDR_DONE for both frame commands.
	 * The requested command and resulting NAL type distinguish the frame.
	 */
	ret = meson_venc_command(ctx, MESON_VENC_CMD_NON_IDR,
				 MESON_VENC_STATUS_IDR_DONE);
	if (ret)
		return ret;

	frame = meson_venc_read(venc, HCODEC_VLC_TOTAL_BYTES);
	if (!frame || frame > dst_size) {
		dev_err(venc->dev, "invalid P-frame size %u (buffer %zu)\n",
			frame, dst_size);
		return -EOVERFLOW;
	}

	*payload = frame;
	meson_venc_advance_reference(ctx, false);
	return 0;
}

static irqreturn_t meson_venc_irq(int irq, void *data)
{
	struct meson_venc_dev *venc = data;

	if (!READ_ONCE(venc->powered))
		return IRQ_NONE;

	meson_venc_write(venc, HCODEC_ASSIST_MBOX2_CLR_REG, 1);
	WRITE_ONCE(venc->irq_status,
		   meson_venc_read(venc, HCODEC_HENC_SCRATCH_0));
	complete(&venc->irq_done);

	return IRQ_HANDLED;
}

static struct meson_venc_ctx *fh_to_ctx(void *priv)
{
	return container_of(priv, struct meson_venc_ctx, fh);
}

static struct meson_venc_q_data *
meson_venc_get_q_data(struct meson_venc_ctx *ctx, enum v4l2_buf_type type)
{
	if (type == V4L2_BUF_TYPE_VIDEO_OUTPUT_MPLANE)
		return &ctx->q_data[MESON_VENC_QUEUE_OUTPUT];
	if (type == V4L2_BUF_TYPE_VIDEO_CAPTURE_MPLANE)
		return &ctx->q_data[MESON_VENC_QUEUE_CAPTURE];

	return NULL;
}

static bool meson_venc_type_is_valid(enum v4l2_buf_type type)
{
	return type == V4L2_BUF_TYPE_VIDEO_OUTPUT_MPLANE ||
	       type == V4L2_BUF_TYPE_VIDEO_CAPTURE_MPLANE;
}

static u32 meson_venc_raw_size(u32 bytesperline, u32 height)
{
	return bytesperline * height * 3 / 2;
}

static u32 meson_venc_output_size(u32 fourcc, u32 bytesperline, u32 height)
{
	if (fourcc == V4L2_PIX_FMT_YUYV)
		return bytesperline * height;

	return meson_venc_raw_size(bytesperline, height);
}

static u32 meson_venc_coded_size(u32 width, u32 height)
{
	u32 worst_case = ALIGN(width * height * 4 + SZ_64K, SZ_64K);

	return max_t(u32, MESON_VENC_MIN_CODED_SIZE, worst_case);
}

static void meson_venc_set_default_formats(struct meson_venc_ctx *ctx)
{
	struct meson_venc_q_data *out;
	struct meson_venc_q_data *cap;

	out = &ctx->q_data[MESON_VENC_QUEUE_OUTPUT];
	out->fourcc = V4L2_PIX_FMT_NV12;
	out->num_planes = 1;
	out->width = MESON_VENC_DEF_WIDTH;
	out->height = MESON_VENC_DEF_HEIGHT;
	out->plane[0].bytesperline = ALIGN(out->width, MESON_VENC_STRIDE_ALIGN);
	out->plane[0].sizeimage = meson_venc_raw_size(out->plane[0].bytesperline, out->height);

	cap = &ctx->q_data[MESON_VENC_QUEUE_CAPTURE];
	cap->fourcc = V4L2_PIX_FMT_H264;
	cap->num_planes = 1;
	cap->width = out->width;
	cap->height = out->height;
	cap->plane[0].bytesperline = 0;
	cap->plane[0].sizeimage = meson_venc_coded_size(cap->width, cap->height);
}

static int meson_venc_s_ctrl(struct v4l2_ctrl *ctrl)
{
	struct meson_venc_ctx *ctx =
		container_of(ctrl->handler, struct meson_venc_ctx, ctrl_handler);

	switch (ctrl->id) {
	case V4L2_CID_MPEG_VIDEO_GOP_SIZE:
		WRITE_ONCE(ctx->gop_size, ctrl->val);
		break;
	case V4L2_CID_MPEG_VIDEO_H264_I_FRAME_QP:
		WRITE_ONCE(ctx->h264_initial_qp, ctrl->val);
		break;
	case V4L2_CID_MPEG_VIDEO_HEVC_I_FRAME_QP:
		WRITE_ONCE(ctx->hevc_initial_qp, ctrl->val);
		break;
	case V4L2_CID_MPEG_VIDEO_H264_P_FRAME_QP:
	case V4L2_CID_MPEG_VIDEO_HEVC_P_FRAME_QP:
	case V4L2_CID_MPEG_VIDEO_BITRATE_MODE:
	case V4L2_CID_MPEG_VIDEO_BITRATE:
	case V4L2_CID_MPEG_VIDEO_BITRATE_PEAK:
	case V4L2_CID_MPEG_VIDEO_FRAME_RC_ENABLE:
		/* Compatibility with clients that unconditionally set these.
		 * Every picture uses the initial I-frame QP latched at STREAMON;
		 * bitrate requests never change quantization or add filler.
		 */
		break;
	case V4L2_CID_MPEG_VIDEO_FORCE_KEY_FRAME:
		WRITE_ONCE(ctx->force_keyframe, true);
		break;
	default:
		return -EINVAL;
	}

	return 0;
}

static const struct v4l2_ctrl_ops meson_venc_ctrl_ops = {
	.s_ctrl = meson_venc_s_ctrl,
};

static int meson_venc_ctrls_init(struct meson_venc_ctx *ctx)
{
	struct v4l2_ctrl_handler *handler = &ctx->ctrl_handler;

	v4l2_ctrl_handler_init(handler, 13);
	v4l2_ctrl_new_std(handler, NULL, V4L2_CID_MIN_BUFFERS_FOR_OUTPUT,
			  1, 1, 1, 1);
	v4l2_ctrl_new_std(handler, NULL, V4L2_CID_MPEG_VIDEO_B_FRAMES,
			  0, 0, 1, 0);
	v4l2_ctrl_new_std(handler, &meson_venc_ctrl_ops,
			  V4L2_CID_MPEG_VIDEO_GOP_SIZE, 1,
			  MESON_VENC_MAX_GOP, 1, MESON_VENC_DEFAULT_GOP);
	v4l2_ctrl_new_std(handler, &meson_venc_ctrl_ops,
			  V4L2_CID_MPEG_VIDEO_H264_I_FRAME_QP,
			  0, 51, 1, MESON_VENC_CQP);
	v4l2_ctrl_new_std(handler, &meson_venc_ctrl_ops,
			  V4L2_CID_MPEG_VIDEO_H264_P_FRAME_QP,
			  0, 51, 1, MESON_VENC_CQP);
	v4l2_ctrl_new_std_menu(handler, &meson_venc_ctrl_ops,
			       V4L2_CID_MPEG_VIDEO_BITRATE_MODE,
			       V4L2_MPEG_VIDEO_BITRATE_MODE_CQ, 0,
			       V4L2_MPEG_VIDEO_BITRATE_MODE_CQ);
	v4l2_ctrl_new_std(handler, &meson_venc_ctrl_ops,
			  V4L2_CID_MPEG_VIDEO_BITRATE,
			  MESON_VENC_MIN_BITRATE, MESON_VENC_MAX_BITRATE,
			  1000, MESON_VENC_DEFAULT_BITRATE);
	v4l2_ctrl_new_std(handler, &meson_venc_ctrl_ops,
			  V4L2_CID_MPEG_VIDEO_BITRATE_PEAK,
			  MESON_VENC_MIN_BITRATE, MESON_VENC_MAX_BITRATE,
			  1000, MESON_VENC_DEFAULT_PEAK_BITRATE);
	v4l2_ctrl_new_std(handler, &meson_venc_ctrl_ops,
			  V4L2_CID_MPEG_VIDEO_FRAME_RC_ENABLE,
			  0, 1, 1, 0);
	v4l2_ctrl_new_std(handler, &meson_venc_ctrl_ops,
			  V4L2_CID_MPEG_VIDEO_FORCE_KEY_FRAME, 0, 0, 0, 0);
	v4l2_ctrl_new_std_menu(handler, NULL,
			       V4L2_CID_MPEG_VIDEO_H264_PROFILE,
			       V4L2_MPEG_VIDEO_H264_PROFILE_CONSTRAINED_BASELINE,
			       ~BIT_ULL(V4L2_MPEG_VIDEO_H264_PROFILE_CONSTRAINED_BASELINE),
			       V4L2_MPEG_VIDEO_H264_PROFILE_CONSTRAINED_BASELINE);
	v4l2_ctrl_new_std_menu(handler, NULL,
			       V4L2_CID_MPEG_VIDEO_H264_LEVEL,
			       V4L2_MPEG_VIDEO_H264_LEVEL_4_0,
			       ~BIT_ULL(V4L2_MPEG_VIDEO_H264_LEVEL_4_0),
			       V4L2_MPEG_VIDEO_H264_LEVEL_4_0);
	v4l2_ctrl_new_std_menu(handler, NULL,
			       V4L2_CID_MPEG_VIDEO_HEADER_MODE,
			       V4L2_MPEG_VIDEO_HEADER_MODE_JOINED_WITH_1ST_FRAME,
			       BIT_ULL(V4L2_MPEG_VIDEO_HEADER_MODE_SEPARATE),
			       V4L2_MPEG_VIDEO_HEADER_MODE_JOINED_WITH_1ST_FRAME);
	if (handler->error)
		return handler->error;

	if (ctx->venc->core->wave_base) {
		v4l2_ctrl_new_std(handler, &meson_venc_ctrl_ops,
				  V4L2_CID_MPEG_VIDEO_HEVC_I_FRAME_QP, 0, 51, 1, 26);
		v4l2_ctrl_new_std(handler, &meson_venc_ctrl_ops,
				  V4L2_CID_MPEG_VIDEO_HEVC_P_FRAME_QP, 0, 51, 1, 26);
		v4l2_ctrl_new_std_menu(handler, NULL,
			V4L2_CID_MPEG_VIDEO_HEVC_PROFILE,
			V4L2_MPEG_VIDEO_HEVC_PROFILE_MAIN, 0,
			V4L2_MPEG_VIDEO_HEVC_PROFILE_MAIN);
		if (handler->error)
			return handler->error;
	}

	ctx->fh.ctrl_handler = handler;
	return v4l2_ctrl_handler_setup(handler);
}

static int meson_venc_querycap(struct file *file, void *priv,
			       struct v4l2_capability *cap)
{
	struct meson_venc_ctx *ctx = fh_to_ctx(priv);

	strscpy(cap->driver, MESON_VENC_NAME, sizeof(cap->driver));
	strscpy(cap->card, "Amlogic Meson Video Encoder", sizeof(cap->card));
	snprintf(cap->bus_info, sizeof(cap->bus_info), "platform:%s",
		 dev_name(ctx->venc->dev));

	return 0;
}

static int meson_venc_enum_fmt(struct file *file, void *priv,
			       struct v4l2_fmtdesc *f)
{
	struct meson_venc_ctx *ctx = fh_to_ctx(priv);

	if (!meson_venc_type_is_valid(f->type))
		return -EINVAL;

	if (!V4L2_TYPE_IS_OUTPUT(f->type)) {
		if (f->index == 0)
			f->pixelformat = V4L2_PIX_FMT_H264;
		else if (f->index == 1 && ctx->venc->core->wave_base)
			f->pixelformat = V4L2_PIX_FMT_HEVC;
		else
			return -EINVAL;
		return 0;
	}

	if (f->index == 0)
		f->pixelformat = V4L2_PIX_FMT_NV12;
	else if (f->index == 1 && !meson_venc_is_hevc(ctx))
		f->pixelformat = V4L2_PIX_FMT_YUYV;
	else if (f->index == 2 && ctx->venc->variant->planar_input)
		f->pixelformat = V4L2_PIX_FMT_YUV420M;
	else
		return -EINVAL;

	return 0;
}

static int meson_venc_enum_framesizes(struct file *file, void *priv,
				      struct v4l2_frmsizeenum *fsize)
{
	struct meson_venc_ctx *ctx = fh_to_ctx(priv);

	if (fsize->index)
		return -EINVAL;
	if (fsize->pixel_format != V4L2_PIX_FMT_NV12 &&
	    fsize->pixel_format != V4L2_PIX_FMT_YUYV &&
	    fsize->pixel_format != V4L2_PIX_FMT_H264 &&
	    !(fsize->pixel_format == V4L2_PIX_FMT_YUV420M &&
	      ctx->venc->variant->planar_input) &&
	    !(fsize->pixel_format == V4L2_PIX_FMT_HEVC &&
	      ctx->venc->core->wave_base))
		return -EINVAL;

	fsize->type = V4L2_FRMSIZE_TYPE_STEPWISE;
	fsize->stepwise.min_width = MESON_VENC_MIN_WIDTH;
	fsize->stepwise.max_width = MESON_VENC_MAX_WIDTH;
	fsize->stepwise.step_width = 2;
	fsize->stepwise.min_height = MESON_VENC_MIN_HEIGHT;
	fsize->stepwise.max_height = MESON_VENC_MAX_HEIGHT;
	fsize->stepwise.step_height = 2;
	if (fsize->pixel_format == V4L2_PIX_FMT_HEVC ||
	    (fsize->pixel_format == V4L2_PIX_FMT_NV12 && meson_venc_is_hevc(ctx))) {
		fsize->stepwise.min_width = 256;
		fsize->stepwise.min_height = 128;
		fsize->stepwise.step_width = 8;
	}

	return 0;
}

static void meson_venc_clamp_dimensions(u32 *width, u32 *height)
{
	*width = clamp_t(u32, *width, MESON_VENC_MIN_WIDTH,
			 MESON_VENC_MAX_WIDTH) & ~1U;
	*height = clamp_t(u32, *height, MESON_VENC_MIN_HEIGHT,
			  MESON_VENC_MAX_HEIGHT) & ~1U;
}

static int meson_venc_try_fmt(struct file *file, void *priv,
			      struct v4l2_format *f)
{
	struct meson_venc_ctx *ctx = fh_to_ctx(priv);
	struct v4l2_pix_format_mplane *pix = &f->fmt.pix_mp;
	u32 bytesperline;
	u32 min_size;

	if (!meson_venc_type_is_valid(f->type))
		return -EINVAL;

	meson_venc_clamp_dimensions(&pix->width, &pix->height);
	if ((V4L2_TYPE_IS_OUTPUT(f->type) && meson_venc_is_hevc(ctx)) ||
	    (!V4L2_TYPE_IS_OUTPUT(f->type) && pix->pixelformat == V4L2_PIX_FMT_HEVC &&
	     ctx->venc->core->wave_base)) {
		pix->width = max_t(u32, pix->width, 256) & ~7U;
		pix->height = max_t(u32, pix->height, 128);
	}
	pix->field = V4L2_FIELD_NONE;
	pix->num_planes = 1;
	pix->flags = 0;

	if (V4L2_TYPE_IS_OUTPUT(f->type)) {
		if (!pix->colorspace)
			pix->colorspace = V4L2_COLORSPACE_REC709;
		if (pix->pixelformat == V4L2_PIX_FMT_YUV420M &&
		    ctx->venc->variant->planar_input) {
			const u32 height = ALIGN(pix->height, 16);
			unsigned int i;

			pix->num_planes = 3;
			bytesperline = ALIGN(pix->width, MESON_VENC_STRIDE_ALIGN);
			for (i = 0; i < pix->num_planes; i++) {
				u32 stride = i ? bytesperline / 2 : bytesperline;

				pix->plane_fmt[i].bytesperline = stride;
				pix->plane_fmt[i].sizeimage = stride * (i ? height / 2 : height);
			}
			return 0;
		}
		if (meson_venc_is_hevc(ctx) ||
		    (pix->pixelformat != V4L2_PIX_FMT_NV12 &&
		     pix->pixelformat != V4L2_PIX_FMT_YUYV))
			pix->pixelformat = V4L2_PIX_FMT_NV12;
		bytesperline = pix->pixelformat == V4L2_PIX_FMT_YUYV ?
			ALIGN(pix->width * 2, MESON_VENC_STRIDE_ALIGN) :
			ALIGN(pix->width, MESON_VENC_STRIDE_ALIGN);
		pix->plane_fmt[0].bytesperline = bytesperline;
		pix->plane_fmt[0].sizeimage =
			meson_venc_output_size(pix->pixelformat, bytesperline,
					       pix->height);
		/* WAVE fetches complete 8-line blocks even when the SPS crops
		 * the last block. UV still starts after the visible luma rows.
		 */
		if (meson_venc_is_hevc(ctx))
			pix->plane_fmt[0].sizeimage =
				meson_venc_raw_size(bytesperline, ALIGN(pix->height, 8));
	} else {
		if (pix->pixelformat != V4L2_PIX_FMT_HEVC ||
		    !ctx->venc->core->wave_base)
			pix->pixelformat = V4L2_PIX_FMT_H264;
		pix->plane_fmt[0].bytesperline = 0;
		min_size = meson_venc_coded_size(pix->width, pix->height);
		if (pix->plane_fmt[0].sizeimage < min_size)
			pix->plane_fmt[0].sizeimage = min_size;
	}

	return 0;
}

static int meson_venc_g_fmt(struct file *file, void *priv,
			    struct v4l2_format *f)
{
	struct meson_venc_ctx *ctx = fh_to_ctx(priv);
	struct meson_venc_q_data *q_data;
	struct v4l2_pix_format_mplane *pix = &f->fmt.pix_mp;

	q_data = meson_venc_get_q_data(ctx, f->type);
	if (!q_data)
		return -EINVAL;

	pix->width = q_data->width;
	pix->height = q_data->height;
	pix->pixelformat = q_data->fourcc;
	pix->field = V4L2_FIELD_NONE;
	pix->num_planes = q_data->num_planes;
	memcpy(pix->plane_fmt, q_data->plane,
	       q_data->num_planes * sizeof(q_data->plane[0]));
	if (V4L2_TYPE_IS_OUTPUT(f->type))
		pix->colorspace = V4L2_COLORSPACE_REC709;

	return 0;
}

static int meson_venc_s_fmt(struct file *file, void *priv,
			    struct v4l2_format *f)
{
	struct meson_venc_ctx *ctx = fh_to_ctx(priv);
	struct meson_venc_q_data *q_data;
	struct v4l2_pix_format_mplane *pix = &f->fmt.pix_mp;
	struct vb2_queue *vq;
	int ret;

	ret = meson_venc_try_fmt(file, priv, f);
	if (ret)
		return ret;

	vq = v4l2_m2m_get_vq(ctx->fh.m2m_ctx, f->type);
	if (!vq)
		return -EINVAL;
	if (vb2_is_busy(vq) || ctx->owns_hw)
		return -EBUSY;

	q_data = meson_venc_get_q_data(ctx, f->type);
	q_data->fourcc = pix->pixelformat;
	q_data->width = pix->width;
	q_data->height = pix->height;
	q_data->num_planes = pix->num_planes;
	memcpy(q_data->plane, pix->plane_fmt,
	       pix->num_planes * sizeof(q_data->plane[0]));

	return 0;
}

static int meson_venc_g_parm(struct file *file, void *priv,
			     struct v4l2_streamparm *parm)
{
	struct meson_venc_ctx *ctx = fh_to_ctx(priv);
	struct v4l2_outputparm *output = &parm->parm.output;

	if (parm->type != V4L2_BUF_TYPE_VIDEO_OUTPUT_MPLANE)
		return -EINVAL;

	memset(output, 0, sizeof(*output));
	output->capability = V4L2_CAP_TIMEPERFRAME;
	output->timeperframe.numerator = 1;
	output->timeperframe.denominator = READ_ONCE(ctx->frame_rate);
	return 0;
}

static int meson_venc_s_parm(struct file *file, void *priv,
			     struct v4l2_streamparm *parm)
{
	struct meson_venc_ctx *ctx = fh_to_ctx(priv);
	struct v4l2_fract *timeperframe =
		&parm->parm.output.timeperframe;
	u32 frame_rate;

	if (parm->type != V4L2_BUF_TYPE_VIDEO_OUTPUT_MPLANE)
		return -EINVAL;

	if (!timeperframe->numerator || !timeperframe->denominator) {
		frame_rate = MESON_VENC_DEFAULT_FPS;
	} else {
		frame_rate = DIV_ROUND_CLOSEST(timeperframe->denominator,
					       timeperframe->numerator);
		frame_rate = clamp_t(u32, frame_rate, 1, MESON_VENC_MAX_FPS);
	}
	WRITE_ONCE(ctx->frame_rate, frame_rate);

	return meson_venc_g_parm(file, priv, parm);
}

static int meson_venc_subscribe_event(struct v4l2_fh *fh,
				      const struct v4l2_event_subscription *sub)
{
	if (sub->type == V4L2_EVENT_EOS)
		return v4l2_event_subscribe(fh, sub, 0, NULL);

	return v4l2_ctrl_subscribe_event(fh, sub);
}

static const struct v4l2_ioctl_ops meson_venc_ioctl_ops = {
	.vidioc_querycap = meson_venc_querycap,
	.vidioc_enum_fmt_vid_out = meson_venc_enum_fmt,
	.vidioc_enum_fmt_vid_cap = meson_venc_enum_fmt,
	.vidioc_enum_framesizes = meson_venc_enum_framesizes,
	.vidioc_try_fmt_vid_out_mplane = meson_venc_try_fmt,
	.vidioc_try_fmt_vid_cap_mplane = meson_venc_try_fmt,
	.vidioc_g_fmt_vid_out_mplane = meson_venc_g_fmt,
	.vidioc_g_fmt_vid_cap_mplane = meson_venc_g_fmt,
	.vidioc_s_fmt_vid_out_mplane = meson_venc_s_fmt,
	.vidioc_s_fmt_vid_cap_mplane = meson_venc_s_fmt,
	.vidioc_g_parm = meson_venc_g_parm,
	.vidioc_s_parm = meson_venc_s_parm,
	.vidioc_reqbufs = v4l2_m2m_ioctl_reqbufs,
	.vidioc_querybuf = v4l2_m2m_ioctl_querybuf,
	.vidioc_prepare_buf = v4l2_m2m_ioctl_prepare_buf,
	.vidioc_qbuf = v4l2_m2m_ioctl_qbuf,
	.vidioc_dqbuf = v4l2_m2m_ioctl_dqbuf,
	.vidioc_create_bufs = v4l2_m2m_ioctl_create_bufs,
	.vidioc_expbuf = v4l2_m2m_ioctl_expbuf,
	.vidioc_streamon = v4l2_m2m_ioctl_streamon,
	.vidioc_streamoff = v4l2_m2m_ioctl_streamoff,
	.vidioc_try_encoder_cmd = v4l2_m2m_ioctl_try_encoder_cmd,
	.vidioc_encoder_cmd = v4l2_m2m_ioctl_encoder_cmd,
	.vidioc_subscribe_event = meson_venc_subscribe_event,
	.vidioc_unsubscribe_event = v4l2_event_unsubscribe,
};

static int meson_venc_queue_setup(struct vb2_queue *vq,
				  unsigned int *nbuffers,
				  unsigned int *nplanes,
				  unsigned int sizes[],
				  struct device *alloc_devs[])
{
	struct meson_venc_ctx *ctx = vb2_get_drv_priv(vq);
	struct meson_venc_q_data *q_data;
	unsigned int i;

	q_data = meson_venc_get_q_data(ctx, vq->type);
	if (!q_data)
		return -EINVAL;

	if (*nplanes) {
		if (*nplanes != q_data->num_planes)
			return -EINVAL;
		for (i = 0; i < *nplanes; i++)
			if (sizes[i] < q_data->plane[i].sizeimage)
				return -EINVAL;
		return 0;
	}

	*nplanes = q_data->num_planes;
	for (i = 0; i < *nplanes; i++)
		sizes[i] = q_data->plane[i].sizeimage;

	return 0;
}

static int meson_venc_buf_out_validate(struct vb2_buffer *vb)
{
	struct vb2_v4l2_buffer *vbuf = to_vb2_v4l2_buffer(vb);

	if (vbuf->field == V4L2_FIELD_ANY)
		vbuf->field = V4L2_FIELD_NONE;

	return vbuf->field == V4L2_FIELD_NONE ? 0 : -EINVAL;
}

static int meson_venc_buf_prepare(struct vb2_buffer *vb)
{
	struct meson_venc_ctx *ctx = vb2_get_drv_priv(vb->vb2_queue);
	struct meson_venc_q_data *q_data;
	unsigned int i;

	q_data = meson_venc_get_q_data(ctx, vb->vb2_queue->type);
	if (!q_data || vb->num_planes != q_data->num_planes)
		return -EINVAL;

	for (i = 0; i < q_data->num_planes; i++) {
		u32 size = q_data->plane[i].sizeimage;

		if (vb2_plane_size(vb, i) < size)
			return -EINVAL;
		if (q_data->fourcc == V4L2_PIX_FMT_YUV420M &&
		    (vb->planes[i].data_offset || vb2_get_plane_payload(vb, i) < size))
			return -EINVAL;

		vb2_set_plane_payload(vb, i,
				      V4L2_TYPE_IS_OUTPUT(vb->type) ? size : 0);
	}

	return 0;
}

static void meson_venc_buf_queue(struct vb2_buffer *vb)
{
	struct meson_venc_ctx *ctx = vb2_get_drv_priv(vb->vb2_queue);

	v4l2_m2m_buf_queue(ctx->fh.m2m_ctx, to_vb2_v4l2_buffer(vb));
}

static void meson_venc_reset_stream_state(struct meson_venc_ctx *ctx)
{
	ctx->frame_count = 0;
	ctx->frame_number = 0;
	ctx->pic_order_cnt_lsb = 0;
	ctx->idr_pic_id = 0;
	ctx->recon_index = 0;
	ctx->reference_index = 1;
	/* Latch once per session, including across IDRs and error recovery. */
	ctx->stream_qp = meson_venc_is_hevc(ctx) ?
		READ_ONCE(ctx->hevc_initial_qp) : READ_ONCE(ctx->h264_initial_qp);
}

static int meson_venc_start_streaming(struct vb2_queue *vq,
				      unsigned int count)
{
	struct meson_venc_ctx *ctx = vb2_get_drv_priv(vq);
	struct meson_venc_q_data *q_data;
	struct meson_venc_q_data *out = &ctx->q_data[MESON_VENC_QUEUE_OUTPUT];
	struct meson_venc_q_data *cap = &ctx->q_data[MESON_VENC_QUEUE_CAPTURE];
	struct vb2_v4l2_buffer *vbuf;
	int ret;

	q_data = meson_venc_get_q_data(ctx, vq->type);
	if (!q_data)
		return -EINVAL;

	if (meson_venc_is_hevc(ctx) &&
	    (out->fourcc != V4L2_PIX_FMT_NV12 || out->width != cap->width ||
	     out->height != cap->height || out->width < 256 || out->height < 128 ||
	     (out->width & 7) ||
	     out->plane[0].sizeimage < meson_venc_raw_size(out->plane[0].bytesperline,
						ALIGN(out->height, 8)))) {
		while ((vbuf = V4L2_TYPE_IS_OUTPUT(vq->type) ?
			v4l2_m2m_src_buf_remove(ctx->fh.m2m_ctx) :
			v4l2_m2m_dst_buf_remove(ctx->fh.m2m_ctx)))
			v4l2_m2m_buf_done(vbuf, VB2_BUF_STATE_QUEUED);
		return -EINVAL;
	}

	if (!ctx->owns_hw) {
		if (!mutex_trylock(ctx->venc->core->hw_lock)) {
			while ((vbuf = V4L2_TYPE_IS_OUTPUT(vq->type) ?
				v4l2_m2m_src_buf_remove(ctx->fh.m2m_ctx) :
				v4l2_m2m_dst_buf_remove(ctx->fh.m2m_ctx)))
				v4l2_m2m_buf_done(vbuf, VB2_BUF_STATE_QUEUED);
			return -EBUSY;
		}
		ctx->owns_hw = true;
		meson_venc_reset_stream_state(ctx);

		WRITE_ONCE(ctx->aborting, false);
		if (meson_venc_is_hevc(ctx)) {
			ret = meson_wave_prepare(ctx);
		} else {
			ret = meson_venc_workspace_alloc(ctx);
			if (!ret)
				ret = meson_venc_hw_prepare(ctx);
		}
		if (ret) {
			meson_venc_workspace_free(ctx);
			ctx->owns_hw = false;
			mutex_unlock(ctx->venc->core->hw_lock);
			while ((vbuf = V4L2_TYPE_IS_OUTPUT(vq->type) ?
				v4l2_m2m_src_buf_remove(ctx->fh.m2m_ctx) :
				v4l2_m2m_dst_buf_remove(ctx->fh.m2m_ctx)))
				v4l2_m2m_buf_done(vbuf, VB2_BUF_STATE_QUEUED);
			return ret;
		}
	}

	if (V4L2_TYPE_IS_OUTPUT(vq->type))
		ctx->streaming_output = true;
	else
		ctx->streaming_capture = true;

	q_data->sequence = 0;
	return 0;
}

static void meson_venc_stop_streaming(struct vb2_queue *vq)
{
	struct meson_venc_ctx *ctx = vb2_get_drv_priv(vq);
	struct vb2_v4l2_buffer *vbuf;

	for (;;) {
		if (V4L2_TYPE_IS_OUTPUT(vq->type))
			vbuf = v4l2_m2m_src_buf_remove(ctx->fh.m2m_ctx);
		else
			vbuf = v4l2_m2m_dst_buf_remove(ctx->fh.m2m_ctx);
		if (!vbuf)
			break;
		v4l2_m2m_buf_done(vbuf, VB2_BUF_STATE_ERROR);
	}

	if (V4L2_TYPE_IS_OUTPUT(vq->type))
		ctx->streaming_output = false;
	else
		ctx->streaming_capture = false;

	if (ctx->owns_hw && !ctx->streaming_output &&
	    !ctx->streaming_capture) {
		if (meson_venc_is_hevc(ctx))
			meson_wave_release(ctx);
		else {
			meson_venc_power_off(ctx->venc);
			meson_venc_workspace_free(ctx);
		}
		ctx->owns_hw = false;
		mutex_unlock(ctx->venc->core->hw_lock);
	}
}

static const struct vb2_ops meson_venc_qops = {
	.queue_setup = meson_venc_queue_setup,
	.buf_out_validate = meson_venc_buf_out_validate,
	.buf_prepare = meson_venc_buf_prepare,
	.buf_queue = meson_venc_buf_queue,
	.start_streaming = meson_venc_start_streaming,
	.stop_streaming = meson_venc_stop_streaming,
	.wait_prepare = vb2_ops_wait_prepare,
	.wait_finish = vb2_ops_wait_finish,
};

static int meson_venc_queue_init(void *priv, struct vb2_queue *src_vq,
				 struct vb2_queue *dst_vq)
{
	struct meson_venc_ctx *ctx = priv;
	int ret;

	src_vq->type = V4L2_BUF_TYPE_VIDEO_OUTPUT_MPLANE;
	src_vq->io_modes = VB2_MMAP | VB2_DMABUF;
	src_vq->drv_priv = ctx;
	src_vq->buf_struct_size = sizeof(struct v4l2_m2m_buffer);
	src_vq->ops = &meson_venc_qops;
	src_vq->mem_ops = &vb2_dma_contig_memops;
	src_vq->timestamp_flags = V4L2_BUF_FLAG_TIMESTAMP_COPY;
	src_vq->lock = &ctx->q_lock;
	src_vq->dev = ctx->venc->core->dma_dev;

	ret = vb2_queue_init(src_vq);
	if (ret)
		return ret;

	dst_vq->type = V4L2_BUF_TYPE_VIDEO_CAPTURE_MPLANE;
	dst_vq->io_modes = VB2_MMAP | VB2_DMABUF;
	dst_vq->drv_priv = ctx;
	dst_vq->buf_struct_size = sizeof(struct v4l2_m2m_buffer);
	dst_vq->ops = &meson_venc_qops;
	dst_vq->mem_ops = &vb2_dma_contig_memops;
	dst_vq->timestamp_flags = V4L2_BUF_FLAG_TIMESTAMP_COPY;
	dst_vq->lock = &ctx->q_lock;
	dst_vq->dev = ctx->venc->core->dma_dev;

	return vb2_queue_init(dst_vq);
}

static void meson_venc_device_run(void *priv)
{
	struct meson_venc_ctx *ctx = priv;
	struct meson_venc_q_data *out;
	struct meson_venc_q_data *cap;
	struct vb2_v4l2_buffer *src;
	struct vb2_v4l2_buffer *dst;
	size_t payload = 0;
	bool keyframe;
	int recover_ret;
	int ret;

	src = v4l2_m2m_src_buf_remove(ctx->fh.m2m_ctx);
	dst = v4l2_m2m_dst_buf_remove(ctx->fh.m2m_ctx);
	if (!src || !dst) {
		if (src)
			v4l2_m2m_buf_done(src, VB2_BUF_STATE_ERROR);
		if (dst)
			v4l2_m2m_buf_done(dst, VB2_BUF_STATE_ERROR);
		v4l2_m2m_job_finish(ctx->venc->m2m_dev, ctx->fh.m2m_ctx);
		return;
	}

	out = &ctx->q_data[MESON_VENC_QUEUE_OUTPUT];
	cap = &ctx->q_data[MESON_VENC_QUEUE_CAPTURE];
	src->sequence = out->sequence++;
	dst->sequence = cap->sequence++;
	dst->vb2_buf.timestamp = src->vb2_buf.timestamp;
	WRITE_ONCE(ctx->aborting, false);
	keyframe = !ctx->frame_count || READ_ONCE(ctx->force_keyframe) ||
		   !(ctx->frame_count % READ_ONCE(ctx->gop_size));
	if (meson_venc_is_hevc(ctx)) {
		WRITE_ONCE(ctx->force_keyframe, false);
		ret = meson_wave_reconfigure(ctx, &keyframe);
		if (!ret)
			ret = meson_wave_encode(ctx, src, dst, keyframe, &payload);
	} else {
		if (keyframe) {
			WRITE_ONCE(ctx->force_keyframe, false);
			ret = meson_venc_encode_idr(ctx, src, dst, &payload);
		} else {
			ret = meson_venc_encode_p(ctx, src, dst, &payload);
		}
	}
	if (ret) {
		WRITE_ONCE(ctx->force_keyframe, true);
		if (meson_venc_is_hevc(ctx)) {
			if (ctx->wave)
				ctx->wave->instance = false;
			meson_wave_release(ctx);
			recover_ret = meson_wave_prepare(ctx);
		} else {
			meson_venc_power_off(ctx->venc);
			recover_ret = meson_venc_hw_prepare(ctx);
		}
		if (recover_ret)
			dev_err(ctx->venc->dev,
				"failed to recover encoder after job error: %d\n",
				recover_ret);
		vb2_set_plane_payload(&dst->vb2_buf, 0, 0);
		v4l2_m2m_buf_done(src, VB2_BUF_STATE_ERROR);
		v4l2_m2m_buf_done(dst, VB2_BUF_STATE_ERROR);
	} else {
		vb2_set_plane_payload(&dst->vb2_buf, 0, payload);
		dst->flags &= ~(V4L2_BUF_FLAG_KEYFRAME |
				V4L2_BUF_FLAG_PFRAME | V4L2_BUF_FLAG_BFRAME);
		dst->flags |= keyframe ? V4L2_BUF_FLAG_KEYFRAME :
			      V4L2_BUF_FLAG_PFRAME;
		v4l2_m2m_buf_done(src, VB2_BUF_STATE_DONE);
		v4l2_m2m_buf_done(dst, VB2_BUF_STATE_DONE);
	}
	v4l2_m2m_job_finish(ctx->venc->m2m_dev, ctx->fh.m2m_ctx);
}

static void meson_venc_job_abort(void *priv)
{
	struct meson_venc_ctx *ctx = priv;

	WRITE_ONCE(ctx->aborting, true);
	complete(&ctx->venc->irq_done);
	complete(&ctx->venc->wave_done);
}

static const struct v4l2_m2m_ops meson_venc_m2m_ops = {
	.device_run = meson_venc_device_run,
	.job_abort = meson_venc_job_abort,
};

static int meson_venc_open(struct file *file)
{
	struct meson_venc_dev *venc = video_drvdata(file);
	struct meson_venc_ctx *ctx;
	int ret;

	ctx = kzalloc(sizeof(*ctx), GFP_KERNEL);
	if (!ctx)
		return -ENOMEM;

	ctx->venc = venc;
	mutex_init(&ctx->q_lock);
	ctx->frame_rate = MESON_VENC_DEFAULT_FPS;
	meson_venc_set_default_formats(ctx);

	v4l2_fh_init(&ctx->fh, video_devdata(file));
	file->private_data = &ctx->fh;
	ret = meson_venc_ctrls_init(ctx);
	if (ret) {
		v4l2_ctrl_handler_free(&ctx->ctrl_handler);
		v4l2_fh_exit(&ctx->fh);
		mutex_destroy(&ctx->q_lock);
		kfree(ctx);
		return ret;
	}

	ctx->fh.m2m_ctx = v4l2_m2m_ctx_init(venc->m2m_dev, ctx,
					    meson_venc_queue_init);
	if (IS_ERR(ctx->fh.m2m_ctx)) {
		ret = PTR_ERR(ctx->fh.m2m_ctx);
		v4l2_ctrl_handler_free(&ctx->ctrl_handler);
		v4l2_fh_exit(&ctx->fh);
		mutex_destroy(&ctx->q_lock);
		kfree(ctx);
		return ret;
	}

	v4l2_fh_add(&ctx->fh);
	return 0;
}

static int meson_venc_release(struct file *file)
{
	struct meson_venc_ctx *ctx = fh_to_ctx(file->private_data);

	v4l2_fh_del(&ctx->fh);
	v4l2_m2m_ctx_release(ctx->fh.m2m_ctx);
	v4l2_ctrl_handler_free(&ctx->ctrl_handler);
	v4l2_fh_exit(&ctx->fh);
	mutex_destroy(&ctx->q_lock);
	kfree(ctx);

	return 0;
}

static const struct v4l2_file_operations meson_venc_fops = {
	.owner = THIS_MODULE,
	.open = meson_venc_open,
	.release = meson_venc_release,
	.poll = v4l2_m2m_fop_poll,
	.unlocked_ioctl = video_ioctl2,
	.mmap = v4l2_m2m_fop_mmap,
};

static const struct video_device meson_venc_videodev = {
	.name = MESON_VENC_NAME,
	.vfl_dir = VFL_DIR_M2M,
	.fops = &meson_venc_fops,
	.ioctl_ops = &meson_venc_ioctl_ops,
	.minor = -1,
	.release = video_device_release_empty,
	.device_caps = V4L2_CAP_VIDEO_M2M_MPLANE | V4L2_CAP_STREAMING,
};

static int meson_venc_get_dt_resources(struct platform_device *pdev,
				       struct meson_venc_dev *venc)
{
	struct device *dev = &pdev->dev;
	struct meson_codec_child_data *core = &venc->core_data;
	struct resource *res;

	res = platform_get_resource_byname(pdev, IORESOURCE_MEM, "dos");
	if (!res)
		return dev_err_probe(dev, -EINVAL,
				     "missing DOS register resource\n");
	if (res->start != MESON8B_HCODEC_BASE ||
	    resource_size(res) != MESON8B_HCODEC_SIZE)
		return dev_err_probe(dev, -EINVAL,
				     "invalid Meson8b DOS range %pr\n", res);

	core->dos_base = devm_ioremap_resource(dev, res);
	if (IS_ERR(core->dos_base))
		return PTR_ERR(core->dos_base);

	core->regmap_ao =
		syscon_regmap_lookup_by_phandle(dev->of_node,
						"amlogic,ao-sysctrl");
	if (IS_ERR(core->regmap_ao))
		return dev_err_probe(dev, PTR_ERR(core->regmap_ao),
				     "failed to get AO sysctrl\n");

	venc->regmap_hhi =
		syscon_regmap_lookup_by_phandle(dev->of_node,
						"amlogic,hhi-sysctrl");
	if (IS_ERR(venc->regmap_hhi))
		return dev_err_probe(dev, PTR_ERR(venc->regmap_hhi),
				     "failed to get HHI sysctrl\n");

	core->canvas = meson_canvas_get(dev);
	if (IS_ERR(core->canvas))
		return dev_err_probe(dev, PTR_ERR(core->canvas),
				     "failed to get Canvas provider\n");

	core->dos_clk = devm_clk_get(dev, "dos");
	if (IS_ERR(core->dos_clk))
		return dev_err_probe(dev, PTR_ERR(core->dos_clk),
				     "failed to get DOS clock\n");

	core->hcodec_clk = devm_clk_get(dev, "hcodec");
	if (IS_ERR(core->hcodec_clk))
		return dev_err_probe(dev, PTR_ERR(core->hcodec_clk),
				     "failed to get HCODEC clock\n");

	core->irq = platform_get_irq_byname(pdev, "venc");
	if (core->irq < 0)
		return core->irq;

	core->hw_lock = &venc->hw_lock;
	core->dma_dev = dev;
	core->revision = MESON_CODEC_REVISION_MESON8B;
	venc->core = core;
	venc->variant = device_get_match_data(dev);

	return dma_set_mask_and_coherent(dev, DMA_BIT_MASK(32));
}

static int meson_venc_probe(struct platform_device *pdev)
{
	const struct meson_codec_child_data *core = dev_get_platdata(&pdev->dev);
	const struct meson_venc_variant *variant;
	struct meson_venc_dev *venc;
	int ret;

	venc = devm_kzalloc(&pdev->dev, sizeof(*venc), GFP_KERNEL);
	if (!venc)
		return -ENOMEM;

	venc->dev = &pdev->dev;
	mutex_init(&venc->hw_lock);
	mutex_init(&venc->dev_lock);
	init_completion(&venc->irq_done);
	init_completion(&venc->wave_done);

	if (pdev->dev.of_node) {
		ret = meson_venc_get_dt_resources(pdev, venc);
		if (ret)
			goto err_mutex;
		core = venc->core;
		variant = venc->variant;
	} else {
		if (!core || !core->dos_base || !core->regmap_ao ||
		    !core->canvas || !core->dos_clk || !core->hcodec_clk ||
		    !core->hw_lock || !core->dma_dev || core->irq < 0) {
			ret = -EINVAL;
			dev_err(&pdev->dev, "incomplete DOS parent resources\n");
			goto err_mutex;
		}

		variant = meson_venc_variant_from_revision(core->revision);
		if (!variant) {
			ret = -ENODEV;
			dev_err(&pdev->dev, "unsupported HCODEC revision %u\n",
				core->revision);
			goto err_mutex;
		}
		if (variant->direct_hhi_clock && !core->regmap_hhi) {
			ret = -EINVAL;
			goto err_mutex;
		}
		venc->regmap_hhi = core->regmap_hhi;
		venc->core = core;
		venc->variant = variant;
	}

	if (!variant) {
		ret = -ENODEV;
		goto err_mutex;
	}

	ret = devm_request_irq(&pdev->dev, core->irq, meson_venc_irq, 0,
			       dev_name(&pdev->dev), venc);
	if (ret)
		goto err_mutex;

	if (core->wave_base) {
		ret = devm_request_irq(&pdev->dev, core->wave_irq,
				       meson_wave_irq, 0, "meson-wave420l", venc);
		if (ret)
			goto err_mutex;
	}

	ret = v4l2_device_register(&pdev->dev, &venc->v4l2_dev);
	if (ret)
		goto err_mutex;

	venc->mdev.dev = &pdev->dev;
	strscpy(venc->mdev.model, "Amlogic Meson Video Encoder",
		sizeof(venc->mdev.model));
	strscpy(venc->mdev.bus_info, "platform:meson-venc",
		sizeof(venc->mdev.bus_info));
	media_device_init(&venc->mdev);
	venc->v4l2_dev.mdev = &venc->mdev;

	venc->m2m_dev = v4l2_m2m_init(&meson_venc_m2m_ops);
	if (IS_ERR(venc->m2m_dev)) {
		ret = PTR_ERR(venc->m2m_dev);
		goto err_media;
	}

	venc->vdev = meson_venc_videodev;
	venc->vdev.v4l2_dev = &venc->v4l2_dev;
	venc->vdev.lock = &venc->dev_lock;
	venc->vdev.dev_parent = &pdev->dev;
	venc->vdev.entity.function = MEDIA_ENT_F_PROC_VIDEO_ENCODER;
	video_set_drvdata(&venc->vdev, venc);

	ret = video_register_device(&venc->vdev, VFL_TYPE_VIDEO, -1);
	if (ret)
		goto err_m2m;

	ret = v4l2_m2m_register_media_controller(venc->m2m_dev, &venc->vdev,
						 MEDIA_ENT_F_PROC_VIDEO_ENCODER);
	if (ret)
		goto err_video;

	ret = media_device_register(&venc->mdev);
	if (ret)
		goto err_m2m_mc;

	platform_set_drvdata(pdev, venc);
	dev_info(&pdev->dev,
		 "registered %s with %s H.264%s backend and IRQ %d\n",
		 video_device_node_name(&venc->vdev), variant->name,
		 core->wave_base ? "/HEVC" : "", core->irq);

	return 0;

err_m2m_mc:
	v4l2_m2m_unregister_media_controller(venc->m2m_dev);
err_video:
	video_unregister_device(&venc->vdev);
err_m2m:
	v4l2_m2m_release(venc->m2m_dev);
err_media:
	media_device_cleanup(&venc->mdev);
	v4l2_device_unregister(&venc->v4l2_dev);
err_mutex:
	mutex_destroy(&venc->dev_lock);
	mutex_destroy(&venc->hw_lock);
	return ret;
}

static void meson_venc_remove(struct platform_device *pdev)
{
	struct meson_venc_dev *venc = platform_get_drvdata(pdev);

	media_device_unregister(&venc->mdev);
	v4l2_m2m_unregister_media_controller(venc->m2m_dev);
	media_device_cleanup(&venc->mdev);
	video_unregister_device(&venc->vdev);
	v4l2_m2m_release(venc->m2m_dev);
	v4l2_device_unregister(&venc->v4l2_dev);
	mutex_destroy(&venc->dev_lock);
	mutex_destroy(&venc->hw_lock);
}

static const struct of_device_id meson_venc_of_match[] = {
	{
		.compatible = "amlogic,meson8b-hcodec",
		.data = &meson_venc_meson8b_variant,
	},
	{ /* sentinel */ }
};
MODULE_DEVICE_TABLE(of, meson_venc_of_match);

static struct platform_driver meson_venc_driver = {
	.probe = meson_venc_probe,
	.remove_new = meson_venc_remove,
	.driver = {
		.name = MESON_VENC_NAME,
		.of_match_table = meson_venc_of_match,
	},
};
module_platform_driver(meson_venc_driver);

MODULE_DESCRIPTION("Amlogic Meson V4L2 M2M H.264/HEVC encoder");
MODULE_AUTHOR("Meson Codec contributors");
MODULE_LICENSE("GPL");
MODULE_FIRMWARE("meson/venc/gxl_h264.bin");
MODULE_FIRMWARE("meson/venc/meson8b_h264.bin");
MODULE_FIRMWARE("meson/venc/gxm_hevc.bin");
MODULE_ALIAS("platform:" MESON_VENC_NAME);
MODULE_IMPORT_NS(DMA_BUF);
