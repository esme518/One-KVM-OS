"""x86 VM board packaging plus real GPT boundaries and slot-upgrade recovery."""
import importlib.util
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase, skipUnless

SCRIPTS = Path(__file__).resolve().parents[1] / 'make-openwrt/scripts'
sys.path.insert(0, str(SCRIPTS))

from board_profiles import config_seed, load_board
from stage_files import stage
# Importing test_upgrade_boards executes the on-device upgrade engine, which
# publishes usr/lib on sys.path; one_kvm_disk and one_kvm_vm live there.
from test_upgrade_boards import upgrade
from one_kvm_disk import read_gpt, guid_text, EFI_SYSTEM
import one_kvm_vm as vm


class VirtualMachineTests(TestCase):
    def test_vm_selects_x86_disk_images(self):
        seed = config_seed(load_board('vm')).splitlines()
        for option in ('CONFIG_TARGET_x86=y', 'CONFIG_TARGET_x86_64=y',
                       'CONFIG_TARGET_ROOTFS_EXT4FS=y', 'CONFIG_GRUB_IMAGES=y',
                       'CONFIG_GRUB_EFI_IMAGES=y'):
            self.assertIn(option, seed)
        self.assertFalse(any(line.startswith('CONFIG_TARGET_armsr') for line in seed))

    def test_vm_storage_overlay_does_not_leak_to_arm(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            stage(root, load_board('vm'))
            prepare = root / 'usr/libexec/one-kvm-shared-prepare'
            self.assertIn('ONEKVM_DATA', prepare.read_text())
            stage(root, load_board('n1'))
            self.assertNotIn('ONEKVM_DATA', prepare.read_text())
            self.assertFalse((root / 'etc/uci-defaults/99-one-kvm-vm').exists())

    def test_vm_packer_rejects_invalid_version_before_writing(self):
        spec = importlib.util.spec_from_file_location('assemble_vm', SCRIPTS / 'assemble-vm.py')
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / 'output'
            with self.assertRaisesRegex(ValueError, 'Invalid OS version'):
                module.assemble(Path(directory), output, '../escape')
            self.assertFalse(output.exists())


class GrubTests(TestCase):
    def test_first_boot_duplicate_mounts_still_require_the_same_writable_disk(self):
        rows=[['/dev/vda1','/boot','vfat','rw,noatime','0','0']]*2
        vm.check_mount(rows,'/boot',Path('/dev/vda1'),'vfat')
        for wrong in (['/dev/vdb1','/boot','vfat','rw','0','0'],
                      ['/dev/vda1','/boot','vfat','ro','0','0']):
            with self.assertRaises(ValueError):
                vm.check_mount([rows[0],wrong],'/boot',Path('/dev/vda1'),'vfat')

    def test_gpt_guid_decoding_needs_no_optional_python_modules(self):
        self.assertEqual(guid_text(EFI_SYSTEM),'c12a7328-f81f-11d2-ba4b-00a0c93ec93b')

    def test_grub_selects_one_partition_and_rejects_injected_paths(self):
        part = '12345678-1234-1234-1234-123456789abc'
        text = vm.grub('ABCD-1234', part)
        self.assertEqual(vm.grub_root(text), ('/boot/vmlinuz', part))
        with self.assertRaises(ValueError):
            vm.grub_root(text + text)
        with self.assertRaises(ValueError):
            vm.grub('ABCD-1234', part, '/one-kvm-upgrades/../../vmlinuz')

    def test_failed_grub_write_restores_the_original(self):
        with tempfile.TemporaryDirectory() as directory:
            boot=Path(directory)/'boot'; job=Path(directory)/'job'
            (boot/'boot/grub').mkdir(parents=True); job.mkdir()
            config=boot/'boot/grub/grub.cfg'; config.write_text('old grub')
            def atomic(path, data):
                path.write_text(data)
                if path == config and data == 'new grub':
                    raise OSError('simulated fsync error after rename')
            api=SimpleNamespace(atomic=atomic, BootSwitchError=upgrade.BootSwitchError)
            with self.assertRaises(OSError):
                vm.switch_boot(dict(boot=str(boot),env='old grub'),job,'new grub',api)
            self.assertEqual(config.read_text(),'old grub')


@skipUnless(shutil.which('sgdisk'), 'requires sgdisk')
class VmGptTests(TestCase):
    def fixture(self, path, full=False):
        with path.open('wb') as stream:
            stream.truncate(vm.DISK_BYTES if full else vm.UPGRADE_BYTES)
        args=['sgdisk','-o','-a','1','-n','128:34:511','-t','128:ef02',
              '-n',f'1:512:{vm.ROOT_START//512-1}','-t','1:8300',
              '-n',f'2:{vm.ROOT_START//512}:{(vm.ROOT_START+vm.SLOT_SIZE)//512-1}','-t','2:8300']
        if full:
            args += ['-n',f'3:{vm.SPARE_START//512}:+1024M','-t','3:8300',
                     '-n',f'4:{vm.DATA_START//512}:0','-t','4:8300']
        subprocess.run([*args,str(path)],check=True,capture_output=True)

    def test_upgrade_and_install_gpt_and_backup_crc(self):
        with tempfile.TemporaryDirectory() as directory:
            for full in (False,True):
                path=Path(directory)/('install.img' if full else 'upgrade.img')
                self.fixture(path,full)
                info=read_gpt(path,allow_vm=True)
                vm.geometry(info,installed=full)
                with self.assertRaises(ValueError):
                    read_gpt(path)  # ARM adapters cannot accept BIOS GPT entries.
                with path.open('r+b') as stream:
                    stream.seek(-512+56,2); value=stream.read(1)
                    stream.seek(-1,1); stream.write(bytes([value[0]^1]))
                with self.assertRaisesRegex(ValueError,'CRC'):
                    read_gpt(path,allow_vm=True)

    def test_single_slot_disk_and_bad_slot_size_are_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'disk.img'; self.fixture(path)
            with self.assertRaisesRegex(ValueError,'Single-slot'):
                vm.geometry(read_gpt(path,allow_vm=True),installed=True)
            self.fixture(path,True)
            info=read_gpt(path,allow_vm=True); info['partitions'][2]['size']-=512
            with self.assertRaises(ValueError):
                vm.geometry(info,installed=True)


if __name__ == '__main__':
    unittest.main()
