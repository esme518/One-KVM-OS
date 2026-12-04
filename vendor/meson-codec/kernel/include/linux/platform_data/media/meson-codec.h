/* SPDX-License-Identifier: GPL-2.0-only */
/*
 * Shared resources for Meson DOS codec child devices.
 *
 * The device described by the vdec DT node remains the sole owner of the
 * DOS register range. Child drivers receive borrowed references through
 * this platform data and must not remap or release them.
 */

#ifndef _PLATFORM_DATA_MEDIA_MESON_CODEC_H
#define _PLATFORM_DATA_MEDIA_MESON_CODEC_H

#include <linux/compiler_types.h>

struct clk;
struct device;
struct meson_canvas;
struct mutex;
struct regmap;
struct reset_control;

enum meson_codec_revision {
	MESON_CODEC_REVISION_GXBB,
	MESON_CODEC_REVISION_GXL,
	MESON_CODEC_REVISION_GXLX,
	MESON_CODEC_REVISION_GXM,
	MESON_CODEC_REVISION_MESON8B,
};

/**
 * struct meson_codec_child_data - resources borrowed from the DOS parent
 * @dos_base: parent-owned mapping of the DOS register range
 * @regmap_ao: parent-owned always-on bus regmap
 * @regmap_hhi: optional Meson8b clock control regmap
 * @canvas: parent-owned Canvas provider reference
 * @dos_clk: parent-owned DOS bus clock
 * @hcodec_clk: parent-owned HCODEC clock
 * @hw_lock: serializes HCODEC streams and, on GX, VDEC streams
 * @dos_reg_lock: optional Meson8b mutex for shared DOS register updates
 * @dma_dev: parent device used for DMA allocations and vb2 buffers
 * @revision: SoC generation used to select the HCODEC backend
 * @irq: HCODEC mailbox interrupt
 * @wave_base: optional GXM WAVE420L mapping
 * @wave_cclk: optional WAVE core clock
 * @wave_bclk: optional WAVE bus clock
 * @wave_reset: optional DOS APB reset
 * @wave_irq: optional WAVE interrupt
 */
struct meson_codec_child_data {
	void __iomem *dos_base;
	struct regmap *regmap_ao;
	struct regmap *regmap_hhi;
	struct meson_canvas *canvas;
	struct clk *dos_clk;
	struct clk *hcodec_clk;
	struct mutex *hw_lock;
	struct mutex *dos_reg_lock;
	struct device *dma_dev;
	enum meson_codec_revision revision;
	int irq;
	void __iomem *wave_base;
	struct clk *wave_cclk;
	struct clk *wave_bclk;
	struct reset_control *wave_reset;
	int wave_irq;
};

#endif
