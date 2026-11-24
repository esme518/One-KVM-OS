"""Board isolation, image architecture and ophub model-selection regressions."""
import importlib.util
import io
import json
from pathlib import Path
import struct
import subprocess
import shutil
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'make-openwrt/scripts'))
from board_profiles import config_seed, load_board
from stage_files import configure_luci, stage


def script(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / 'make-openwrt/scripts' / (name + '.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


ASSEMBLY = script('assemble-n1')
STORAGE = script('prepare-ophub-storage')
CLI = script('one-kvm-os')
LUCI = script('prepare-luci')


class BoardTests(unittest.TestCase):
    def test_disk_image_filename_accepts_a_stem_and_rejects_paths_and_burn_images(self):
        stem = 'One-KVM-RUST_OneCloud_v0.2.9'
        for name in (stem, stem + '.img', stem + '.img.xz'):
            with self.subTest(name=name):
                self.assertEqual(ASSEMBLY.firmware_basename(name), stem)
        for name in ('../outside', '/tmp/image', '--option', 'bad\nname', 'bad"name',
                     None, 123, 'x' * 161, 'image.burn.img', 'image.burn.img.xz'):
            with self.subTest(name=name), self.assertRaises(ValueError):
                ASSEMBLY.firmware_basename(name)

    def test_disabling_luci_preserves_application_ssh_and_recovery_files(self):
        for enabled in (True, False):
            with self.subTest(enabled=enabled), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                (root / 'etc/rc.d').mkdir(parents=True)
                (root / 'etc/init.d').mkdir()
                for name, order in [('uhttpd', 50), ('one-kvm', 95), ('dropbear', 19)]:
                    (root / 'etc/init.d' / name).write_text('#!/bin/sh\n')
                    (root / 'etc/rc.d' / f'S{order}{name}').symlink_to('../init.d/' + name)
                configure_luci(root, enabled)
                self.assertEqual((root / 'etc/rc.d/S50uhttpd').is_symlink(), enabled)
                self.assertEqual((root / 'etc/one-kvm-luci-disabled').is_file(), not enabled)
                self.assertEqual((root / 'etc/uci-defaults/99-one-kvm-luci').is_file(), not enabled)
                self.assertTrue((root / 'etc/rc.d/S95one-kvm').is_symlink())
                self.assertTrue((root / 'etc/rc.d/S19dropbear').is_symlink())
                self.assertTrue((root / 'etc/init.d/uhttpd').is_file())

    def test_kernel_package_can_be_compressed_but_must_match_source_exactly(self):
        import gzip
        exporter = script('export-kernel')
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); image = root / 'Image'; package = root / 'vmlinuz'
            image.write_bytes(b'board-specific-kernel' * 1024)
            package.write_bytes(image.read_bytes())
            self.assertEqual(exporter.package_image_encoding(package, image), 'raw')
            package.write_bytes(gzip.compress(image.read_bytes()))
            self.assertEqual(exporter.package_image_encoding(package, image), 'gzip')
            for content in (b'different kernel', gzip.compress(b'different kernel'), gzip.compress(image.read_bytes() + b'extra')):
                package.write_bytes(content)
                with self.assertRaises(ValueError):
                    exporter.package_image_encoding(package, image)

    def test_build_forwards_each_board_and_its_default_workspace(self):
        for name in ('n1', 'onecloud', 'onecloud-pro', 'orangepi-zero', 'oec-turbo', 'seeve-rk3399'):
            with self.subTest(board=name), patch.object(sys, 'argv', ['remake', 'build', '--board', name]), \
                    patch.object(CLI, 'prepare'), patch.object(CLI, 'prepared_source', return_value=(ROOT, {})), \
                    patch.object(CLI, 'configure'), patch.object(CLI, 'ensure_kernel'), \
                    patch.object(CLI.subprocess, 'run') as run:
                run.return_value.returncode = 0
                self.assertEqual(CLI.main(), 0)
                self.assertEqual(run.call_args.kwargs['env']['ONE_KVM_BOARD'], name)
                self.assertEqual(run.call_args.args[0][1], str(ROOT / 'work' / name))

    def test_unimplemented_upgrade_adapter_is_not_offered_in_luci(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / 'usr/share/luci/menu.d/luci-mod-system.json'
            path.parent.mkdir(parents=True)
            path.write_text(json.dumps({'admin/system/flash': {}, 'admin/system/backup': {}}))
            LUCI.menu(root, False)
            self.assertEqual(json.loads(path.read_text()), {'admin/system/backup': {}})

    def test_wireless_menu_does_not_require_cached_radio_state(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / 'usr/share/luci/menu.d/luci-mod-network.json'
            path.parent.mkdir(parents=True)
            path.write_text(json.dumps({'admin/network/wireless': {
                'title': 'Wireless', 'order': 15,
                'action': {'type': 'view', 'path': 'network/wireless'},
                'depends': {'acl': ['luci-mod-network-config'],
                            'uci': {'wireless': {'@wifi-device': True}}}}}))
            LUCI.wireless_menu(root)
            LUCI.wireless_menu(root)
            menu = json.loads(path.read_text())['admin/network/wireless']
            self.assertEqual(menu['depends'], {'acl': ['luci-mod-network-config']})

    def test_wireless_menu_requires_the_upstream_entry(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / 'usr/share/luci/menu.d/luci-mod-network.json'
            path.parent.mkdir(parents=True)
            path.write_text(json.dumps({'admin/network/interfaces': {}}))
            with self.assertRaises(ValueError):
                LUCI.wireless_menu(root)

    def test_armv7_seed_does_not_select_arm64(self):
        seed = config_seed(load_board('onecloud'))
        self.assertIn('CONFIG_TARGET_armsr_armv7=y\n', seed)
        self.assertNotIn('armsr_armv8', seed)
        self.assertEqual(load_board('onecloud')['rust_target'], 'armv7-unknown-linux-musleabihf')

    def test_unknown_board_rejected(self):
        for name in ('../n1', 'missing-board'):
            with self.assertRaises(ValueError):
                load_board(name)

    def test_arm64_application_cannot_be_packed_as_onecloud(self):
        with tempfile.TemporaryDirectory() as directory:
            archive = Path(directory) / 'rootfs.tar.gz'
            elf = bytearray(20)
            elf[:6] = b'\x7fELF\x02\x01'
            struct.pack_into('<H', elf, 18, 183)
            with tarfile.open(archive, 'w:gz') as tar:
                member = tarfile.TarInfo('./usr/bin/one-kvm')
                member.size = len(elf)
                tar.addfile(member, io.BytesIO(elf))
            ASSEMBLY.check_rootfs_architecture(archive, load_board('onecloud-pro'))
            with self.assertRaisesRegex(ValueError, 'ELF architecture'):
                ASSEMBLY.check_rootfs_architecture(archive, load_board('onecloud'))

    def test_onecloud_requires_arm_hard_float_abi(self):
        with tempfile.TemporaryDirectory() as directory:
            archive = Path(directory) / 'rootfs.tar.gz'
            elf = bytearray(40)
            elf[:6] = b'\x7fELF\x01\x01'
            struct.pack_into('<H', elf, 18, 40)
            for flags in (0x5000400, 0x5000200):
                struct.pack_into('<I', elf, 36, flags)
                with tarfile.open(archive, 'w:gz') as tar:
                    member = tarfile.TarInfo('usr/bin/one-kvm')
                    member.size = len(elf)
                    tar.addfile(member, io.BytesIO(elf))
                if flags & 0x400:
                    ASSEMBLY.check_rootfs_architecture(archive, load_board('onecloud'))
                else:
                    with self.assertRaisesRegex(ValueError, 'hard-float ABI'):
                        ASSEMBLY.check_rootfs_architecture(archive, load_board('onecloud'))

    def test_switching_from_n1_removes_n1_wifi_overlay(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            stage(root, load_board('n1'))
            self.assertTrue((root / 'etc/modules.d/06-one-kvm-n1-wifi').exists())
            stage(root, load_board('onecloud-pro'))
            self.assertFalse((root / 'etc/modules.d/06-one-kvm-n1-wifi').exists())
            self.assertFalse((root / 'usr/share/one-kvm/wifi-quirks.json').exists())
            self.assertIn('ucidef_set_interface_lan eth0',
                          (root / 'etc/board.d/02_one-kvm-network').read_text())

    def test_onecloud_otg_helper_is_executable_and_removed_for_other_boards(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            helper = root / 'usr/libexec/one-kvm-usb-device'
            stage(root, load_board('onecloud'))
            self.assertTrue(helper.stat().st_mode & 0o111)
            service = (root / 'etc/init.d/one-kvm-platform').read_text()
            self.assertLess(service.index('/usr/libexec/one-kvm-usb-device'),
                            service.index('[ -d /sys/kernel/config/usb_gadget ]'))
            for board in ('onecloud-pro', 'n1'):
                stage(root, load_board(board))
                self.assertFalse(helper.exists())

    def test_switching_boards_preserves_matching_apk_repositories(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            base = 'https://downloads.openwrt.org/snapshots'
            for name in ('onecloud', 'n1', 'onecloud-pro', 'onecloud', 'n1'):
                with self.subTest(board=name):
                    board = load_board(name)
                    stage(root, board)
                    feeds = [line for line in
                             (root / 'etc/apk/repositories.d/distfeeds.list').read_text().splitlines()
                             if line and not line.startswith('#')]
                    shared = {f'{base}/packages/{board["openwrt_package_arch"]}/{feed}/packages.adb'
                              for feed in ('base', 'luci', 'packages', 'routing', 'telephony', 'video')}
                    expected = shared if name == 'onecloud' else shared | {
                        f'{base}/targets/armsr/armv8/packages/packages.adb'}
                    self.assertEqual(set(feeds), expected)
                    self.assertEqual(len(feeds), len(expected))

    def test_onecloud_otg_role_selection_and_missing_controller_failure(self):
        source = (ROOT / 'make-openwrt/openwrt-files/different-files/onecloud/rootfs/'
                  'usr/libexec/one-kvm-usb-device').read_text()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            role = root / 'role'
            helper = root / 'select-role'
            helper.write_text(source.replace('/sys/class/usb_role/c9040000.usb-role-switch/role',
                                             str(role)))
            for state in ('host\n', 'device\n'):
                role.write_text(state)
                result = subprocess.run(['sh', str(helper)], capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(role.read_text(), 'device\n')
            role.unlink()
            # Skip the retry delay while checking that no bogus role file is created.
            helper.write_text(helper.read_text().replace('sleep 1', ':'))
            result = subprocess.run(['sh', str(helper)], capture_output=True, text=True)
            self.assertEqual(result.returncode, 1)
            self.assertFalse(role.exists())

    def test_pro_installer_retains_version_id(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            root = workspace / 'root'
            database = workspace / 'sources/ophub_openwrt/make-openwrt/openwrt-files/common-files/etc/model_database.conf'
            database.parent.mkdir(parents=True)
            database.write_text(''.join(
                f'{i} : OneCloudPro : s912 : meson-gxm-octopus-planet.dtb : u-boot-zyxq.bin : NA : NA : 2GB : extra\n'
                for i in (201, 213, 214)))
            ASSEMBLY.prepare_model_metadata(root, workspace, load_board('onecloud-pro'))
            rows = (root / 'etc/model_database.txt').read_text().splitlines()
            self.assertEqual([row.split(':')[0] for row in rows], ['201', '213', '214'])
            self.assertFalse((root / 'usr/sbin/one-kvm-install-emmc').exists())
            self.assertTrue(load_board('onecloud-pro')['ota_enabled'])

    def test_onecloud_keeps_the_standard_installer_name(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            stage(root, load_board('onecloud'))
            installer = root / 'usr/sbin/openwrt-install-amlogic'
            installer.parent.mkdir(parents=True, exist_ok=True)
            installer.write_text('#!/bin/bash\n# prepared from the locked ophub source\n')
            ASSEMBLY.prepare_model_metadata(root, root, load_board('onecloud'))
            self.assertTrue(installer.is_file())
            self.assertIn('805:Xunlei-OneCloud:s805:', (root / 'etc/model_database.txt').read_text())
            self.assertFalse((root / 'usr/sbin/one-kvm-install-emmc').exists())

    @unittest.skipUnless(shutil.which('mkimage'), 'requires U-Boot tools')
    def test_onecloud_wraps_arm_kernel_for_legacy_bootm(self):
        with tempfile.TemporaryDirectory() as directory:
            boot = Path(directory)
            (boot / 'zImage').write_bytes(b'packaging test kernel payload')
            ASSEMBLY.prepare_onecloud_boot(boot)
            header = subprocess.check_output(['mkimage', '-l', str(boot / 'uImage')], text=True)
            self.assertIn('ARM Linux Kernel Image', header)
            self.assertIn('00208000', header)
            self.assertTrue((boot / 'boot.scr').is_file())
            script = (boot / 'boot.cmd').read_text()
            self.assertIn('fatload ${bootdev}', script)
            self.assertIn('bootm 0x20800000 0x22000000 0x21800000', script)
            self.assertNotIn('booti ', script)
            payload = (boot / 'boot.scr').read_bytes()[64:]
            length, terminator = struct.unpack('>II', payload[:8])
            self.assertEqual(terminator, 0)
            self.assertEqual(payload[8:8 + length], (boot / 'boot.cmd').read_bytes())

    def test_onecloud_rejects_kernel_overlapping_dtb_load_region(self):
        with tempfile.TemporaryDirectory() as directory:
            boot = Path(directory)
            with (boot / 'zImage').open('wb') as stream:
                stream.truncate(16 * ASSEMBLY.MIB)
            with self.assertRaisesRegex(ValueError, '16 MiB boot load region'):
                ASSEMBLY.prepare_onecloud_boot(boot)


class EmmcLayoutTests(unittest.TestCase):
    def test_pro_reserved_areas_remain_upstream_values(self):
        # Execute only the arithmetic branch, never the actual disk installer.
        # The full source is pinned and optional here; CI uses this exact excerpt.
        branch = '''ROOT1="1280"
ROOT2="1280"
if [[ "${AMLOGIC_SOC}" == "s912" ]] && [[ "${boxtype}" == "213" || "${boxtype}" == "2e" ]]; then
    BOOT="512"
    BLANK1="700"
    BLANK2="220"
elif [[ "${AMLOGIC_SOC}" == "s912" || "${AMLOGIC_SOC}" == "s905d" ]]; then
    BOOT="512"
    BLANK1="68"
    BLANK2="220"
fi
'''
        # Run adapt_emmc against a minimal source carrying all checked anchors.
        text = (branch + 'SHARED_FSTYPE="${4}"\necho "Create a shared file system."\n'
                '# When there is no input parameter, select manually\n'
                'mkdir -p /mnt/${EMMC_NAME}p4/docker\n'
                '        cat >etc/docker/daemon.json <<EOF\nEOF\n'
                '        # change data_root value\n'
                's|UUID=[^ ]*|UUID=${ROOTFS1_UUID}|\n')
        text += 's|UUID=[^ ]*|UUID=${ROOTFS1_UUID}|\n        echo "Edit uEnv.txt ..."\n'
        for board_id in ('n1', 'onecloud-pro'):
            adapted = STORAGE.adapt_emmc(text, board_id)
            geometry = adapted[:adapted.index('SHARED_FSTYPE=')]
            for model, expected in ((201, '68 512 220'), (213, '700 512 220'), (214, '68 512 220')):
                result = subprocess.check_output(
                    ['bash', '-c', f'AMLOGIC_SOC=s912; boxtype={model};\n' + geometry +
                     '\nprintf "%s %s %s" "$BLANK1" "$BOOT" "$BLANK2"'], text=True)
                self.assertEqual(result, expected)
            if board_id == 'n1':
                result = subprocess.check_output(
                    ['bash', '-c', 'AMLOGIC_SOC=s905d; boxtype=101;\n' + geometry +
                     '\nprintf "%s" "$((BLANK1 + BOOT + BLANK2))"'], text=True)
                self.assertEqual(result, '800')


if __name__ == '__main__':
    unittest.main()
