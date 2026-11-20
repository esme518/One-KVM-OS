"""Armbian environment switching, immutable boot scripts and staged overlays."""
import hashlib
import importlib.util
import os
import stat
import struct
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

from test_upgrade_boards import ROOT, TARGET_UUID, environment, identity, upgrade


class SunxiUpgradeTests(unittest.TestCase):
    def test_dos_ext4_image_is_distinguished_from_protective_gpt(self):
        with tempfile.TemporaryDirectory() as temporary:
            raw = Path(temporary)/'zero.img'
            mbr = bytearray(512)
            mbr[510:] = b'\x55\xaa'
            for number, start, size in ((0, 8192, 524288), (1, 532480, 2097152)):
                mbr[450 + 16*number] = 0x83
                struct.pack_into('<II', mbr, 454 + 16*number, start, size)
            with raw.open('wb') as stream:
                stream.write(mbr)
                stream.truncate((532480 + 2097152)*512)
            parts, fs, is_vm = upgrade.image_geometry(raw)
            self.assertEqual(fs, 'ext4')
            self.assertFalse(is_vm)
            self.assertEqual(parts[1]['start'], 260*upgrade.MIB)
            mbr[450] = 0x7
            with raw.open('r+b') as stream:
                stream.write(mbr)
            with self.assertRaisesRegex(ValueError, 'BOOT layout'):
                upgrade.image_geometry(raw)

    @unittest.skipUnless(os.geteuid() == 0, 'requires disposable block device nodes')
    def test_openwrt_dev_root_alias_is_resolved_by_device_number(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            devices, sysfs = base/'dev', base/'sys'
            devices.mkdir()
            actual = sysfs/'devices/mmcblk0/mmcblk0p2'
            actual.mkdir(parents=True)
            (sysfs/'dev/block').mkdir(parents=True)
            (sysfs/'dev/block/179:2').symlink_to(actual)
            for name in ('root', 'mmcblk0p2'):
                os.mknod(devices/name, stat.S_IFBLK | 0o600, os.makedev(179, 2))
            root, node = upgrade.canonical_root(devices/'root', sysfs, devices)
            self.assertEqual(root, devices/'mmcblk0p2')
            self.assertEqual(node, actual)
            (devices/'mmcblk0p2').unlink()
            os.mknod(devices/'mmcblk0p2', stat.S_IFBLK | 0o600, os.makedev(179, 3))
            with self.assertRaisesRegex(ValueError, 'canonical device'):
                upgrade.canonical_root(devices/'root', sysfs, devices)

    def test_slot_switch_preserves_parameters_and_is_repeatable(self):
        old = environment('orangepi-zero') + '# serial settings\nverbosity=7\n'
        first = upgrade.next_env(old, TARGET_UUID, '/one-kvm-upgrades/' + 'a'*24, 'orangepi-zero')
        second = upgrade.next_env(first, TARGET_UUID, '/one-kvm-upgrades/' + 'b'*24, 'orangepi-zero')
        values = upgrade.sunxi.parse_env(second)
        self.assertEqual(values['verbosity'], '7')
        self.assertEqual(values['extraargs'], 'rw rootflags=compress=zstd:6 net.ifnames=0')
        self.assertEqual(values['prefix'], '/one-kvm-upgrades/' + 'b'*24 + '/')
        self.assertEqual(upgrade.env_root_arguments(second, 'orangepi-zero'), ['UUID=' + TARGET_UUID])
        for broken in (old + 'rootdev=UUID=' + TARGET_UUID, old.replace('extraargs=rw', 'extraargs=root=/dev/bad'),
                       old + 'prefix=/outside/\n', old.replace('usbhost2 usbhost3 tve', 'usbhost0')):
            with self.subTest(broken=broken), self.assertRaises(ValueError):
                upgrade.sunxi.parse_env(broken)

    def test_failed_environment_switch_restores_and_never_rewrites_scripts(self):
        with tempfile.TemporaryDirectory() as temporary, patch.object(upgrade.os, 'sync'):
            base = Path(temporary)
            boot, job = base/'boot', base/('a'*24)
            boot.mkdir(); job.mkdir()
            old = environment('orangepi-zero')
            (boot/'armbianEnv.txt').write_text(old)
            for name in ('boot.cmd', 'boot.scr'):
                shutil.copyfile(ROOT/'tests/fixtures/orangepi-zero'/name, boot/name)
            dev = dict(boot=str(boot), env=old, identity=identity('orangepi-zero'))
            updated = upgrade.next_env(old, TARGET_UUID, '/one-kvm-upgrades/' + job.name, 'orangepi-zero')
            atomic = upgrade.atomic
            def fail_after_rename(path, data):
                atomic(path, data)
                if path == boot/'armbianEnv.txt' and data == updated:
                    raise OSError('injected fsync failure')
            with patch.object(upgrade, 'atomic', side_effect=fail_after_rename):
                with self.assertRaises(upgrade.BootSwitchError) as error:
                    upgrade.switch_boot(dev, job, updated)
            self.assertFalse(error.exception.boot_switched)
            self.assertEqual((boot/'armbianEnv.txt').read_text(), old)
            for name, expected in upgrade.sunxi.SCRIPT_HASHES.items():
                self.assertEqual(hashlib.sha256((boot/name).read_bytes()).hexdigest(), expected)
            upgrade.switch_boot(dev, job, updated)
            self.assertEqual((boot/'armbianEnv.txt').read_text(), updated)
            self.assertEqual((job/'armbianEnv.before.txt').read_text(), old)

    def test_release_adapter_matches_zero_without_borrowing_another_board(self):
        self.assertEqual(upgrade.ota.ADAPTERS[identity('orangepi-zero')['upgrade_engine']]['device'], 'orangepi-zero')
        with self.assertRaises(ValueError):
            upgrade.check_identity(identity('orangepi-zero'), identity('onecloud'))
        spec = importlib.util.spec_from_file_location('server_release_metadata', ROOT/'upgrade-server/release_metadata.py')
        server = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(server)
        self.assertEqual(server.ADAPTERS, upgrade.ota.ADAPTERS)
