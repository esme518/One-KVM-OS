"""Real GPT parsing, compressed uploads and resumable OECT first boot."""
import hashlib
import lzma
import os
from pathlib import Path
import shlex
import shutil
import struct
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from test_upgrade_boards import ROOT, upgrade
from test_first_boot_storage import STORAGE, SOURCE
import loop_devices
from one_kvm_disk import read_gpt

TOOLS = ('sfdisk', 'parted', 'losetup', 'mount', 'umount', 'mkfs.btrfs', 'mkfs.ext4', 'blkid')
LINUX = '0fc63daf-8483-4772-8e79-3d69d8477de4'


def make_image(path, unit=upgrade.MIB):
    with path.open('wb') as stream:
        stream.truncate((693 + 1024) * unit)
    subprocess.run(['sfdisk', str(path)], input=(
        'label: gpt\n'
        f'start={180*unit//512},size={511*unit//512},type={LINUX}\n'
        f'start={692*unit//512},size={1024*unit//512},type={LINUX}\n'),
        text=True, check=True, capture_output=True)


@unittest.skipUnless(shutil.which('sfdisk'), 'requires sfdisk')
class OectGptTests(unittest.TestCase):
    def test_primary_backup_and_corrupt_crc_are_checked(self):
        with tempfile.TemporaryDirectory() as directory:
            image = Path(directory) / 'gpt.img'
            make_image(image, 32768)
            info = read_gpt(image)
            self.assertEqual(info['disk_bytes'], image.stat().st_size)
            self.assertEqual(upgrade.table(image), info['partitions'])
            with image.open('r+b') as stream:
                stream.seek(-512 + 56, 2)
                old = stream.read(1)
                stream.seek(-1, 1)
                stream.write(bytes([old[0] ^ 1]))
            with self.assertRaisesRegex(ValueError, 'CRC'):
                upgrade.table(image)

    def test_oect_xz_upload_preserves_gpt_and_hashes(self):
        unit = 32768
        with tempfile.TemporaryDirectory() as directory:
            image, packed, target = (Path(directory) / n for n in ('image.img', 'upload.img.xz', 'output.img'))
            make_image(image, unit)
            data = image.read_bytes()
            packed.write_bytes(lzma.compress(data, filters=[dict(id=lzma.FILTER_LZMA2, dict_size=4096)]))
            with patch.object(upgrade, 'MIB', unit):
                compressed_sha, raw_sha = upgrade.decompress_xz(packed, target, 1024 * unit)
            self.assertEqual(raw_sha, hashlib.sha256(data).hexdigest())
            self.assertEqual(compressed_sha, upgrade.sha(packed))
            self.assertEqual(read_gpt(target), read_gpt(image))

    def test_bad_gpt_upload_is_deleted_before_confirmation(self):
        unit = 32768
        with tempfile.TemporaryDirectory() as directory:
            image, packed, target = (Path(directory) / n for n in ('image.img', 'upload.img.xz', 'output.img'))
            make_image(image, unit)
            data = bytearray(image.read_bytes())
            data[512 + 56] ^= 1
            packed.write_bytes(lzma.compress(data, filters=[dict(id=lzma.FILTER_LZMA2, dict_size=4096)]))
            with patch.object(upgrade, 'MIB', unit), self.assertRaisesRegex(ValueError, 'CRC'):
                upgrade.decompress_xz(packed, target, 1024 * unit)
            self.assertFalse(target.exists())

    def test_raw_upload_budget_includes_oect_boot_and_gpt(self):
        dev = dict(slot_size=1024*upgrade.MIB, identity=dict(board='oec-turbo'))
        with patch.object(upgrade.shutil, 'disk_usage') as usage:
            usage.return_value.free = 16*1024*upgrade.MIB
            upgrade.upload_space(1717*upgrade.MIB, 'img', dev)
            upgrade.upload_space(100*upgrade.MIB, 'img.xz', dev)
            with self.assertRaises(ValueError):
                upgrade.upload_space(1973*upgrade.MIB, 'img', dev)


@unittest.skipUnless(os.geteuid() == 0 and Path('/dev/loop-control').exists()
                     and all(shutil.which(t) for t in TOOLS), 'requires root, loop and filesystem tools')
