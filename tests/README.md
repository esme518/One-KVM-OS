# 回归测试

在项目根目录运行：

```sh
python3 -m unittest discover -s tests
python3 -m unittest discover -s package/one-kvm/tests
```

测试覆盖构建输入、板级配置、镜像引导与分区布局、固件升级及配置保留。需要 Python 3、Node.js、Git 和 Linux 命令行工具。部分存储测试需要 root、loop 设备和挂载权限。ARM HTTP 上传测试使用 `ONE_KVM_UHTTPD_ROOT` 指定已有的 OneCloud rootfs，并需要 QEMU ARM。有些用例会在 `TMPDIR` 创建 GB 级临时文件。
