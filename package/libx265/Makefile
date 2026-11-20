# Native source follows the locked One-KVM ARM64 build inputs.
include $(TOPDIR)/rules.mk
include $(TOPDIR)/package/one-kvm-os/native-dependencies.mk

PKG_NAME:=x265
PKG_VERSION:=$(ONE_KVM_LIBX265_VERSION)
PKG_RELEASE:=1
PKG_SOURCE:=$(ONE_KVM_LIBX265_ARCHIVE)
PKG_SOURCE_URL:=$(ONE_KVM_LIBX265_URL)?
PKG_HASH:=$(ONE_KVM_LIBX265_HASH)
PKG_SOURCE_VERSION:=$(ONE_KVM_LIBX265_COMMIT)
PKG_BUILD_DIR:=$(BUILD_DIR)/$(ONE_KVM_LIBX265_DIRECTORY)
PKG_LICENSE:=GPL-2.0-or-later
PKG_LICENSE_FILES:=COPYING
PKG_INSTALL:=1
PKG_BUILD_PARALLEL:=1

CMAKE_SOURCE_SUBDIR:=source

include $(INCLUDE_DIR)/package.mk
include $(INCLUDE_DIR)/cmake.mk

define Package/libx265
  SECTION:=libs
  CATEGORY:=Libraries
  TITLE:=One-KVM libx265
  DEPENDS:=+libstdcpp +libpthread
endef

CMAKE_OPTIONS += \
	-DENABLE_SHARED=ON -DENABLE_PIC=ON -DENABLE_CLI=OFF -DENABLE_LIBNUMA=OFF \
	-DENABLE_NEON_DOTPROD=OFF -DENABLE_NEON_I8MM=OFF \
	-DENABLE_SVE=OFF -DENABLE_SVE2=OFF -DENABLE_SVE2_BITPERM=OFF \
	-DCMAKE_POLICY_VERSION_MINIMUM=3.5

# Commit archives omit VCS tags; use x265's supported archive metadata format.
define Build/Prepare
	$(call Build/Prepare/Default)
	# CMake 4 removed the legacy policies explicitly selected by x265 3.4.
	$(SED) 's/SET CMP0025 OLD/SET CMP0025 NEW/;s/SET CMP0054 OLD/SET CMP0054 NEW/' $(PKG_BUILD_DIR)/source/CMakeLists.txt
	printf 'node: %s\ntag: %s\n' '$(ONE_KVM_LIBX265_COMMIT)' '$(ONE_KVM_LIBX265_VERSION)' > $(PKG_BUILD_DIR)/.hg_archival.txt
endef

define Build/InstallDev
	$(INSTALL_DIR) $(1)/usr/include $(1)/usr/lib $(1)/usr/lib/pkgconfig
	$(CP) $(PKG_INSTALL_DIR)/usr/include/. $(1)/usr/include/
	$(CP) $(PKG_INSTALL_DIR)/usr/lib/*.so* $(1)/usr/lib/
	$(CP) $(PKG_INSTALL_DIR)/usr/lib/pkgconfig/*.pc $(1)/usr/lib/pkgconfig/
endef

define Package/libx265/install
	$(INSTALL_DIR) $(1)/usr/lib
	$(CP) $(PKG_INSTALL_DIR)/usr/lib/*.so* $(1)/usr/lib/
endef

$(eval $(call BuildPackage,libx265))
