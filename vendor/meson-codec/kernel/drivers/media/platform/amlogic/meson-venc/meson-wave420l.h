/* SPDX-License-Identifier: GPL-2.0-only */
/*
 * GXM WAVE420L encoder protocol. DOS resources and the hardware mutex are
 * owned by the decoder parent; DMA memory belongs to the streaming context.
 */
#ifndef MESON_WAVE420L_H
#define MESON_WAVE420L_H

#include <linux/reset.h>
#include "meson-wave420l-regs.h"

#define WAVE_CODE_SIZE SZ_512K
#define WAVE_WORK_SIZE SZ_128K
#define WAVE_TEMP_SIZE (10 * SZ_1M)
#define WAVE_STREAM_SIZE (11 * SZ_1M)
#define WAVE_MAX_REFS 4
#define WAVE_TIMEOUT_US 5000000
/* Vendor GXM level 6: fixed PLL / 3, nominally 667 MHz. */
#define WAVE_CLOCK_RATE 667000000UL
#define WAVE_INIT 0x0001
#define WAVE_SET_PARAM 0x0002
#define WAVE_FINI 0x0004
#define WAVE_ENCODE 0x0008
#define WAVE_SET_FB 0x0010
#define WAVE_VERSION 0x0100
#define WAVE_CREATE 0x4000
#define DOS_SW_RESET4 0xfcdc
#define DOS_MEM_PD_WAVE420L 0xfce4
#define DOS_WAVE420L_CNTL_STAT 0xfce8

struct meson_wave_buf {
	void *cpu;
	dma_addr_t dma;
	size_t size;
};

struct meson_wave_ctx {
	struct meson_wave_buf code, work, temp, stream;
	struct meson_wave_buf refs[WAVE_MAX_REFS];
	struct meson_wave_buf ltable, ctable, mv, subsample;
	u32 refs_count;
	u32 fps, gop;
	bool instance;
};

static u32 wave_read(struct meson_venc_dev *venc, u32 reg)
{
	return readl(venc->core->wave_base + reg);
}

static void wave_write(struct meson_venc_dev *venc, u32 reg, u32 value)
{
	writel(value, venc->core->wave_base + reg);
}

static irqreturn_t meson_wave_irq(int irq, void *data)
{
	struct meson_venc_dev *venc = data;
	u32 reason;

	if (!READ_ONCE(venc->wave_powered))
		return IRQ_NONE;
	if (!wave_read(venc, W4_VPU_VPU_INT_STS))
		return IRQ_NONE;
	reason = wave_read(venc, W4_VPU_VINT_REASON);
	wave_write(venc, W4_VPU_VINT_REASON_CLR, reason);
	wave_write(venc, W4_VPU_VINT_CLEAR, 1);
	WRITE_ONCE(venc->wave_irq_status, reason);
	complete(&venc->wave_done);
	return IRQ_HANDLED;
}

static int wave_command(struct meson_venc_ctx *ctx, u32 command, bool boot)
{
	struct meson_venc_dev *venc = ctx->venc;
	unsigned long done;
	u32 busy;
	int ret;

	reinit_completion(&venc->wave_done);
	WRITE_ONCE(venc->wave_irq_status, 0);
	wave_write(venc, W4_RET_SUCCESS, 0);
	wave_write(venc, W4_RET_FAIL_REASON, 0);
	wave_write(venc, W4_CORE_INDEX, 0);
	wave_write(venc, W4_INST_INDEX, boot ? 0 : BIT(16));
	wave_write(venc, W4_VPU_BUSY_STATUS, 1);
	dma_wmb();
	wave_write(venc, W4_COMMAND, command);
	wave_write(venc, W4_VPU_HOST_INT_REQ, 1);
	if (boot)
		wave_write(venc, W4_VPU_REMAP_CORE_START, 1);

	if (command == WAVE_VERSION) {
		ret = readl_poll_timeout(venc->core->wave_base +
					W4_VPU_BUSY_STATUS, busy, !busy,
					100, WAVE_TIMEOUT_US);
	} else {
		done = wait_for_completion_timeout(&venc->wave_done,
						  msecs_to_jiffies(5000));
		ret = done ? 0 : -ETIMEDOUT;
	}
	if (READ_ONCE(ctx->aborting))
		return -ECANCELED;
	if (!ret && !wave_read(venc, W4_RET_SUCCESS))
		ret = -EIO;
	if (ret)
		dev_err(venc->dev,
			"WAVE command %#x failed %d: busy %#x IRQ %#x reason %#x PC %#x\n",
			command, ret, wave_read(venc, W4_VPU_BUSY_STATUS),
			READ_ONCE(venc->wave_irq_status),
			wave_read(venc, W4_RET_FAIL_REASON),
			wave_read(venc, W4_VCPU_CUR_PC));
	return ret;
}

