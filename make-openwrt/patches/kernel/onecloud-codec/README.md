# Armbian OneCloud integration

Apply the normal Linux 6.12 series after Armbian's board patch creates
`meson8b-onecloud.dts`, then apply the patches in this directory in order.
The final device tree uses a single DOS parent for VDEC1 and HCODEC.

The board patch is `patch/kernel/archive/meson-6.12/onecloud-0001-add-dts.patch`
in Armbian build at `82a0c923f91f75211cade3ee703fc06372c840e5`.
