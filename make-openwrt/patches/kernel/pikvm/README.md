# 公共 PiKVM 补丁

本项目的 N1（ARM64）profile 引用此目录，
`make-openwrt/scripts/build-kernel.sh` 按文件名排序应用 `.patch` 文件。
补丁来源工程也曾用于 OneCloud 和 OneCloud Pro；本项目维护 N1、OneCloud 和 OneCloud Pro profile。

HID 相关顺序：

1. `1001`：增加 `wakeup_on_write` 远程唤醒扩展。
2. `1002`：disable 时清理 SET_REPORT 缓冲。
3. `1003`：用独立 mutex 和持有引用的 gadget 同步 wakeup 与 bind/unbind。
   在字符设备暴露前发布引用；unbind 开头等待在途 wakeup 并清除引用；
   bind 失败也释放引用。解绑后的旧 fd 返回 `ESHUTDOWN`，避免通过
   `func.config->cdev->gadget` 访问已清理的配置。

`1003` 不修改 UDC 名称或用户空间 gadget 名称，也不修改 DWC2、
libcomposite 或 USB gadget core ABI。完整内核构建的 `usb_f_hid` 自带此修复。
`MODULE_VERSION("wakeup-lifecycle-1")` 可用于确认已加载的修复版本。

已验证 `1001`–`1003` 可应用到上游 6.12.95 和 6.12.111；三个板级
6.12.111 配置的模块编译通过，N1 完成 UDC 重绑与旧 fd 写入实机回归。
构建器会在编译前核查生命周期补丁全部块，缺少修复时停止。

补丁内容和顺序计入源码准备缓存指纹。N1 profile 引用本目录，构建器在编译前核查 HID 生命周期修复；缺少修复时停止。