static int wave_alloc(struct meson_venc_ctx *ctx, struct meson_wave_buf *b,
		      size_t size)
{
	b->size = PAGE_ALIGN(size);
	b->cpu = dma_alloc_coherent(ctx->venc->core->dma_dev, b->size,
				   &b->dma, GFP_KERNEL);
	if (!b->cpu)
		return -ENOMEM;
	if (upper_32_bits(b->dma + b->size - 1))
		return -ERANGE;
	memset(b->cpu, 0, b->size);
	return 0;
}

static void wave_free(struct meson_venc_ctx *ctx, struct meson_wave_buf *b)
{
	if (b->cpu)
		dma_free_coherent(ctx->venc->core->dma_dev, b->size,
				  b->cpu, b->dma);
	memset(b, 0, sizeof(*b));
}

static void meson_wave_power_off(struct meson_venc_dev *venc)
{
	if (!READ_ONCE(venc->wave_powered))
		return;
	wave_write(venc, W4_VPU_VINT_ENABLE, 0);
	/* Stop every DMA master before releasing coherent buffers. */
	writel(GENMASK(10, 8), venc->core->dos_base + DOS_SW_RESET4);
	writel(0, venc->core->dos_base + DOS_SW_RESET4);
	regmap_update_bits(venc->core->regmap_ao, 0xec, GENMASK(13, 12),
			   GENMASK(13, 12));
	writel(~0U, venc->core->dos_base + DOS_MEM_PD_WAVE420L);
	WRITE_ONCE(venc->wave_powered, false);
	synchronize_irq(venc->core->wave_irq);
	clk_disable_unprepare(venc->core->wave_bclk);
	clk_disable_unprepare(venc->core->wave_cclk);
	regmap_update_bits(venc->core->regmap_ao, 0xe8, GENMASK(25, 24),
			   GENMASK(25, 24));
	clk_disable_unprepare(venc->core->dos_clk);
}

static void meson_wave_release(struct meson_venc_ctx *ctx)
{
	struct meson_wave_ctx *w = ctx->wave;
	int i;

	if (!w)
		return;
	if (w->instance && !READ_ONCE(ctx->aborting))
		wave_command(ctx, WAVE_FINI, false);
	meson_wave_power_off(ctx->venc);
	for (i = 0; i < WAVE_MAX_REFS; i++)
		wave_free(ctx, &w->refs[i]);
	wave_free(ctx, &w->ltable);
	wave_free(ctx, &w->ctable);
	wave_free(ctx, &w->mv);
	wave_free(ctx, &w->subsample);
	wave_free(ctx, &w->stream);
	wave_free(ctx, &w->temp);
	wave_free(ctx, &w->work);
	wave_free(ctx, &w->code);
	kfree(w);
	ctx->wave = NULL;
}

