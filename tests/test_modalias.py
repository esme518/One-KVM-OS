"""On-demand USB module loading through stock OpenWrt hotplug and modprobe."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
FILES = ROOT / 'make-openwrt/openwrt-files/common-files'
sys.path.insert(0, str(ROOT / 'make-openwrt/scripts'))
from board_profiles import load_board
from stage_files import stage


class ModaliasTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.bus = self.directory / 'bus'
        self.log = self.directory / 'modprobe.log'
        probe = self.directory / 'modprobe'
        probe.write_text('#!/usr/bin/env python3\nimport json,os,sys\n'
                         'with open(os.environ["PROBE_LOG"], "a") as f:\n'
                         ' f.write(json.dumps(sys.argv[1:])+"\\n")\n'
                         'sys.exit(int(os.environ.get("PROBE_STATUS", "0")))\n')
        probe.chmod(0o755)
        self.helper = self.directory / 'helper'
        self.helper.write_text((FILES / 'usr/libexec/one-kvm-modalias').read_text()
                               .replace('/sbin/modprobe', str(probe)).replace('/sys/bus', str(self.bus)))
        self.helper.chmod(0o755)
        self.environment = {**os.environ, 'PROBE_LOG': str(self.log), 'PROBE_STATUS': '0'}

    def run_helper(self, *args, status=0):
        return subprocess.run(['sh', str(self.helper), *args], capture_output=True, text=True,
                              env={**self.environment, 'PROBE_STATUS': str(status)}, timeout=5)

    def calls(self):
        return [json.loads(line) for line in self.log.read_text().splitlines()] if self.log.exists() else []

    def device(self, bus, name, alias):
        path = self.bus / bus / 'devices' / name
        path.mkdir(parents=True)
        (path / 'modalias').write_text(alias)

    def test_serial_network_storage_camera_audio_and_class_aliases_use_stock_loader(self):
        aliases = ['usb:v1A86p7523d0264dc00dsc00dp00icFFisc01ip02in00',
                   'usb:v0403p6001d0600dc00dsc00dp00icFFiscFFipFFin00',
                   'usb:v0BDAp8153d3000dc00dsc00dp00icFFiscFFip00in00',
                   'usb:v1234p5678d0000dc00dsc00dp00ic08isc06ip50in00',
                   'usb:v345Fp2131d2100dcEFdsc02dp01ic0Eisc01ip00in00',
                   'usb:v345Fp2131d2100dcEFdsc02dp01ic01isc01ip00in02',
                   'hid:b0003g0001v0000046Dp0000C31C', 'scsi:t-0x00']
        for alias in aliases:
            self.assertEqual(self.run_helper(alias).returncode, 0)
        self.assertEqual(self.calls(), [['-b', '-q', alias] for alias in aliases])

    def test_invalid_or_out_of_scope_aliases_do_not_probe_modules(self):
        for alias in ('', '-a', 'usb:', 'usb:two args', 'usb:line\nbreak', 'ch341',
                      'pci:v00008086', 'of:NdisplayTnullCamlogic,meson'):
            with self.subTest(alias=alias):
                self.assertEqual(self.run_helper(alias).returncode, 0)
        self.assertEqual(self.calls(), [])

    def test_coldplug_only_probes_connected_devices_including_interfaces_without_dev(self):
        self.device('usb', '2-1:1.0', 'usb:v1A86p7523\n')
        self.device('usb', '2-2:1.0', 'usb:v0403p6001')
        self.device('hid', '0003:046D:C31C.0001', 'hid:b0003g0001\n')
        self.device('scsi', '0:0:0:0', 'scsi:t-0x00\n')
        self.device('pci', '0000:00:01.0', 'pci:v00008086\n')
        self.device('usb', '2-3:1.0', '')
        self.assertEqual(self.run_helper('--coldplug').returncode, 0)
        calls = self.calls()
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][:3], ['-a', '-b', '-q'])
        self.assertEqual(set(calls[0][3:]),
                         {'usb:v1A86p7523', 'usb:v0403p6001', 'hid:b0003g0001', 'scsi:t-0x00'})

    def test_no_attached_devices_does_not_run_modprobe(self):
        self.assertEqual(self.run_helper('--coldplug').returncode, 0)
        self.assertEqual(self.calls(), [])

    def test_unmatched_optional_hardware_does_not_fail_boot(self):
        self.device('usb', '2-1:1.0', 'usb:vFFFFpFFFF\n')
        self.assertEqual(self.run_helper('--coldplug', status=255).returncode, 0)

    def test_hotplug_failure_does_not_prevent_following_scripts(self):
        for bus in ('usb', 'hid', 'scsi'):
            hook = self.directory / ('hook-' + bus)
            hook.write_text((FILES / f'etc/hotplug.d/{bus}/10-one-kvm-modalias').read_text()
                            .replace('/usr/libexec/one-kvm-modalias', str(self.helper)))
            for action, alias in [('add', 'usb:v1234p5678'), ('remove', 'usb:v1234p5678'), ('add', '')]:
                with self.subTest(bus=bus, action=action, alias=alias):
                    result = subprocess.run(['sh', '-c', '. "$1"; echo continued', 'sh', str(hook)],
                                            env={**self.environment, 'PROBE_STATUS': '255',
                                                 'ACTION': action, 'MODALIAS': alias},
                                            capture_output=True, text=True, timeout=5)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(result.stdout, 'continued\n')
        self.assertEqual(len(self.calls()), 3)

    def test_all_boards_receive_hooks_and_leave_upstream_procd_rules_unchanged(self):
        path = self.directory / 'etc/hotplug.json'
        path.parent.mkdir()
        original = '[ ["case", "ACTION", {"add": [["return"]]}] ]\n'
        path.write_text(original)
        for name in ('onecloud', 'onecloud-pro', 'n1'):
            stage(self.directory, load_board(name))
            self.assertEqual(path.read_text(), original)
            self.assertTrue((self.directory / 'usr/libexec/one-kvm-modalias').stat().st_mode & 0o111)
            for bus in ('usb', 'hid', 'scsi'):
                self.assertTrue((self.directory / f'etc/hotplug.d/{bus}/10-one-kvm-modalias').is_file())


if __name__ == '__main__':
    unittest.main()
