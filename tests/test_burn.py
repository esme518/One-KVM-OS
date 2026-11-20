"""OneCloud burn packaging validation, boot arguments and offline storage setup."""
import hashlib
import importlib.util
import json
import struct
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'make-openwrt/scripts'))
spec = importlib.util.spec_from_file_location('assemble_burn', ROOT / 'make-openwrt/scripts/assemble-burn.py')
burn = importlib.util.module_from_spec(spec); spec.loader.exec_module(burn)


class BurnTests(unittest.TestCase):
    def test_filename_keeps_real_burn_format_and_rejects_paths(self):
        stem = 'One-KVM-RUST_by-SilentWind_Onecloud_v0.2.9_261029-8a08830ba'
        for suffix in ('', '.img', '.img.xz', '.burn.img', '.burn.img.xz'):
            self.assertEqual(burn.output_name(stem + suffix), stem + '.burn.img')
        for value in ('', '/tmp/image', '../image', '--flag', 'bad\nname', None, 'x'*161):
            with self.assertRaises(ValueError):burn.output_name(value)

    def test_boot_assets_are_pinned_and_unsafe_commands_are_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            command = root / 'commands.txt'
            command.write_text('USB:DDR:normal:0.DDR.USB\nPARTITION:boot:sparse:1.boot\nPARTITION:rootfs:sparse:2.rootfs\n')
            (root / '0.DDR.USB').write_bytes(b'board-bootloader')
            lock = {'commands_sha256':burn.digest(command), 'items':{
                'USB:DDR:normal':{'sha256':burn.digest(root/'0.DDR.USB')},
                'PARTITION:boot:sparse':{}, 'PARTITION:rootfs:sparse':{}}}
            self.assertEqual(len(burn.check_assets(root, lock)), 3)
            (root / '0.DDR.USB').write_bytes(b'wrong-board')
            with self.assertRaisesRegex(ValueError, 'Board boot payload'):burn.check_assets(root, lock)
            command.write_text('USB:DDR:normal:../escape\n')
            with self.assertRaisesRegex(ValueError, 'Unsafe'):burn.items(root)
            command.write_text('USB:DDR:normal:a\nUSB:DDR:normal:b\n')
            with self.assertRaisesRegex(ValueError, 'duplicate'):burn.items(root)

    def fixture(self, root, boot):
        for name in ('etc/config','etc/init.d','etc/rc.d','usr/libexec','usr/share/luci/menu.d','root'):
            (root/name).mkdir(parents=True, exist_ok=True)
        boot.mkdir()
        (root/'etc/one-kvm-os-release').write_text(json.dumps({'board':'onecloud','arch':'arm',
            'layout_version':3,'upgrade_engine':'one-kvm-ophub-onecloud-v1','upload_upgrade':True,
            'boot_payload':{'uInitrd':'old'}}))
        (root/'usr/share/luci/menu.d/luci-mod-system.json').write_text(json.dumps({
            'admin/system/flash':{},'admin/system/system':{'title':'System'}}))
        (root/'usr/libexec/one-kvm-upgrade').write_bytes(b'unchanged-upgrade-program')
        (root/'etc/init.d/one-kvm-shared').write_bytes(b'unchanged-standard-shared-service')
        (root/'etc/rc.d/S99one-kvm-upgrade-health').symlink_to('../init.d/one-kvm-upgrade-health')
        (root/'etc/rc.d/S50uhttpd').symlink_to('../init.d/uhttpd')
        (root/'root/.todo_rootfs_resize').touch()
        (boot/'uInitrd').write_bytes(b'unchanged-standard-initramfs')
        (boot/'uEnv.txt').write_text('LINUX=/uImage\nINITRD=/uInitrd\nFDT=/dtb/amlogic/meson8b-onecloud.dtb\n'
            'APPEND=root=PARTUUID=12345678-02 rootfstype=btrfs rootflags=compress=zstd:6 rw rootwait console=ttyAML0,115200n8 cma=128M\n')

    def test_burn_uses_standard_btrfs_slots_and_preserves_upgrade(self):
        for disabled in (False,True):
            with self.subTest(disabled=disabled), tempfile.TemporaryDirectory() as directory:
                root,boot=Path(directory)/'root',Path(directory)/'boot'
                self.fixture(root,boot)
                before=(root/'etc/one-kvm-os-release').read_bytes()
                info=burn.configure_root(root,boot,'root-uuid','ABCD-1234',disabled)
                env=(boot/'uEnv.txt').read_text()
                self.assertIn('APPEND=root=UUID=root-uuid rootfstype=btrfs rootflags=compress=zstd:6',env)
                self.assertIn('console=ttyAML0,115200n8 cma=128M',env)
                self.assertIn("option uuid 'ABCD-1234'",(root/'etc/config/fstab').read_text())
                self.assertIn('root-uuid / btrfs',(root/'etc/fstab').read_text())
                self.assertTrue(info['upload_upgrade'])
                self.assertEqual(info['upgrade_engine'],'one-kvm-ophub-onecloud-v1')
                self.assertEqual((root/'etc/one-kvm-os-release').read_bytes(),before)
                self.assertEqual((root/'usr/libexec/one-kvm-upgrade').read_bytes(),b'unchanged-upgrade-program')
                self.assertTrue((root/'etc/rc.d/S99one-kvm-upgrade-health').is_symlink())
                self.assertTrue((root/'root/.todo_rootfs_resize').exists())
                self.assertEqual((root/'etc/init.d/one-kvm-shared').read_bytes(),b'unchanged-standard-shared-service')
                self.assertEqual((boot/'uInitrd').read_bytes(),b'unchanged-standard-initramfs')
                menu=json.loads((root/'usr/share/luci/menu.d/luci-mod-system.json').read_text())
                self.assertIn('admin/system/flash',menu)
                self.assertIn('admin/system/system',menu)
                self.assertEqual((root/'etc/rc.d/S50uhttpd').is_symlink(),not disabled)
                self.assertFalse((root/'usr/libexec/one-kvm-burn-prepare').exists())

    def test_bootloader_must_match_the_pinned_template(self):
        with tempfile.TemporaryDirectory() as directory:
            entry=Path(directory)/'4.bootloader.PARTITION'
            data=b'vendor-boot-stub-and-mbr'*4096
            entry.write_bytes(data)
            lock={'items':{'PARTITION:bootloader:normal':{'sha256':hashlib.sha256(data).hexdigest()}}}
            self.assertEqual(burn.check_bootloader(entry,lock),entry)
            # Reject any change to the pinned vendor payload.
            entry.write_bytes(data[:-1]+b'X')
            with self.assertRaisesRegex(ValueError,'differs from the pinned'):burn.check_bootloader(entry,lock)
            with self.assertRaisesRegex(ValueError,'regular file'):burn.check_bootloader(Path(directory),lock)

    def test_ambiguous_root_or_foreign_board_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            root,boot=Path(directory)/'root',Path(directory)/'boot';self.fixture(root,boot)
            with (boot/'uEnv.txt').open('a') as stream:stream.write('APPEND=root=/dev/wrong\n')
            with self.assertRaisesRegex(ValueError,'Ambiguous'):burn.configure_root(root,boot,'a','b',False)
            info=json.loads((root/'etc/one-kvm-os-release').read_text());info['board']='onecloud-pro'
            (root/'etc/one-kvm-os-release').write_text(json.dumps(info))
            with self.assertRaisesRegex(ValueError,'Only S805'):burn.configure_root(root,boot,'a','b',False)


if __name__=='__main__':unittest.main()