static int meson_wave_power_on(struct meson_venc_dev *venc)
{
	int ret;

	ret = clk_prepare_enable(venc->core->dos_clk);
	if (ret)
		return ret;
	ret = clk_set_rate(venc->core->wave_cclk, WAVE_CLOCK_RATE);
	if (ret)
		goto dos;
	ret = clk_set_rate(venc->core->wave_bclk, WAVE_CLOCK_RATE);
	if (ret)
		goto dos;
	ret = regmap_update_bits(venc->core->regmap_ao, 0xe8,
				 GENMASK(25, 24), 0);
	if (ret)
		goto dos;
	udelay(10);
	writel(GENMASK(10, 8), venc->core->dos_base + DOS_SW_RESET4);
	writel(0, venc->core->dos_base + DOS_SW_RESET4);
	ret = reset_control_reset(venc->core->wave_reset);
	if (ret)
		goto sleep;
	ret = clk_prepare_enable(venc->core->wave_cclk);
	if (ret)
		goto sleep;
	ret = clk_prepare_enable(venc->core->wave_bclk);
	if (ret)
		goto cclk;
	writel(1, venc->core->dos_base + DOS_WAVE420L_CNTL_STAT);
	writel(0, venc->core->dos_base + DOS_MEM_PD_WAVE420L);
	ret = regmap_update_bits(venc->core->regmap_ao, 0xec,
				 GENMASK(13, 12), 0);
	if (ret)
		goto bclk;
	udelay(10);
	WRITE_ONCE(venc->wave_powered, true);
	dev_info(venc->dev, "WAVE420L product %#x, clocks %lu/%lu Hz\n",
		 wave_read(venc, W4_PRODUCT_NUMBER),
		 clk_get_rate(venc->core->wave_cclk),
		 clk_get_rate(venc->core->wave_bclk));
	return 0;
bclk:
	writel(~0U, venc->core->dos_base + DOS_MEM_PD_WAVE420L);
	clk_disable_unprepare(venc->core->wave_bclk);
cclk:
	clk_disable_unprepare(venc->core->wave_cclk);
sleep:
	regmap_update_bits(venc->core->regmap_ao, 0xe8, GENMASK(25, 24),
			   GENMASK(25, 24));
dos:
	clk_disable_unprepare(venc->core->dos_clk);
	return ret;
}

static void wave_work(struct meson_venc_ctx *ctx)
{
	struct meson_venc_dev *v = ctx->venc;
	struct meson_wave_ctx *w = ctx->wave;

	wave_write(v, W4_ADDR_WORK_BASE, w->work.dma);
	wave_write(v, W4_WORK_SIZE, w->work.size);
	wave_write(v, W4_WORK_PARAM, 0);
	wave_write(v, W4_ADDR_TEMP_BASE, w->temp.dma);
	wave_write(v, W4_TEMP_SIZE, w->temp.size);
	wave_write(v, W4_TEMP_PARAM, 15);
}

static void wave_stream(struct meson_venc_ctx *ctx)
{
	struct meson_venc_dev *v = ctx->venc;
	struct meson_wave_ctx *w = ctx->wave;

	wave_work(ctx);
	wave_write(v, W4_BS_START_ADDR, w->stream.dma);
	wave_write(v, W4_BS_SIZE, w->stream.size - SZ_32K);
	wave_write(v, W4_BS_PARAM, 15);
	wave_write(v, W4_BS_OPTION, 0);
	wave_write(v, W4_BS_RD_PTR, w->stream.dma);
	wave_write(v, W4_BS_WR_PTR, w->stream.dma);
	wave_write(v, W4_ADDR_SEC_AXI, 0);
	wave_write(v, W4_SEC_AXI_SIZE, 0);
	wave_write(v, W4_USE_SEC_AXI, 0);
}

static int wave_boot(struct meson_venc_ctx *ctx)
{
	const struct firmware *fw;
	struct meson_venc_dev *v = ctx->venc;
	struct meson_wave_ctx *w = ctx->wave;
	u32 val, reg;
	int ret;

	ret = request_firmware(&fw, "meson/venc/gxm_hevc.bin", v->dev);
	if (ret)
		return ret;
	if (!fw->size || fw->size > w->code.size) {
		release_firmware(fw);
		return -EINVAL;
	}
	memcpy(w->code.cpu, fw->data, fw->size);
	release_firmware(fw);
	wave_write(v, W4_PO_CONF, 0);
	wave_write(v, W4_VPU_RESET_REQ, 0x7ffffff);
	ret = readl_poll_timeout(v->core->wave_base + W4_VPU_RESET_STATUS,
				 val, !val, 100, WAVE_TIMEOUT_US);
	wave_write(v, W4_VPU_RESET_REQ, 0);
	if (ret)
		return ret;
	for (reg = 0x100; reg < 0x200; reg += 4)
		wave_write(v, reg, 0);
	wave_write(v, W4_VPU_REMAP_CTRL,
		   BIT(31) | BIT(11) | (w->code.size >> 12));
	wave_write(v, W4_VPU_REMAP_VADDR, 0);
	wave_write(v, W4_VPU_REMAP_PADDR, w->code.dma);
	wave_write(v, W4_ADDR_CODE_BASE, w->code.dma);
	wave_write(v, W4_CODE_SIZE, w->code.size);
	wave_write(v, W4_CODE_PARAM, 0);
	wave_write(v, W4_COMMAND_OPTION, 0);
	wave_write(v, W4_TIMEOUT_CNT, 2500);
	wave_write(v, W4_HW_OPTION, 0);
	wave_write(v, W4_VPU_VINT_ENABLE, 0xfffff6ff);
	ret = wave_command(ctx, WAVE_INIT, true);
	if (ret)
		return ret;
	ret = wave_command(ctx, WAVE_VERSION, false);
	if (ret)
		return ret;
	dev_info(v->dev, "WAVE firmware product %#x version %#x\n",
		 wave_read(v, W4_RET_PRODUCT_NAME),
		 wave_read(v, W4_RET_PRODUCT_VERSION));
	wave_work(ctx);
	ret = wave_command(ctx, WAVE_CREATE, false);
	if (!ret)
		w->instance = true;
	return ret;
}

