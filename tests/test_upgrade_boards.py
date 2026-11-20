"""Board matching, real legacy payloads and boot-switch failure handling."""
import importlib.machinery
import importlib.util
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'make-openwrt/openwrt-files/common-files/usr/libexec/one-kvm-upgrade'
loader = importlib.machinery.SourceFileLoader('board_upgrade', str(SCRIPT))
spec = importlib.util.spec_from_loader(loader.name, loader)
upgrade = importlib.util.module_from_spec(spec)
loader.exec_module(upgrade)

# Slot switching writes the Btrfs filesystem UUID, never the disk-ID PARTUUID.
TARGET_UUID = '12345678-1234-1234-1234-123456789abc'


def identity(board):
    b = json.loads((ROOT / 'config/boards' / (board + '.json')).read_text())
    return dict(board=board, arch=b['architecture'], platform=b['platform'],
                layout_version=b['layout_version'], layout=b['upgrade_layout'],
                upgrade_engine=b['upgrade_engine'], upload_upgrade=b['ota_enabled'], kernel='6.12.fixture')


def environment(board):
    if board == 'orangepi-zero':
        return ('rootdev=UUID=' + TARGET_UUID + '\nrootfstype=btrfs\n'
                'fdtfile=sun8i-h2-plus-orangepi-zero.dtb\nconsole=serial\n'
                'overlays=usbhost2 usbhost3 tve\noverlay_prefix=sun8i-h3\n'
                'extraargs=rw rootflags=compress=zstd:6 net.ifnames=0\n')
    p = upgrade.PROFILES[board]
    return (f'LINUX=/{p["kernel"]}\nINITRD=/uInitrd\nFDT=/dtb/{p["dtb_platform"]}/{p["dtb"]}\n'
            'APPEND=root=PARTUUID=12345678-02 rootfstype=btrfs rw console=tty0 cma=128M\n')


EXTLINUX = ('DEFAULT One-KVM\nLABEL One-KVM\n  LINUX /zImage\n  INITRD /uInitrd\n'
            '  FDT /dtb/amlogic/meson-gxm-octopus-planet.dtb\n'
            '  APPEND root=PARTUUID=12345678-02 rootfstype=btrfs rw console=tty0 cma=128M\n')


