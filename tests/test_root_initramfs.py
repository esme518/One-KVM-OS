"""Exercise UUID init control flow and reject unusable boot archives."""
import os
from pathlib import Path
import stat
import sys
import subprocess
import tempfile
import unittest
from unittest.mock import patch
from types import SimpleNamespace

from initramfs_fixture import write_initramfs
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'make-openwrt/scripts'))
sys.path.insert(0, str(ROOT / 'make-openwrt/openwrt-files/common-files/usr/lib'))
from one_kvm_boot import validate_initramfs
import root_initramfs as builder


class QemuSelectionTests(unittest.TestCase):
    def test_modern_static_pie_name_is_supported(self):
        with patch.object(builder.shutil, 'which', side_effect=lambda name: '/usr/bin/qemu-arm' if name == 'qemu-arm' else None), \
                patch.object(builder.subprocess, 'run', return_value=SimpleNamespace(returncode=0, stdout='DYNAMIC\n')):
            self.assertEqual(builder.qemu_for_arch('arm'), '/usr/bin/qemu-arm')

    def test_dynamic_emulator_is_rejected_before_chroot(self):
        with patch.object(builder.shutil, 'which', return_value='/usr/bin/qemu-arm'), \
                patch.object(builder.subprocess, 'run', return_value=SimpleNamespace(
                    returncode=0, stdout='  INTERP\n  (NEEDED) Shared library: libc.so.6\n')):
            with self.assertRaisesRegex(ValueError, 'statically linked'):
                builder.qemu_for_arch('arm')


class InitramfsArchiveTests(unittest.TestCase):
    def test_empty_wrong_arch_and_corrupt_payloads_are_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'uInitrd'
            for arch in ('arm', 'arm64'):
                write_initramfs(path, arch)
                validate_initramfs(path, 'arm' if arch == 'arm' else 'aarch64')
                with self.assertRaisesRegex(ValueError, 'architecture'):
                    validate_initramfs(path, 'aarch64' if arch == 'arm' else 'arm')
                data = path.read_bytes()
                path.write_bytes(data[:-1] + bytes([data[-1] ^ 1]))
                with self.assertRaisesRegex(ValueError, 'checksum'):
                    validate_initramfs(path, 'arm' if arch == 'arm' else 'aarch64')
            write_initramfs(path, empty=True)
            with self.assertRaisesRegex(ValueError, 'missing executable init'):
                validate_initramfs(path, 'aarch64')


@unittest.skipUnless(os.geteuid() == 0, 'requires a disposable block device node')
class RootInitTests(unittest.TestCase):
    def exercise(self, cmdline, mode='ready'):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            # Only test -b against this node; all mount/switch_root calls are
            # recorded, never executed. No host block device is opened.
            os.mknod(root / 'device', stat.S_IFBLK | 0o600, os.makedev(7, 255))
            (root / 'newroot/sbin').mkdir(parents=True)
            (root / 'newroot/sbin/init').touch()
            (root / 'newroot/sbin/init').chmod(0o755)
            (root / 'cmdline').write_text(cmdline + '\n')
            (root / 'log').touch()
            scripts = {
                'panic': '#!/bin/sh\nexit 42\n',
                'busybox': '''#!/bin/sh
echo "$*" >> "$FIXTURE/log"
case "$1" in
  sleep) touch "$FIXTURE/ready" ;;
  mount) case "$*" in *newroot*) [ "$FIXTURE_MODE" != mount-failed ] || exit 1;; esac ;;
esac
exit 0
''',
                'blkid': '''#!/bin/sh
echo "blkid $*" >> "$FIXTURE/log"
case "$FIXTURE_MODE" in
  missing) exit 2 ;;
  delayed) [ -f "$FIXTURE/ready" ] || exit 2 ;;
  ambiguous) echo "$FIXTURE/other-device" ;;
esac
echo "$FIXTURE/device"
''',
            }
            for name, text in scripts.items():
                (root / name).write_text(text); (root / name).chmod(0o755)
            source = (ROOT / 'make-openwrt/scripts/root-init').read_text()
            for before, after in (('/bin/busybox', str(root / 'busybox')),
                                  ('/bin/sh', str(root / 'panic')),
                                  ('/usr/sbin/blkid', str(root / 'blkid')),
                                  ('/proc/cmdline', str(root / 'cmdline')),
                                  ('/newroot', str(root / 'newroot'))):
                source = source.replace(before, after)
            result = subprocess.run(['sh'], input=source, text=True, capture_output=True,
                                    env=dict(os.environ, FIXTURE=str(root), FIXTURE_MODE=mode))
            return result, (root / 'log').read_text()

    def test_uuid_and_legacy_partuuid_wait_mount_and_switch_root(self):
        for kind in ('UUID', 'PARTUUID'):
            result, log = self.exercise(f'root={kind}=fixture rootfstype=btrfs rootflags=compress=zstd:6 rw', 'delayed')
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual(log.count('sleep 1'), 1)
            self.assertIn(f'-c /dev/null -t {kind}=fixture -o device', log)
            self.assertIn('mount -t btrfs -o rw,compress=zstd:6', log)
            self.assertEqual(log.count('mount -o move '), 3)
            self.assertIn('switch_root ', log)

    def test_missing_duplicate_and_unmountable_roots_never_switch(self):
        for mode, message in (('missing', 'not found'), ('ambiguous', 'ambiguous'),
                              ('mount-failed', 'cannot mount root')):
            with self.subTest(mode=mode):
                result, log = self.exercise('root=UUID=fixture rootfstype=btrfs rw', mode)
                self.assertEqual(result.returncode, 42)
                self.assertIn(message, result.stdout)
                self.assertNotIn('switch_root ', log)
        result, log = self.exercise('root=UUID=first root=UUID=second rootfstype=btrfs')
        self.assertEqual(result.returncode, 42)
        self.assertIn('duplicate root', result.stdout)
        self.assertNotIn('blkid ', log)