static int wave_sequence(struct meson_venc_ctx *ctx)
{
	struct meson_venc_dev *v = ctx->venc;
	struct meson_wave_ctx *w = ctx->wave;
	struct meson_venc_q_data *out = &ctx->q_data[MESON_VENC_QUEUE_OUTPUT];
	u32 reg;
	int ret;

	wave_stream(ctx);
	for (reg = 0x15c; reg < 0x200; reg += 4)
		wave_write(v, reg, 0);
	wave_write(v, W4_CMD_ENC_SET_PARAM_OPTION, 0);
	wave_write(v, W4_CMD_ENC_SET_PARAM_ENABLE, ~0U);
	wave_write(v, W4_CMD_ENC_SEQ_SRC_SIZE,
		   ALIGN(out->height, 8) << 16 | out->width);
	wave_write(v, W4_CMD_ENC_SEQ_PARAM, 0x20001);
	/* Preset 2: low-delay IPPP, no reordering. */
	wave_write(v, W4_CMD_ENC_SEQ_GOP_PARAM, 2);
	wave_write(v, W4_CMD_ENC_SEQ_INTRA_PARAM,
		   (w->gop << 16) | (ctx->stream_qp << 3) | 2);
	wave_write(v, W4_CMD_ENC_SEQ_CONF_WIN_TOP_BOT,
		   (ALIGN(out->height, 8) - out->height) << 16);
	wave_write(v, W4_CMD_ENC_SEQ_FRAME_RATE, w->fps);
	wave_write(v, W4_CMD_ENC_PARAM, 0x080104b0);
	/* Fixed QP: disable frame/CTU rate control regardless of client bitrate. */
	wave_write(v, W4_CMD_ENC_RC_PARAM, 0);
	wave_write(v, W4_CMD_ENC_RC_MIN_MAX_QP, 0x0000acc8);
	wave_write(v, W4_CMD_ENC_RC_BIT_RATIO_LAYER_0_3, 0x01010101);
	wave_write(v, W4_CMD_ENC_RC_BIT_RATIO_LAYER_4_7, 0x01010101);
	wave_write(v, W4_CMD_ENC_NR_PARAM, 8);
	wave_write(v, W4_CMD_ENC_NR_WEIGHT, 0x08421ce7);
	wave_write(v, W4_CMD_ENC_RC_TRANS_RATE, 0);
	wave_write(v, W4_CMD_ENC_RC_TARGET_RATE, 0);
	ret = wave_command(ctx, WAVE_SET_PARAM, false);
	if (ret)
		return ret;
	w->refs_count = wave_read(v, W4_RET_ENC_MIN_FB_NUM);
	if (!w->refs_count || w->refs_count > WAVE_MAX_REFS)
		return -EINVAL;
	dev_info(v->dev, "WAVE sequence %ux%u, %u reference buffers\n",
		 out->width, out->height, w->refs_count);
	return 0;
}

