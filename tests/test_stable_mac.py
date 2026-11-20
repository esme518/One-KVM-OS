"""Per-device MAC identity, persistence, netifd configuration and board isolation."""
import importlib.machinery
import importlib.util
import hashlib
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
HELPER = ROOT / 'make-openwrt/openwrt-files/common-files/usr/libexec/one-kvm-stable-mac'
loader = importlib.machinery.SourceFileLoader('stable_mac', str(HELPER))
spec = importlib.util.spec_from_loader(loader.name, loader)
MAC = importlib.util.module_from_spec(spec)
loader.exec_module(MAC)
sys.path.insert(0, str(ROOT / 'make-openwrt/scripts'))
from board_profiles import load_board
from stage_files import stage


class StableMacTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.mac_file = self.root / 'config/eth0.mac'
        self.legacy = self.root / 'legacy.network'

    def configure(self, board='onecloud', network="network.lan=interface\nnetwork.lan.device='eth0'\n"):
        calls = []

        def run(args, **kwargs):
            calls.append(args)
            return subprocess.CompletedProcess(args, 0, stdout=network)

        with patch.object(MAC.subprocess, 'run', side_effect=run):
            value = MAC.configure(board, self.mac_file, self.legacy)
        return value, calls

    def test_same_efuse_algorithm_for_both_boards_and_distinct_devices(self):
        addresses = []
        for prefix in ('OCP', 'ODC'):
            for serial in (prefix + '0123456789', prefix + '9876543210'):
                expected = '02:' + ':'.join(f'{byte:02x}' for byte in hashlib.sha256(serial.encode()).digest()[-5:])
                self.assertEqual(MAC.derive_mac(b'\x00' * 12 + serial.encode() + b'\x00', prefix), expected)
                addresses.append(expected)
        self.assertEqual(len(set(addresses)), 4)
        self.assertIsNone(MAC.derive_mac(b'OCP123\x00', 'OCP'))
        self.assertIsNone(MAC.derive_mac(b'ODC0123456789', 'OCP'))

    def test_random_fallback_is_generated_once_and_persisted(self):
        with patch.object(MAC.Path, 'read_bytes', side_effect=OSError('no efuse')), \
                patch.object(MAC.os, 'urandom', return_value=bytes.fromhex('1122334455')) as random:
            first, calls = self.configure()
            second, _ = self.configure()
        self.assertEqual(first, '02:11:22:33:44:55')
        self.assertEqual(first, second)
        random.assert_called_once_with(5)
        self.assertEqual(self.mac_file.read_text(), first + '\n')
        self.assertEqual(self.mac_file.stat().st_mode & 0o777, 0o644)
        self.assertIn(['uci', 'set', 'network.one_kvm_eth0.macaddr=' + first], calls)
        self.assertIn(['uci', 'commit', 'network'], calls)

    def test_seeve_uses_only_the_rk3399_cpu_id_cell(self):
        cpu_id = bytes(range(16))
        efuse = b'prefix!' + cpu_id + b'trailing data'
        expected = '02:' + ':'.join(f'{byte:02x}' for byte in hashlib.sha256(cpu_id).digest()[-5:])
        self.assertEqual(MAC.derive_mac(efuse, None), expected)
        self.assertIsNone(MAC.derive_mac(bytes(23), None))
        self.assertIsNone(MAC.derive_mac(b'\xff' * 23, None))

    def test_persisted_address_survives_efuse_changes_and_has_no_repeat_writes(self):
        self.mac_file.parent.mkdir()
        self.mac_file.write_text('02:aa:bb:cc:dd:ee\n')
        network = "network.port=device\nnetwork.port.name='eth0'\nnetwork.port.macaddr='02:aa:bb:cc:dd:ee'\n"
        with patch.object(MAC, 'generate_mac') as generate:
            value, calls = self.configure(network=network)
        self.assertEqual(value, '02:aa:bb:cc:dd:ee')
        generate.assert_not_called()
        self.assertEqual(len(calls), 1)

    def test_migrates_existing_openwrt_mac_without_replacing_device_options(self):
        network = "network.port=device\nnetwork.port.name='eth0'\nnetwork.port.macaddr='00:11:22:33:44:55'\nnetwork.port.mtu='1400'\n"
        value, calls = self.configure(network=network)
        self.assertEqual(value, '00:11:22:33:44:55')
        self.assertEqual(len(calls), 1)
        self.assertEqual(self.mac_file.read_text().strip(), value)

    def test_migrates_legacy_networkd_address(self):
        self.legacy.write_text('[Link]\nMACAddress=02:AB:CD:EF:12:34\n')
        value, _ = self.configure()
        self.assertEqual(value, '02:ab:cd:ef:12:34')

    def test_invalid_saved_mac_is_not_silently_regenerated(self):
        for value in ('ff:ff:ff:ff:ff:ff', '01:11:22:33:44:55', '00:00:00:00:00:00', 'bad'):
            self.mac_file.parent.mkdir(exist_ok=True)
            self.mac_file.write_text(value)
            with self.subTest(value=value), patch.object(MAC, 'generate_mac') as generate:
                with self.assertRaisesRegex(ValueError, 'Invalid persisted MAC'):
                    self.configure()
                generate.assert_not_called()

    def test_conflicting_device_sections_fail_before_creating_state(self):
        for network in ("network.one_kvm_eth0=device\nnetwork.one_kvm_eth0.name='eth1'\n",
                        "network.a=device\nnetwork.a.name='eth0'\nnetwork.b=device\nnetwork.b.name='eth0'\n"):
            with self.subTest(network=network), self.assertRaises(ValueError):
                self.configure(network=network)
            self.assertFalse(self.mac_file.exists())

    def test_failed_uci_commit_preserves_identity_for_retry(self):
        def run(args, **kwargs):
            if args[1] == '-q':
                return subprocess.CompletedProcess(args, 0, stdout='network.lan=interface\n')
            raise subprocess.CalledProcessError(1, args)
        with patch.object(MAC, 'generate_mac', return_value='02:11:22:33:44:55'), \
                patch.object(MAC.subprocess, 'run', side_effect=run):
            with self.assertRaises(subprocess.CalledProcessError):
                MAC.configure('onecloud', self.mac_file, self.legacy)
        self.assertEqual(self.mac_file.read_text(), '02:11:22:33:44:55\n')

    def test_n1_does_not_generate_mac_or_touch_uci(self):
        value, calls = self.configure(board='n1')
        self.assertIsNone(value)
        self.assertEqual(calls, [])
        self.assertFalse(self.mac_file.exists())

    def test_only_selected_board_overlays_enable_mac_before_factory_networking(self):
        root = self.root / 'staged'
        for board in ('onecloud', 'onecloud-pro', 'seeve-rk3399', 'n1'):
            stage(root, load_board(board))
            hook = root / 'etc/uci-defaults/89-one-kvm-stable-mac'
            self.assertEqual(hook.is_file(), board != 'n1')
            self.assertFalse((root / 'etc/one-kvm-image/eth0.mac').exists())
            if hook.is_file():
                subprocess.run(['sh', '-n', str(hook)], check=True)
                self.assertIn('/usr/libexec/one-kvm-stable-mac', hook.read_text())
                self.assertTrue((root / 'usr/libexec/one-kvm-stable-mac').stat().st_mode & 0o111)
                self.assertLess(hook.name, '90-one-kvm-os')


if __name__ == '__main__':
    unittest.main()
