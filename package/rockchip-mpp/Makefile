# Native source follows the locked One-KVM ARM64 build inputs.
include $(TOPDIR)/rules.mk
include $(TOPDIR)/package/one-kvm-os/native-dependencies.mk

PKG_NAME:=rockchip-mpp
PKG_VERSION:=$(ONE_KVM_ROCKCHIP_MPP_VERSION)
PKG_RELEASE:=1
PKG_SOURCE:=$(ONE_KVM_ROCKCHIP_MPP_ARCHIVE)
PKG_SOURCE_URL:=$(ONE_KVM_ROCKCHIP_MPP_URL)?
PKG_HASH:=$(ONE_KVM_ROCKCHIP_MPP_HASH)
PKG_SOURCE_VERSION:=$(ONE_KVM_ROCKCHIP_MPP_COMMIT)
PKG_BUILD_DIR:=$(BUILD_DIR)/$(ONE_KVM_ROCKCHIP_MPP_DIRECTORY)
PKG_LICENSE:=Apache-2.0 MIT
PKG_LICENSE_FILES:=LICENSES/Apache-2.0 LICENSES/MIT
PKG_INSTALL:=1
PKG_BUILD_PARALLEL:=1

include $(INCLUDE_DIR)/package.mk
include $(INCLUDE_DIR)/cmake.mk

define Package/rockchip-mpp
  SECTION:=libs
  CATEGORY:=Libraries
  TITLE:=One-KVM rockchip-mpp
  DEPENDS:=+libstdcpp +libpthread
endef

CMAKE_OPTIONS += -DBUILD_SHARED_LIBS=ON -DBUILD_TEST=OFF -DCMAKE_POLICY_VERSION_MINIMUM=3.5
# The pinned kmpp header uses timeval without including sys/time.h. musl does
# not provide it through the other system headers as glibc does.
TARGET_CFLAGS += -include sys/time.h

define Build/InstallDev
	$(INSTALL_DIR) $(1)/usr/include $(1)/usr/lib $(1)/usr/lib/pkgconfig
	$(CP) $(PKG_INSTALL_DIR)/usr/include/. $(1)/usr/include/
	$(CP) $(PKG_INSTALL_DIR)/usr/lib/*.so* $(1)/usr/lib/
	$(CP) $(PKG_INSTALL_DIR)/usr/lib/pkgconfig/*.pc $(1)/usr/lib/pkgconfig/
endef

define Package/rockchip-mpp/install
	$(INSTALL_DIR) $(1)/usr/lib
	$(CP) $(PKG_INSTALL_DIR)/usr/lib/*.so* $(1)/usr/lib/
endef

$(eval $(call BuildPackage,rockchip-mpp))