static int wave_reference_buffers(struct meson_venc_ctx *ctx)
{
	struct meson_venc_dev *v = ctx->venc;
	struct meson_wave_ctx *w = ctx->wave;
	struct meson_venc_q_data *out = &ctx->q_data[MESON_VENC_QUEUE_OUTPUT];
	u32 width = ALIGN(out->width, 32), height = ALIGN(out->height, 8);
	u32 ystride = ALIGN(width * 4, 32);
	u32 cstride = ALIGN(ALIGN(width / 2, 16) * 4, 32);
	u32 ysize = ystride * height / 4, csize = cstride * height / 4;
	u32 ly = ALIGN(ALIGN(width, 256) * ALIGN(height, 16) / 32, 16);
	u32 lc = ALIGN(ALIGN(width / 2, 256) * ALIGN(height, 16) / 32, 16);
	u32 mv = ALIGN(ALIGN(width, 64) * ALIGN(height, 64) / 16 + 64, 16);
	u32 sub = ALIGN(ALIGN(width / 4, 16) * ALIGN(height / 4, 8), 16);
	u32 i;
	int ret;

	for (i = 0; i < w->refs_count; i++) {
		ret = wave_alloc(ctx, &w->refs[i], ysize + csize + PAGE_SIZE);
		if (ret)
			return ret;
	}
	ret = wave_alloc(ctx, &w->ltable, ly * w->refs_count + PAGE_SIZE);
	if (ret)
		return ret;
	ret = wave_alloc(ctx, &w->ctable, lc * w->refs_count + PAGE_SIZE);
	if (ret)
		return ret;
	ret = wave_alloc(ctx, &w->mv, mv * w->refs_count + PAGE_SIZE);
	if (ret)
		return ret;
	ret = wave_alloc(ctx, &w->subsample, sub * w->refs_count + PAGE_SIZE);
	if (ret)
		return ret;
	wave_work(ctx);
	wave_write(v, W4_FBC_STRIDE, ystride << 16 | cstride);
	wave_write(v, W4_COMMON_PIC_INFO, width);
	wave_write(v, W4_PIC_SIZE, width << 16 | height);
	wave_write(v, W4_SFB_OPTION, (0xc << 20) | (15 << 16) | BIT(4) | BIT(3));
	wave_write(v, W4_SET_FB_NUM, w->refs_count - 1);
	for (i = 0; i < w->refs_count; i++) {
		wave_write(v, W4_ADDR_LUMA_BASE0 + i * 16, w->refs[i].dma);
		wave_write(v, W4_ADDR_CB_BASE0 + i * 16, w->refs[i].dma + ysize);
		wave_write(v, W4_ADDR_FBC_Y_OFFSET0 + i * 16, w->ltable.dma + ly * i);
		wave_write(v, W4_ADDR_FBC_C_OFFSET0 + i * 16, w->ctable.dma + lc * i);
		wave_write(v, W4_ADDR_MV_COL0 + i * 4, w->mv.dma + mv * i);
	}
	wave_write(v, W4_ADDR_SUB_SAMPLED_FB_BASE, w->subsample.dma);
	wave_write(v, W4_SUB_SAMPLED_ONE_FB_SIZE, sub);
	return wave_command(ctx, WAVE_SET_FB, false);
}

static int meson_wave_prepare(struct meson_venc_ctx *ctx)
{
	struct meson_wave_ctx *w;
	int ret;

	w = kzalloc(sizeof(*w), GFP_KERNEL);
	if (!w)
		return -ENOMEM;
	ctx->wave = w;
	w->fps = READ_ONCE(ctx->frame_rate);
	w->gop = READ_ONCE(ctx->gop_size);
	ret = wave_alloc(ctx, &w->code, WAVE_CODE_SIZE);
	if (ret)
		goto fail;
	ret = wave_alloc(ctx, &w->work, WAVE_WORK_SIZE);
	if (ret)
		goto fail;
	ret = wave_alloc(ctx, &w->temp, WAVE_TEMP_SIZE);
	if (ret)
		goto fail;
	ret = wave_alloc(ctx, &w->stream, WAVE_STREAM_SIZE);
	if (ret)
		goto fail;
	ret = meson_wave_power_on(ctx->venc);
	if (ret)
		goto fail;
	ret = wave_boot(ctx);
	if (ret)
		goto fail;
	ret = wave_sequence(ctx);
	if (ret)
		goto fail;
	ret = wave_reference_buffers(ctx);
	if (ret)
		goto fail;
	return 0;
fail:
	/* Failed commands may leave the CPU busy; reset before freeing DMA. */
	w->instance = false;
	meson_wave_release(ctx);
	return ret;
}

