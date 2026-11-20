# Armbian OneCloud integration

Apply the normal Linux 6.12 series first. Armbian's board patch creates
`meson8b-onecloud.dts`; apply the patch in this directory after that board
patch to enable the common HCODEC node.

Validated source used for the DTB build:

- Armbian build commit `82a0c923f91f75211cade3ee703fc06372c840e5`;
- `patch/kernel/archive/meson-6.12/onecloud-0001-add-dts.patch`;
- output `meson8b-onecloud.dtb`, 27,861 bytes, SHA-256
  `704344e3c764a63c8fd33e4356e4ea2fe8b75098a19774f296e7386b5bfc4d09`.

The DTB build proves syntax and phandle/clock resolution only. It has not yet
booted on OneCloud hardware.

A minimal first-device boot set, including a matching kernel, all encoder
module dependencies, firmware and ARM32 test tools, is generated at:

    /root/code/meson-codec-out/artifacts/onecloud-6.12.98-meson-codec.tar.gz

It uses the available Linux 6.12.98 development tree with the Armbian Meson8b
configuration rather than Armbian's exact pinned 6.12.28 source. Use it for a
recoverable serial-console first test; rebuild the patch series through the
normal Armbian pipeline before treating it as a distribution image.
