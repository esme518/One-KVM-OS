# Native source follows the locked One-KVM ARM64 build inputs.
include $(TOPDIR)/rules.mk
include $(TOPDIR)/package/one-kvm-os/native-dependencies.mk

PKG_NAME:=librga
PKG_VERSION:=$(ONE_KVM_LIBRGA_VERSION)
PKG_RELEASE:=1
PKG_SOURCE:=$(ONE_KVM_LIBRGA_ARCHIVE)
PKG_SOURCE_URL:=$(ONE_KVM_LIBRGA_URL)?
PKG_HASH:=$(ONE_KVM_LIBRGA_HASH)
PKG_SOURCE_VERSION:=$(ONE_KVM_LIBRGA_COMMIT)
PKG_BUILD_DIR:=$(BUILD_DIR)/$(ONE_KVM_LIBRGA_DIRECTORY)
PKG_LICENSE:=Apache-2.0
PKG_LICENSE_FILES:=COPYING
PKG_INSTALL:=1
PKG_BUILD_PARALLEL:=1

include $(INCLUDE_DIR)/package.mk
include $(INCLUDE_DIR)/meson.mk

define Package/librga
  SECTION:=libs
  CATEGORY:=Libraries
  TITLE:=One-KVM librga
  DEPENDS:=+libstdcpp +libpthread
endef

TARGET_CXXFLAGS += -fpermissive -D_LARGEFILE64_SOURCE
MESON_ARGS += -Dlibdrm=false -Dlibrga_demo=false

define Build/InstallDev
	$(INSTALL_DIR) $(1)/usr/include $(1)/usr/lib $(1)/usr/lib/pkgconfig
	$(CP) $(PKG_INSTALL_DIR)/usr/include/. $(1)/usr/include/
	$(CP) $(PKG_INSTALL_DIR)/usr/lib/*.so* $(1)/usr/lib/
	$(CP) $(PKG_INSTALL_DIR)/usr/lib/pkgconfig/*.pc $(1)/usr/lib/pkgconfig/
endef

define Package/librga/install
	$(INSTALL_DIR) $(1)/usr/lib
	$(CP) $(PKG_INSTALL_DIR)/usr/lib/*.so* $(1)/usr/lib/
endef

$(eval $(call BuildPackage,librga))