class UpgradeBoardTests(unittest.TestCase):
    def test_all_factory_boards_have_matching_upgrade_adapters(self):
        for board in upgrade.PROFILES:
            with self.subTest(board=board):
                self.assertTrue(identity(board)['upload_upgrade'])
                upgrade.check_identity(identity(board))
                for other in upgrade.PROFILES:
                    if other != board:
                        with self.assertRaisesRegex(ValueError, 'running board'):
                            upgrade.check_identity(identity(board), identity(other))

    def test_identity_cannot_borrow_another_boards_engine_or_architecture(self):
        for board in upgrade.PROFILES:
            info = identity(board)
            for key, value in [('arch', 'arm' if board == 'vm' else 'x86_64'), ('layout', 'other-layout'),
                               ('platform', 'amlogic' if board == 'oec-turbo' else 'rockchip'), ('upgrade_engine', 'unknown')]:
                with self.subTest(board=board, key=key), self.assertRaises(ValueError):
                    upgrade.check_identity(dict(info, **{key: value}))

    def test_usb_and_all_emmc_model_geometries(self):
        for board, profile in upgrade.PROFILES.items():
            if board == 'vm':
                continue  # GPT/GRUB geometry is exercised by test_vm_upgrade.
            for boot_start, boot_size, root_start in profile['geometry']:
                for gap in (0, 1):
                    with self.subTest(board=board, start=root_start, gap=gap):
                        mib = upgrade.MIB
                        spare = (root_start + 1024 + gap) * mib
                        parts = [dict(start=boot_start*mib, size=boot_size*mib, type=profile['fat_types'][0]),
                                 dict(start=root_start*mib, size=1024*mib, type=0x83),
                                 dict(start=spare, size=1024*mib, type=0x83),
                                 dict(start=spare+1024*mib, size=128*mib, type=0x83)]
                        self.assertEqual(upgrade.check_device_geometry(parts, board), 1024*mib)
                        bad = [dict(p) for p in parts]
                        bad[0]['type'] = 0x7
                        with self.assertRaises(ValueError):
                            upgrade.check_device_geometry(bad, board)
                        bad = [dict(p) for p in parts]
                        bad[2]['start'] += 2*mib
                        with self.assertRaises(ValueError):
                            upgrade.check_device_geometry(bad, board)
                        bad = [dict(p) for p in parts]
                        bad[2]['size'] -= mib
                        with self.assertRaises(ValueError):
                            upgrade.check_device_geometry(bad, board)

    def test_board_specific_boot_paths_switch_only_root_argument(self):
        prefix = '/one-kvm-upgrades/' + 'a'*24
        for board, profile in upgrade.PROFILES.items():
            if board == 'vm':
                continue
            with self.subTest(board=board):
                if board == 'orangepi-zero':
                    values = upgrade.sunxi.parse_env(upgrade.next_env(environment(board), TARGET_UUID, prefix, board))
                    self.assertEqual(values['rootdev'], 'UUID=' + TARGET_UUID)
                    self.assertEqual(values['prefix'], prefix + '/')
                    self.assertEqual(values['fdtdir'], prefix + '/dtb/allwinner')
                    continue
                values = upgrade.parse_env(upgrade.next_env(environment(board), TARGET_UUID, prefix, board))
                self.assertEqual(values['LINUX'], prefix+'/'+profile['kernel'])
                self.assertEqual(values['FDT'], prefix+'/'+profile['staged_dtb'])
                self.assertEqual(values['APPEND'], 'root=UUID=' + TARGET_UUID +
                                 ' rootfstype=btrfs rw console=tty0 cma=128M')
        for uuid, path in [('invalid', prefix), (TARGET_UUID, '/outside')]:
            with self.assertRaises(ValueError):
                upgrade.next_env(environment('n1'), uuid, path)

    def test_pro_extlinux_and_uenv_choose_identical_payload_and_root(self):
        env = upgrade.next_env(environment('onecloud-pro'), TARGET_UUID, '/one-kvm-upgrades/'+'b'*24, 'onecloud-pro')
        result = upgrade.next_extlinux(EXTLINUX, env)
        self.assertEqual(upgrade.extlinux_values(result), upgrade.parse_env(env))
        self.assertIn('DEFAULT One-KVM\n', result)
        with self.assertRaises(ValueError):
            upgrade.next_extlinux(EXTLINUX+'LABEL second\n', env)

    def switch_fixture(self, root):
        boot, job = root/'boot', root/'job'
        (boot/'extlinux').mkdir(parents=True)
        job.mkdir()
        old = environment('onecloud-pro')
        (boot/'uEnv.txt').write_text(old)
        (boot/'extlinux/extlinux.conf').write_text(EXTLINUX)
        dev = dict(boot=str(boot), env=old, extlinux=EXTLINUX)
        updated = upgrade.next_env(old, TARGET_UUID, '/one-kvm-upgrades/'+'c'*24, 'onecloud-pro')
        return dev, job, updated

    def test_pro_boot_switch_writes_backups_and_both_entries(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(upgrade.os, 'sync'):
            dev, job, updated = self.switch_fixture(Path(directory))
            upgrade.switch_boot(dev, job, updated)
            self.assertEqual((Path(dev['boot'])/'uEnv.txt').read_text(), updated)
            self.assertEqual(upgrade.extlinux_values((Path(dev['boot'])/'extlinux/extlinux.conf').read_text()), upgrade.parse_env(updated))
            self.assertEqual((job/'extlinux.before.txt').read_text(), EXTLINUX)
            self.assertEqual((job/'uEnv.before.txt').read_text(), dev['env'])

    def test_failed_second_boot_write_restores_original_boot_entries(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(upgrade.os, 'sync'):
            dev, job, updated = self.switch_fixture(Path(directory))
            real_atomic = upgrade.atomic
            def failing(path, data):
                if path == Path(dev['boot'])/'extlinux/extlinux.conf' and data != EXTLINUX:
                    raise OSError('injected boot I/O error')
                return real_atomic(path, data)
            with patch.object(upgrade, 'atomic', side_effect=failing):
                with self.assertRaises(upgrade.BootSwitchError) as error:
                    upgrade.switch_boot(dev, job, updated)
            self.assertFalse(error.exception.boot_switched)
            self.assertEqual((Path(dev['boot'])/'uEnv.txt').read_text(), dev['env'])
            self.assertEqual((Path(dev['boot'])/'extlinux/extlinux.conf').read_text(), EXTLINUX)

    def test_failed_boot_restore_reports_possible_switch(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(upgrade.os, 'sync'):
            dev, job, updated = self.switch_fixture(Path(directory))
            real_atomic = upgrade.atomic
            written = set()
            def failing(path, data):
                if path == Path(dev['boot'])/'extlinux/extlinux.conf':
                    raise OSError('boot I/O failure')
                if path == Path(dev['boot'])/'uEnv.txt':
                    if path in written:
                        raise OSError('restore I/O failure')
                    written.add(path)
                return real_atomic(path, data)
            with patch.object(upgrade, 'atomic', side_effect=failing):
                with self.assertRaises(upgrade.BootSwitchError) as error:
                    upgrade.switch_boot(dev, job, updated)
            self.assertTrue(error.exception.boot_switched)

    def test_changed_pro_boot_config_is_rejected_before_switch(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(upgrade.os, 'sync'):
            dev, job, updated = self.switch_fixture(Path(directory))
            (Path(dev['boot'])/'extlinux/extlinux.conf').write_text('changed elsewhere')
            with self.assertRaisesRegex(ValueError, 'changed during upgrade'):
                upgrade.switch_boot(dev, job, updated)
            self.assertEqual((Path(dev['boot'])/'uEnv.txt').read_text(), dev['env'])

    def test_factory_reset_upgrade_preserves_stable_mac_and_ssh_identity(self):
        with tempfile.TemporaryDirectory() as directory:
            source, target = Path(directory)/'source', Path(directory)/'target'
            (source/'etc/one-kvm-image').mkdir(parents=True)
            (source/'etc/config').mkdir()
            (source/'etc/one-kvm-image/eth0.mac').write_text('02:00:11:22:33:44\n')
            (source/'etc/config/network').write_text('user network')
            upgrade.restore_settings(source, target, False)
            self.assertEqual((target/'etc/one-kvm-image/eth0.mac').read_text(), '02:00:11:22:33:44\n')
            self.assertFalse((target/'etc/config/network').exists())

    @unittest.skipUnless(shutil.which('mkimage'), 'requires mkimage')
    def test_actual_uimage_header_pairing_and_checksum(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            kernel, image = root/'zImage', root/'uImage'
            kernel.write_bytes(b'fixture ARM kernel'*256)
            subprocess.run(['mkimage','-A','arm','-O','linux','-T','kernel','-C','none',
                            '-a','0x00208000','-e','0x00208000','-d',str(kernel),str(image)],
                           check=True, capture_output=True)
            self.assertEqual(upgrade.legacy_payload(image, 2), kernel.read_bytes())
            data = bytearray(image.read_bytes()); data[-1] ^= 1; image.write_bytes(data)
            with self.assertRaisesRegex(ValueError, 'Invalid ARM U-Boot'):
                upgrade.legacy_payload(image, 2)


if __name__ == '__main__':
    unittest.main()
