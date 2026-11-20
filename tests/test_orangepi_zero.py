"""Armbian reference preservation and Orange Pi Zero export regressions."""
import importlib.util
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'make-openwrt/scripts'))
from board_profiles import load_board
from original_resources import sunxi_kernel_lock
from stage_files import stage
import sunxi_image


def module(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / 'make-openwrt/scripts' / (name + '.py'))
    result = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(result)
    return result


class OrangePiZeroTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.board = load_board('orangepi-zero')
        self.reference = self.root / 'reference'
        self.reference.mkdir()
        prefix = self.reference / 'armbian-loader-prefix.bin'
        data = bytearray(4 * 1024 * 1024)
        data[440:444] = bytes.fromhex('464ec3c2')
        data[510:512] = b'\x55\xaa'
        data[8196:8204] = b'eGON.BT0'
        data[8204:8300] = bytes(range(96))
        prefix.write_bytes(data)
        files = self.root / 'assets'
        files.mkdir()
        contents = {'boot.cmd': b'original Armbian command script',
                    'boot.scr': b'original Armbian compiled boot script',
                    'armbianEnv.txt': b'rootdev=UUID=old\nrootfstype=ext4\noverlays=usbhost2 usbhost3 tve\n',
                    'boot.bmp': b'bitmap', '.next': b''}
        archive = self.reference / 'armbian-boot-assets.tar.gz'
        with tarfile.open(archive, 'w:gz') as stream:
            for name, content in contents.items():
                path = files / name
                path.write_bytes(content)
                stream.add(path, arcname=name)
        self.record = {'board': self.board['id'], 'source_sha256': self.board['reference_image_sha256'],
                       'partition_table': {'label': 'dos', 'id': '0xc2c34e46'},
                       'prefix': {'path': prefix.name, 'sha256': sunxi_image.digest(prefix)},
                       'assets': {'path': archive.name, 'sha256': sunxi_image.digest(archive)},
                       'boot_files': {name: sunxi_image.digest(files / name) for name in contents}}
        (self.reference / 'reference.json').write_text(json.dumps(self.record))
        self.kernel = {'armbian_reference': self.record}

    @unittest.skipUnless(shutil.which('sfdisk'), 'requires sfdisk')
    def test_partition_rebuild_preserves_all_bytes_outside_mbr_entries(self):
        image = self.root / 'sd.img'
        partuuid = sunxi_image.create(image, self.kernel, self.board, 1024, self.reference)
        original = (self.reference / self.record['prefix']['path']).read_bytes()
        with image.open('rb') as stream:
            actual = stream.read(len(original))
        self.assertEqual(actual[:446], original[:446])
        self.assertEqual(actual[510:], original[510:])
        self.assertEqual(partuuid, 'c2c34e46-02')
        table = json.loads(subprocess.check_output(['sfdisk', '--json', str(image)]))['partitiontable']
        self.assertEqual(table['partitions'][0]['start'], 8192)
        self.assertEqual(table['partitions'][1]['start'], (4 + 256) * 2048)
        self.assertEqual(table['partitions'][0]['type'], '83')

    def test_corrupt_reference_is_rejected_before_image_creation(self):
        prefix = self.reference / self.record['prefix']['path']
        prefix.write_bytes(prefix.read_bytes() + b'corrupted')
        image = self.root / 'sd.img'
        with self.assertRaisesRegex(ValueError, 'checksum or size'):
            sunxi_image.create(image, self.kernel, self.board, 1024, self.reference)
        self.assertFalse(image.exists())

    def test_reference_identity_cannot_be_swapped_for_another_board(self):
        self.record['source_sha256'] = '0' * 64
        (self.reference / 'reference.json').write_text(json.dumps(self.record))
        with self.assertRaisesRegex(ValueError, 'identity'):
            sunxi_image.export_reference(self.reference, self.root)

    def test_boot_script_is_unchanged_and_only_environment_selects_openwrt(self):
        boot = self.root / 'boot'
        boot.mkdir()
        hashes = sunxi_image.prepare_boot(boot, self.kernel, self.reference, self.board, 'new-root-uuid')
        self.assertEqual(hashes['boot.cmd'], self.record['boot_files']['boot.cmd'])
        self.assertEqual(hashes['boot.scr'], self.record['boot_files']['boot.scr'])
        env = (boot / 'armbianEnv.txt').read_text()
        self.assertIn('rootdev=UUID=new-root-uuid\n', env)
        self.assertIn('rootfstype=btrfs\n', env)
        self.assertIn('overlays=usbhost2 usbhost3 tve\n', env)
        self.assertIn('net.ifnames=0', env)
        self.assertTrue((boot / '.next').exists())
        self.assertFalse((boot / 'extlinux').exists())

    def test_switching_from_onecloud_removes_otg_helper_and_selects_cpu_feeds(self):
        stage(self.root, load_board('onecloud'))
        stage(self.root, self.board)
        self.assertFalse((self.root / 'usr/libexec/one-kvm-usb-device').exists())
        self.assertIn('ttyS0::askfirst:', (self.root / 'etc/inittab').read_text())
        feeds = (self.root / 'etc/apk/repositories.d/distfeeds.list').read_text()
        self.assertIn('/packages/arm_cortex-a7_neon-vfpv4/base/', feeds)
        self.assertNotIn('/targets/armsr/armv7/', feeds)
        self.assertTrue(self.board['ota_enabled'])
        self.assertEqual(self.board['upgrade_engine'], 'one-kvm-armbian-orangepi-zero-v1')

    @unittest.skipUnless(all(shutil.which(name) for name in ('dtc', 'fdtget', 'fdtput', 'dpkg-deb', 'cpio', 'mkimage')),
                         'requires kernel packaging host tools')
    def test_kernel_export_carries_allwinner_dtb_and_original_reference(self):
        exporter = module('export-kernel')
        source, package, output = (self.root / name for name in ('source', 'package', 'export'))
        board = self.board
        release = board['kernel_version'] + board['kernel_localversion']
        for path in (source / 'include/config', source / 'arch/arm/boot/dts/allwinner',
                     package / 'DEBIAN', package / 'boot', package / 'lib/modules' / release):
            path.mkdir(parents=True)
        (source / 'include/config/kernel.release').write_text(release)
        (source / 'armbian-source.json').write_text(json.dumps({
            'lock': sunxi_kernel_lock()}))
        config = ''.join(f'CONFIG_{option}=y\n' for option in (
            'USB_MUSB_HDRC', 'USB_MUSB_SUNXI', 'USB_MUSB_GADGET', 'PHY_SUN4I_USB', 'USB_EHCI_HCD',
            'USB_EHCI_HCD_PLATFORM', 'SCSI', 'BLK_DEV_SD', 'BLK_DEV_INITRD', 'RD_GZIP',
            'DEVTMPFS', 'DEVTMPFS_MOUNT', 'EXT4_FS', 'BTRFS_FS', 'USB_STORAGE', 'MMC_BLOCK', 'MMC_SUNXI'))
        (source / '.config').write_text(config)
        # Synthetic architecture header and DT, never used as bootable firmware.
        payload = bytes(36) + b'\x18\x28\x6f\x01' + bytes(24)
        (source / 'arch/arm/boot/zImage').write_bytes(payload)
        for name, data in (('vmlinuz', payload), ('config', config.encode()), ('System.map', b'')):
            (package / 'boot' / (name + '-' + release)).write_bytes(data)
        dtb = source / 'arch/arm/boot/dts/allwinner' / board['dtb']
        subprocess.run(['dtc', '-O', 'dtb', '-o', str(dtb)], check=True, input=(
            '/dts-v1/; / { soc { usb@1c19000 { dr_mode = "otg"; }; '
            'usb@1c1a000 { status = "okay"; }; usb@1c1a400 { status = "okay"; }; '
            'usb@1c1b000 { status = "okay"; }; }; };').encode(), stderr=subprocess.PIPE)
        (package / 'DEBIAN/control').write_text(
            f'Package: linux-image-{release}\nVersion: 1\nArchitecture: armhf\n'
            'Maintainer: Test <test@example.invalid>\nDescription: Export fixture\n')
        deb = self.root / 'kernel.deb'
        subprocess.run(['dpkg-deb', '--build', str(package), str(deb)], check=True, stdout=subprocess.PIPE)
        result = exporter.export(source, deb, output, board['id'], self.reference)
        archive = Path(result['archives']['dtb']['path'])
        self.assertEqual(archive.name, f'dtb-allwinner-{release}.tar.gz')
        with tarfile.open(archive) as stream:
            self.assertIn(board['dtb'], stream.getnames())
            exported_dtb = self.root / 'exported.dtb'
            exported_dtb.write_bytes(stream.extractfile(board['dtb']).read())
        for node, expected in (('/soc/usb@1c1a000', 'disabled'),
                               ('/soc/usb@1c1a400', 'disabled'),
                               ('/soc/usb@1c1b000', 'okay')):
            self.assertEqual(subprocess.check_output(
                ['fdtget', '-t', 's', str(exported_dtb), node, 'status'], text=True).strip(), expected)
        self.assertEqual(result['board_dtb']['changes'][0]['value'], 'peripheral')
        self.assertEqual(result['armbian_reference']['prefix']['sha256'], self.record['prefix']['sha256'])
        bundled_output = self.root / 'bundled-export'
        bundled = exporter.export(source, deb, bundled_output, board['id'])
        self.assertEqual(bundled['armbian_reference']['source_sha256'], board['reference_image_sha256'])
        portable = json.loads((bundled_output/'export.json').read_text())
        self.assertTrue(all(not Path(item['path']).is_absolute() for item in portable['archives'].values()))
        with (source / 'arch/arm/boot/zImage').open('r+b') as stream:
            stream.truncate(sunxi_image.KERNEL_LOAD_LIMIT + 1)
        with self.assertRaisesRegex(ValueError, '16 MiB U-Boot load region'):
            exporter.export(source, deb, self.root / 'oversized-export', board['id'], self.reference)

    def test_armbian_series_preserves_order_and_disabled_entries(self):
        directory = self.root / 'patches'
        directory.mkdir()
        for name in ('z.patch', 'a.patch', 'disabled.patch'):
            (directory / name).write_text(name)
        (directory / 'series.conf').write_text('# comment\nz.patch\n-disabled.patch\n a.patch\n')
        self.assertEqual([p.name for p in module('prepare-sunxi-kernel').series(directory)], ['z.patch', 'a.patch'])


if __name__ == '__main__':
    unittest.main()
