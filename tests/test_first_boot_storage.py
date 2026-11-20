"""Provision real disposable loop disks, including interrupted first boots."""
import hashlib
import importlib.util
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import tempfile
import unittest
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'make-openwrt/scripts'))
import loop_devices
from original_resources import source_file
SPEC = importlib.util.spec_from_file_location('first_boot_storage', ROOT / 'make-openwrt/scripts/prepare-ophub-storage.py')
STORAGE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(STORAGE)
SOURCE = source_file(ROOT/'work/n1', STORAGE.INPUTS['openwrt-tf'][0])
TOOLS = ('losetup', 'sfdisk', 'parted', 'mkfs.btrfs', 'mkfs.ext4', 'mount', 'umount', 'blkid')
# First boot keys its provisioning state on ROOTFS1's filesystem UUID, not the disk ID.
ROOTFS1_UUID = '12345678-1234-1234-1234-123456789abc'


@unittest.skipUnless(os.geteuid() == 0 and Path('/dev/loop-control').exists()
                     and all(shutil.which(tool) for tool in TOOLS),
                     'requires root, loop devices and filesystem tools')
class FirstBootStorageTests(unittest.TestCase):
    def command(self, *args):
        return subprocess.check_output([str(arg) for arg in args], text=True).strip()

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix='one-kvm-first-boot-test-')
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        image = self.root / 'disk.img'
        with image.open('wb') as stream:
            stream.truncate(3 * 1024**3)
        subprocess.run(['sfdisk', str(image)], input='label: dos\nlabel-id: 0x12345678\n'
                       'start=8192,size=32768,type=e\nsize=2097152,type=83\n',
                       text=True, capture_output=True, check=True)
        self.image = image
        self.loop = loop_devices.attach(image)
        self.addCleanup(self.detach)
        loop_devices.partition_nodes(self.loop)
        # First boot reads ROOTFS1's filesystem UUID for its provisioning identity.
        subprocess.run(['mkfs.btrfs', '-f', '-U', ROOTFS1_UUID, self.loop + 'p2'],
                       check=True, capture_output=True)
        # Hash BOOT and ROOTFS1 to catch unintended writes, including disk-ID changes.
        self.original = {number: self.digest(number) for number in (1, 2)}
        self.state = self.root / 'state'
        self.flag = self.root / 'resize'
        self.flag.write_text('yes\n')
        self.log = self.root / 'commands'
        self.bin = self.root / 'bin'
        self.bin.mkdir()
        for name in ('parted', 'mkfs.btrfs', 'mkfs.ext4'):
            wrapper = self.bin / name
            wrapper.write_text('#!/bin/sh\n'
                               f'echo {shlex.quote(name)} >> "$FIRST_BOOT_LOG"\n'
                               f'[ "$FIRST_BOOT_FAIL" != {shlex.quote(name)} ] || exit 73\n'
                               f'exec {shlex.quote(shutil.which(name))} "$@"\n')
            wrapper.chmod(0o755)
        source = (ROOT / 'make-openwrt/scripts/ophub-tf-provision.sh').read_text()
        source = source.replace('/root/.one-kvm-tf-provision', str(self.state))
        source = source.replace('local mountpoint="/mnt/',
                                'local mountpoint="' + str(self.root / 'mounts') + '/')
        self.script = self.root / 'provision.sh'
        self.script.write_text('error_msg() { echo "$*" >&2; exit 1; }\n' + source +
                               f'\nDISK_NAME={Path(self.loop).name}\n'
                               f'PT_PRE={Path(self.loop).name}p\nLB_PRE=TEST_\n'
                               f'todo_rootfs_resize={self.flag}\ncreate_new_partition\n')

    def detach(self):
        for number in (4, 3):
            subprocess.run(['umount', self.loop + 'p' + str(number)], capture_output=True)
        loop_devices.detach(self.loop, self.image)

    def digest(self, number):
        with open(self.loop + 'p' + str(number), 'rb') as stream:
            return hashlib.file_digest(stream, 'sha256').hexdigest()

    def provision(self, failure=''):
        return subprocess.run(['bash', str(self.script)], capture_output=True, text=True,
                              env=dict(os.environ, PATH=f'{self.bin}:{os.environ["PATH"]}',
                                       FIRST_BOOT_LOG=str(self.log), FIRST_BOOT_FAIL=failure))

    def assert_complete(self):
        self.assertEqual(self.command('blkid', '-s', 'TYPE', '-o', 'value', self.loop + 'p3'), 'btrfs')
        self.assertEqual(self.command('blkid', '-s', 'TYPE', '-o', 'value', self.loop + 'p4'), 'ext4')
        self.assertEqual(self.command('blkid', '-s', 'PARTUUID', '-o', 'value', self.loop + 'p2'), '12345678-02')
        self.assertFalse(self.flag.exists())
        self.assertFalse(self.state.exists())
        for number, original in self.original.items():
            self.assertEqual(self.digest(number), original)

    def test_fresh_image_and_second_boot_preserve_filesystems(self):
        result = self.provision()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assert_complete()
        log = self.log.read_text()
        result = self.provision()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.log.read_text(), log)

    def test_resume_after_shared_format_failure(self):
        result = self.provision('mkfs.ext4')
        self.assertNotEqual(result.returncode, 0)
        self.assertTrue(self.flag.exists())
        self.assertTrue(self.state.exists())
        rootfs_uuid = self.command('blkid', '-s', 'UUID', '-o', 'value', self.loop + 'p3')
        result = self.provision()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.command('blkid', '-s', 'UUID', '-o', 'value', self.loop + 'p3'), rootfs_uuid)
        self.assertEqual(self.log.read_text().splitlines().count('mkfs.btrfs'), 1)
        self.assert_complete()

    def test_resume_after_only_rootfs2_partition_was_created(self):
        parted = self.bin / 'parted'
        parted.write_text('#!/bin/sh\ncase "$*" in *"primary ext4"*) exit 73;; esac\n'
                          f'exec {shlex.quote(shutil.which("parted"))} "$@"\n')
        result = self.provision()
        self.assertNotEqual(result.returncode, 0)
        self.assertTrue(self.state.exists())
        self.assertTrue(Path(self.loop + 'p3').exists())
        self.assertFalse(Path(self.loop + 'p4').exists())
        parted.unlink()
        result = self.provision()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assert_complete()

    def test_untracked_partial_layout_is_never_formatted(self):
        self.assertNotEqual(self.provision('mkfs.ext4').returncode, 0)
        self.state.unlink()
        log = self.log.read_text()
        result = self.provision()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('refusing to format untracked partitions', result.stderr)
        self.assertEqual(self.log.read_text(), log)
        self.assertTrue(self.flag.exists())

    def test_foreign_state_is_rejected_before_disk_writes(self):
        self.assertNotEqual(self.provision('parted').returncode, 0)
        self.state.write_text(self.state.read_text().replace(ROOTFS1_UUID, 'deadbeef-1234-1234-1234-123456789abc'))
        log = self.log.read_text()
        result = self.provision()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('different disk or layout', result.stderr)
        self.assertEqual(self.log.read_text(), log)

    def test_previously_completed_partition_is_never_reformatted(self):
        self.assertNotEqual(self.provision('mkfs.ext4').returncode, 0)
        subprocess.run(['umount', self.loop + 'p3'], check=True)
        subprocess.run(['mkfs.ext4', '-q', '-F', self.loop + 'p3'], check=True)
        log = self.log.read_text()
        result = self.provision()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Previously initialized filesystem', result.stderr)
        self.assertEqual(self.log.read_text(), log)
        self.assertTrue(self.flag.exists())

    def test_reflash_can_replace_signatures_in_newly_created_partitions(self):
        self.assertNotEqual(self.provision('mkfs.btrfs').returncode, 0)
        # A shorter two-partition image leaves old filesystem signatures in the tail.
        subprocess.run(['mkfs.ext4', '-q', '-F', self.loop + 'p3'], check=True)
        result = self.provision()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assert_complete()

    def test_oversized_filesystem_is_rejected(self):
        # Reject a filesystem larger than the requested partition size.
        wrapper = self.bin / 'blockdev'
        wrapper.write_text('#!/bin/sh\ncase "$*" in *p2) echo 4194304;; *) exec ' +
                           shlex.quote(shutil.which('blockdev')) + ' "$@";; esac\n')
        wrapper.chmod(0o755)
        source = self.script.read_text().replace('ROOTFS_MB=1024', 'ROOTFS_MB=512').replace('/usr/libexec/one-kvm-burn-layout',
            str(ROOT / 'make-openwrt/openwrt-files/common-files/usr/libexec/one-kvm-burn-layout'))
        self.script.write_text(source)
        result = self.provision()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('shrink failed', result.stderr)
        self.assertEqual(self.digest(2), self.original[2])

    def exercise_partition_refresh(self, online):
        refreshed = self.root / 'refreshed'
        helper = self.root / 'trim.py'
        helper.write_text('from pathlib import Path\nPath(' + repr(str(refreshed)) + ').touch()\n')
        self.script.write_text(self.script.read_text().replace('/usr/libexec/one-kvm-burn-layout', str(helper)))
        (self.bin / 'blockdev').write_text('#!/bin/sh\ncase "$*" in\n*p2)\n' +
            (f'[ -f {shlex.quote(str(refreshed))} ] || ' if online else '') +
            '{ echo 4194304; exit 0; };;\nesac\n' +
            f'exec {shlex.quote(shutil.which("blockdev"))} "$@"\n')
        (self.bin / 'partprobe').write_text('#!/bin/sh\necho partprobe >> "$FIRST_BOOT_LOG"\n')
        for name in ('blockdev', 'partprobe'):
            (self.bin / name).chmod(0o755)
        result = self.provision()
        if online:
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        else:
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('partition size was not refreshed', result.stderr)
        self.assertIn('partprobe', self.log.read_text())
        return self.log.read_text()

    def test_refreshed_root_partition_continues_without_reboot(self):
        log = self.exercise_partition_refresh(True)
        self.assertNotIn('reboot', log)
        self.assert_complete()

    def test_stale_kernel_partition_geometry_stops_before_creating_slots(self):
        log = self.exercise_partition_refresh(False)
        self.assertNotIn('parted', log)
        self.assertTrue(self.flag.exists())


class UpstreamIntegrationTests(unittest.TestCase):
    @unittest.skipUnless(SOURCE.is_file(), 'requires the bundled original ophub TF script')
    def test_adapter_embeds_the_tested_provisioner(self):
        raw = SOURCE.read_bytes()
        self.assertEqual(hashlib.sha256(raw).hexdigest(), STORAGE.INPUTS['openwrt-tf'][1])
        adapted = STORAGE.adapt_usb(raw.decode())
        subprocess.run(['bash', '-n'], input=adapted, text=True, check=True)
        self.assertIn((ROOT / 'make-openwrt/scripts/ophub-tf-provision.sh').read_text(), adapted)
        self.assertIn('Unrecognized disk type:', adapted)


if __name__ == '__main__':
    unittest.main()
