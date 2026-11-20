#
# Copyright (C) 2008-2015 OpenWrt.org
# Copyright (C) 2016 Luiz Angelo Daros de Luca
#
# This is free software, licensed under the GNU General Public License v2.
# See /LICENSE for more information.
#

# Native source follows the locked One-KVM ARM64 build inputs.
include $(TOPDIR)/rules.mk
include $(TOPDIR)/package/one-kvm-os/native-dependencies.mk

PKG_NAME:=libvpx
PKG_VERSION:=$(ONE_KVM_LIBVPX_VERSION)
PKG_RELEASE:=1
PKG_SOURCE:=$(ONE_KVM_LIBVPX_ARCHIVE)
PKG_SOURCE_URL:=$(ONE_KVM_LIBVPX_URL)?
PKG_HASH:=$(ONE_KVM_LIBVPX_HASH)
PKG_SOURCE_VERSION:=$(ONE_KVM_LIBVPX_COMMIT)
PKG_BUILD_DIR:=$(BUILD_DIR)/$(ONE_KVM_LIBVPX_DIRECTORY)
PKG_LICENSE:=BSD-3-Clause
PKG_LICENSE_FILES:=LICENSE
PKG_INSTALL:=1
PKG_BUILD_PARALLEL:=1

PKG_MAINTAINER:=Luiz Angelo Daros de Luca <luizluca@gmail.com>
PKG_CPE_ID:=cpe:/a:webmproject:libvpx

PKG_ABI_VERSION:=$(subst $(space),.,$(wordlist 1, 2, $(subst .,$(space),$(PKG_VERSION))))

include $(INCLUDE_DIR)/package.mk

define Package/libvpx
  SECTION:=libs
  CATEGORY:=Libraries
  TITLE:=libvpx
  URL:=https://www.webmproject.org/
  DEPENDS:=+libpthread
  ABI_VERSION:=$(PKG_ABI_VERSION)
endef

define Package/libvpx/description
   libvpx is a VP8/VP9 Codec SDK.
endef

CONFIGURE_ARGS = \
	--target=$(if $(filter aarch64,$(ARCH)),arm64-linux-gcc,$(if $(filter x86_64,$(ARCH)),x86_64-linux-gcc,generic-gnu)) \
	--prefix=$(CONFIGURE_PREFIX) \
	--libdir=/usr/lib \
	--enable-static \
	--enable-shared \
	--enable-pic \
	--disable-examples \
	--disable-tools \
	--disable-docs \
	--disable-unit-tests

# Add --enable-small as openwrt gcc flags are overwritten
ifneq ($(findstring -Os,$(TARGET_CFLAGS)),)
CONFIGURE_ARGS += --enable-small
endif

# libvpx expects gcc as linker but uses $LD if provided
# However, OpenWRT defines LD as *-uclibc-ld and not *-gcc
CONFIGURE_VARS := $(filter-out LD=%,$(CONFIGURE_VARS)) LD="$(TARGET_CC)" \
       CROSS=$(TARGET_CROSS)
MAKE_FLAGS := $(filter-out LD=%,$(MAKE_FLAGS)) LD="$(TARGET_CC)"

# OpenWrt's generic AS command invokes GCC for .S files. VPX's x86 .asm
# files use NASM syntax and flags, including -f elf64.
ifeq ($(ARCH),x86_64)
CONFIGURE_VARS += AS=nasm
MAKE_FLAGS += AS=nasm
endif

define Build/InstallDev
	$(INSTALL_DIR) $(1)/usr/include/vpx/
	$(INSTALL_DATA) $(PKG_INSTALL_DIR)/usr/include/vpx/* $(1)/usr/include/vpx/
	$(INSTALL_DIR) $(1)/usr/lib/
	$(CP) $(PKG_INSTALL_DIR)/usr/lib/*.{so*,a} $(1)/usr/lib/
	$(INSTALL_DIR) $(1)/usr/lib/pkgconfig/
	$(INSTALL_DATA) $(PKG_INSTALL_DIR)/usr/lib/pkgconfig/* $(1)/usr/lib/pkgconfig/
endef

define Package/libvpx/install
	$(INSTALL_DIR) $(1)/usr/lib/
	$(CP) $(PKG_INSTALL_DIR)/usr/lib/*.so.* $(1)/usr/lib/
endef

$(eval $(call BuildPackage,libvpx))
