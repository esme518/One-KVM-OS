include $(TOPDIR)/rules.mk

PKG_NAME:=libyuv
PKG_VERSION:=0.0.0~957f295
PKG_RELEASE:=1
PKG_SOURCE_VERSION:=957f295ea946cbbd13fcfc46e7066f2efa801233
PKG_SOURCE:=$(PKG_NAME)-$(PKG_SOURCE_VERSION).tar.gz
PKG_SOURCE_URL:=https://codeload.github.com/lemenkov/libyuv/tar.gz/$(PKG_SOURCE_VERSION)?
PKG_HASH:=570581a689634f5332a76780f70a1a140285d4cecb16d6b9f6b3637cc2711120
PKG_BUILD_DIR:=$(BUILD_DIR)/$(PKG_NAME)-$(PKG_SOURCE_VERSION)
PKG_LICENSE:=BSD-3-Clause
PKG_LICENSE_FILES:=LICENSE
PKG_INSTALL:=1
PKG_BUILD_PARALLEL:=1

include $(INCLUDE_DIR)/package.mk
include $(INCLUDE_DIR)/cmake.mk

define Package/libyuv
  SECTION:=libs
  CATEGORY:=Libraries
  TITLE:=YUV conversion library for One-KVM
  DEPENDS:=+libstdcpp +libjpeg-turbo
endef

CMAKE_OPTIONS += -DUNIT_TEST=OFF

ifeq ($(ARCH),aarch64)
  # libyuv's CMakeLists adds per-target -march flags on aarch64 which conflict
  # with OpenWrt's -mcpu=generic; none of the supported boards have SVE2/SME.
  TARGET_CFLAGS := $(filter-out -mcpu=%,$(TARGET_CFLAGS))
  TARGET_CPPFLAGS += -DLIBYUV_DISABLE_SVE
  CMAKE_OPTIONS += -DCAN_COMPILE_SME=OFF
endif

define Build/InstallDev
	$(INSTALL_DIR) $(1)/usr/include $(1)/usr/lib/pkgconfig
	$(CP) $(PKG_INSTALL_DIR)/usr/include/. $(1)/usr/include/
	$(CP) $(PKG_INSTALL_DIR)/usr/lib/libyuv.* $(1)/usr/lib/
	$(INSTALL_DATA) ./files/libyuv.pc $(1)/usr/lib/pkgconfig/libyuv.pc
	$(SED) 's|@VERSION@|$(PKG_VERSION)|g' $(1)/usr/lib/pkgconfig/libyuv.pc
endef

define Package/libyuv/install
	$(INSTALL_DIR) $(1)/usr/lib
	$(CP) $(PKG_INSTALL_DIR)/usr/lib/libyuv.so* $(1)/usr/lib/
endef

$(eval $(call BuildPackage,libyuv))
