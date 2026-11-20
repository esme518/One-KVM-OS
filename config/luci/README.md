# One-KVM LuCI 翻译

`one-kvm.zh-cn.po` 为项目菜单的简体中文翻译源；对应的
`make-openwrt/openwrt-files/common-files/usr/lib/lua/luci/i18n/one-kvm.zh-cn.lmo`
随 rootfs overlay 安装。保留菜单英文 msgid，使 LuCI 按当前语言选择译文。

修改翻译后，使用 OpenWrt 构建树提供的工具更新 LMO：

```sh
work/n1/build/openwrt/staging_dir/hostpkg/bin/po2lmo \
  config/luci/one-kvm.zh-cn.po \
  make-openwrt/openwrt-files/common-files/usr/lib/lua/luci/i18n/one-kvm.zh-cn.lmo
```
