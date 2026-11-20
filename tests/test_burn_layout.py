"""Trim the partition while preserving a mountable Btrfs filesystem."""
import importlib.machinery
import importlib.util
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'make-openwrt/scripts'))
import loop_devices

loader = importlib.machinery.SourceFileLoader('burn_layout', str(ROOT /
    'make-openwrt/openwrt-files/common-files/usr/libexec/one-kvm-burn-layout'))
spec = importlib.util.spec_from_loader(loader.name, loader)
layout = importlib.util.module_from_spec(spec)
loader.exec_module(layout)


@unittest.skipUnless(os.geteuid() == 0 and Path('/dev/loop-control').exists()
                    and all(shutil.which(t) for t in ('sfdisk', 'mkfs.btrfs', 'btrfs', 'mount', 'umount', 'partprobe', 'parted')),
                    'requires loop devices and Btrfs tools')
class BurnLayoutTests(unittest.TestCase):
    def test_trim_preserves_filesystem_and_rejects_oversized_filesystems(self):
        with tempfile.TemporaryDirectory(prefix='burn-layout-', dir=ROOT / 'work') as directory:
            root = Path(directory)
            disk = root / 'disk.img'
            with disk.open('wb') as stream:
                stream.truncate(3 * 1024**3)
            # Deliberately use a different disk ID/start from the burn template:
            # partition trimming must not depend on vendor MBR bytes.
            subprocess.run(['sfdisk', str(disk)], input='label: dos\nlabel-id: 0x87654321\n'
                           'start=8192,size=524288,type=e,bootable\n'
                           'start=532480,size=4194304,type=83,bootable\n',
                           text=True, capture_output=True, check=True)
            with disk.open('rb') as stream:
                sector = stream.read(512)
            loop = loop_devices.attach(disk)
            mounted = False
            mount = root / 'mount'; mount.mkdir()
            try:
                loop_devices.partition_nodes(loop)
                partition = loop + 'p2'
                root_uuid = str(uuid.uuid4())
                # First demonstrate that a real 2 GiB filesystem is rejected.
                subprocess.run(['mkfs.btrfs', '-q', '-f', '-U', root_uuid, partition], check=True)
                with self.assertRaisesRegex(ValueError, 'refusing to truncate'):
                    layout.shrink(loop, partition, 1024**3)
                with disk.open('rb') as stream:
                    self.assertEqual(stream.read(512), sector)
                # The burn writer puts a 1 GiB filesystem inside the 2 GiB entry.
                root_uuid = str(uuid.uuid4())
                subprocess.run(['mkfs.btrfs', '-q', '-f', '-b', str(1024**3),
                                '-U', root_uuid, partition], check=True)
                subprocess.run(['mount', partition, str(mount)], check=True); mounted = True
                (mount / 'preserved').write_text('root data survives table trim\n')
                layout.shrink(loop, partition, 1024**3)
                with disk.open('rb') as stream:
                    after = stream.read(512)
                self.assertEqual(after[:474], sector[:474])
                self.assertEqual(after[478:], sector[478:])
                self.assertEqual(struct.unpack_from('<I', after, 474)[0], 2097152)
                # Refresh the mounted partition and create ROOTFS2 immediately.
                subprocess.run(['partprobe', loop], check=True)
                self.assertEqual(int(subprocess.check_output(['blockdev', '--getsz', partition])), 2097152)
                subprocess.run(['parted', '-s', loop, 'mkpart', 'primary', 'btrfs', '1285MiB', '2309MiB'], check=True)
                loop_devices.partition_nodes(loop, (3,))
                self.assertEqual((mount / 'preserved').read_text(), 'root data survives table trim\n')
                subprocess.run(['umount', str(mount)], check=True); mounted = False
                subprocess.run(['btrfs', 'check', '--readonly', loop + 'p2'], check=True, capture_output=True)
                subprocess.run(['mount', '-o', 'ro,rescue=nologreplay', loop + 'p2', str(mount)], check=True); mounted = True
                self.assertEqual((mount / 'preserved').read_text(), 'root data survives table trim\n')
            finally:
                if mounted:
                    subprocess.run(['umount', str(mount)], check=True)
                if loop:
                    loop_devices.detach(loop, disk)