static int meson_wave_reconfigure(struct meson_venc_ctx *ctx, bool *keyframe)
{
	struct meson_wave_ctx *w = ctx->wave;

	if (w && w->fps == READ_ONCE(ctx->frame_rate) &&
	    w->gop == READ_ONCE(ctx->gop_size))
		return 0;
	/* Apply sequence changes at an IDR boundary, including fresh headers. */
	meson_wave_release(ctx);
	*keyframe = true;
	return meson_wave_prepare(ctx);
}

static int wave_copy_output(struct meson_venc_ctx *ctx,
			    struct vb2_v4l2_buffer *dst, size_t offset,
			    size_t *bytes)
{
	struct meson_wave_ctx *w = ctx->wave;
	struct dma_buf *dbuf = dst->vb2_buf.planes[0].dbuf;
	u32 n = wave_read(ctx->venc, W4_RET_ENC_PIC_BYTE);
	void *ptr;
	int ret;

	if (!n || n > w->stream.size - SZ_32K ||
	    offset > vb2_plane_size(&dst->vb2_buf, 0) ||
	    n > vb2_plane_size(&dst->vb2_buf, 0) - offset)
		return -EOVERFLOW;
	if (dbuf) {
		ret = dma_buf_begin_cpu_access(dbuf, DMA_BIDIRECTIONAL);
		if (ret)
			return ret;
	}
	ptr = vb2_plane_vaddr(&dst->vb2_buf, 0);
	if (ptr) {
		dma_rmb();
		memcpy(ptr + offset, w->stream.cpu, n);
	}
	if (dbuf)
		dma_buf_end_cpu_access(dbuf, DMA_BIDIRECTIONAL);
	if (!ptr)
		return -EFAULT;
	*bytes = n;
	return 0;
}

static int meson_wave_encode(struct meson_venc_ctx *ctx,
			     struct vb2_v4l2_buffer *src,
			     struct vb2_v4l2_buffer *dst,
			     bool keyframe, size_t *payload)
{
	struct meson_venc_dev *v = ctx->venc;
	struct meson_venc_q_data *out = &ctx->q_data[MESON_VENC_QUEUE_OUTPUT];
	dma_addr_t dma = vb2_dma_contig_plane_dma_addr(&src->vb2_buf, 0);
	u32 stride = out->plane[0].bytesperline, reg, pic_param;
	size_t headers = 0, bytes;
	int ret;

	if (!ctx->wave)
		return -EIO;
	if (upper_32_bits(dma + out->plane[0].sizeimage - 1))
		return -ERANGE;
	if (keyframe) {
		wave_stream(ctx);
		for (reg = 0x15c; reg < 0x1a8; reg += 4)
			wave_write(v, reg, 0);
		wave_write(v, W4_CMD_ENC_CODE_OPTION, 0x1c);
		ret = wave_command(ctx, WAVE_ENCODE, false);
		if (ret)
			return ret;
		ret = wave_copy_output(ctx, dst, 0, &headers);
		if (ret)
			return ret;
	}
	wave_stream(ctx);
	for (reg = 0x15c; reg < 0x1a8; reg += 4)
		wave_write(v, reg, 0);
	wave_write(v, W4_CMD_ENC_CODE_OPTION, 3);
	pic_param = keyframe ? (3 << 21) | BIT(20) : 0;
	pic_param |= BIT(1) | (ctx->stream_qp << 2) |
		     (ctx->stream_qp << 8) | (ctx->stream_qp << 14);
	wave_write(v, W4_CMD_ENC_PIC_PARAM, pic_param);
	wave_write(v, W4_CMD_ENC_SRC_PIC_IDX, 0);
	wave_write(v, W4_CMD_ENC_SRC_ADDR_Y, dma);
	wave_write(v, W4_CMD_ENC_SRC_ADDR_U, dma + stride * out->height);
	wave_write(v, W4_CMD_ENC_SRC_ADDR_V, dma + stride * out->height);
	wave_write(v, W4_CMD_ENC_SRC_STRIDE, stride << 16 | stride);
	wave_write(v, W4_CMD_ENC_SRC_FORMAT, 2 | (15 << 6));
	ret = wave_command(ctx, WAVE_ENCODE, false);
	if (ret)
		return ret;
	ret = wave_copy_output(ctx, dst, headers, &bytes);
	if (ret)
		return ret;
	*payload = headers + bytes;
	ctx->frame_count++;
	return 0;
}

#endif
