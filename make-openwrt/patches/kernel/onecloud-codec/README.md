# Armbian OneCloud integration

Apply the normal Linux 6.12 series first. Armbian's board patch creates
`meson8b-onecloud.dts`; apply the patch in this directory after that board
patch to enable the common HCODEC node.

The board patch is `patch/kernel/archive/meson-6.12/onecloud-0001-add-dts.patch`
in Armbian build at `82a0c923f91f75211cade3ee703fc06372c840e5`.