class OectFirstBootTests(unittest.TestCase):
    def test_grown_gpt_and_interrupted_shared_format_resume_without_touching_loader_or_root(self):
        work = ROOT / 'work/oect-storage-tests'
        work.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=work) as directory:
            base = Path(directory)
            image = base / 'disk.img'
            make_image(image)
            initial = read_gpt(image)
            with image.open('r+b') as stream:
                stream.seek(1024*1024)
                stream.write(b'preserved OECT vendor loader')
                stream.truncate(4 * 1024**3)
            loop = loop_devices.attach(image)
            active_root = None
            try:
                p1, p2 = loop_devices.partition_nodes(loop)
                subprocess.run(['mkfs.btrfs', '-f', str(p2)], check=True, capture_output=True)
                active_root = base / 'active-root'
                active_root.mkdir()
                subprocess.run(['mount', '-t', 'btrfs', '-o', 'ro,rescue=nologreplay', str(p2), str(active_root)], check=True)
                def checksum(path):
                    with open(path, 'rb') as stream:
                        return hashlib.file_digest(stream, 'sha256').hexdigest()
                before = {str(path): checksum(path) for path in (p1, p2)}
                adapted = STORAGE.adapt_usb(SOURCE.read_text(), partition_table='gpt')
                fn = adapted[adapted.index('create_new_partition() {'):adapted.index('# Show welcome message')]
                state, flag = base / 'state', base / 'resize'
                flag.touch()
                fn = fn.replace('/root/.one-kvm-tf-provision', str(state)).replace('/mnt/', str(base / 'mounts') + '/')
                script = base / 'provision.sh'
                script.write_text('error_msg() { echo "$*" >&2; exit 1; }\n' + fn +
                                  f'\nDISK_NAME={Path(loop).name}\nPT_PRE={Path(loop).name}p\nLB_PRE=OECT_\n'
                                  f'todo_rootfs_resize={flag}\ncreate_new_partition\n')
                bin_dir = base / 'bin'
                bin_dir.mkdir()
                marker = base / 'failed-once'
                wrapper = bin_dir / 'mkfs.ext4'
                wrapper.write_text('#!/bin/sh\n' +
                    f'if [ ! -f {shlex.quote(str(marker))} ]; then touch {shlex.quote(str(marker))}; exit 73; fi\n' +
                    f'exec {shlex.quote(shutil.which("mkfs.ext4"))} "$@"\n')
                wrapper.chmod(0o755)
                env = dict(os.environ, PATH=str(bin_dir) + ':' + os.environ['PATH'])
                first = subprocess.run(['bash', str(script)], env=env, text=True, capture_output=True)
                self.assertNotEqual(first.returncode, 0, first.stdout)
                self.assertTrue(state.is_file(), first.stdout + first.stderr)
                self.assertTrue(Path(loop + 'p3').exists())
                uuid = subprocess.check_output(['blkid', '-s', 'UUID', '-o', 'value', loop + 'p3'], text=True)
                resumed = subprocess.run(['bash', str(script)], env=env, text=True, capture_output=True)
                self.assertEqual(resumed.returncode, 0, resumed.stdout + resumed.stderr)
                self.assertFalse(state.exists())
                self.assertFalse(flag.exists())
                self.assertEqual(uuid, subprocess.check_output(['blkid', '-s', 'UUID', '-o', 'value', loop + 'p3'], text=True))
                self.assertEqual(initial['disk_id'], read_gpt(image)['disk_id'])
                self.assertEqual(read_gpt(image)['disk_bytes'], image.stat().st_size)
                upgrade.check_device_geometry(upgrade.table(image), 'oec-turbo')
                for path, sha in before.items():
                    self.assertEqual(checksum(path), sha)
                with image.open('rb') as stream:
                    stream.seek(1024*1024)
                    expected = b'preserved OECT vendor loader'
                    self.assertEqual(stream.read(len(expected)), expected)
            finally:
                for number in (4, 3):
                    subprocess.run(['umount', loop + 'p' + str(number)], capture_output=True)
                if active_root is not None:
                    subprocess.run(['umount', str(active_root)], check=True)
                loop_devices.detach(loop, image)


if __name__ == '__main__':
    unittest.main()
