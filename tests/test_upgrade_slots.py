"""Exercise the real slot writer on disposable disks, never physical devices."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from test_upgrade_boards import ROOT, upgrade, identity, environment, EXTLINUX
from initramfs_fixture import write_initramfs
sys.path.insert(0, str(ROOT / 'make-openwrt/scripts'))
import loop_devices

TOOLS = ('losetup','sfdisk','mkfs.btrfs','mkfs.ext4','mkfs.vfat','mount','umount','blkid','btrfs','mkimage','uci')


@unittest.skipUnless(os.geteuid() == 0 and Path('/dev/loop-control').exists()
                    and all(shutil.which(tool) for tool in TOOLS),
                    'requires root, loop devices and filesystem tools')
class SlotWriterTests(unittest.TestCase):
    def run_command(self, *args, input=None):
        return subprocess.run([str(a) for a in args], input=input, text=True,
                              capture_output=True, check=True).stdout.strip()

    def digest(self, path):
        with Path(path).open('rb') as stream:
            return hashlib.file_digest(stream, 'sha256').hexdigest()

    def fixture_root(self, root, board, uploaded=False):
        for name in ('etc/config','etc/dropbear','etc/one-kvm-image','root','www','usr/bin',
                     'usr/libexec','lib/modules/6.12.fixture'):
            (root/name).mkdir(parents=True, exist_ok=True)
        boot_fs = upgrade.PROFILES[board]['boot_fs']
        (root/'etc/fstab').write_text('UUID=fixture / btrfs defaults 0 0\nLABEL=BOOT /boot ' + boot_fs + ' defaults 0 2\n')
        (root/'etc/config/fstab').write_text(
            "config global\n option anon_mount '0'\n"
            "config mount\n option target '/boot'\n option label 'BOOT'\n option enabled '1'\n"
            "config mount 'other'\n option target '/mnt/other'\n option uuid 'unrelated'\n")
        (root/'etc/shadow').write_text('root:factory-password-hash\n' if uploaded else 'root:user-password-hash\n')
        (root/'etc/config/network').write_text('factory-network\n' if uploaded else 'user-network\n')
        (root/'etc/dropbear/dropbear_ed25519_host_key').write_bytes(b'user-ssh-key' if not uploaded else b'factory-key')
        if not uploaded:
            (root/'etc/one-kvm-image/eth0.mac').write_text('02:00:11:22:33:44\n')
        for name in ('usr/bin/one-kvm','usr/libexec/one-kvm-upgrade','www/index.html'):
            (root/name).write_bytes(b'new-runtime-fixture' if uploaded else b'old-runtime-fixture')
        (root/'etc/one-kvm-os-release').write_text(json.dumps(identity(board)))
        (root/'root/.todo_rootfs_resize').touch()

    def exercise(self, board, keep=True, emmc=False):
        work = ROOT/'work/upgrade-slot-tests'
        work.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(prefix=board+'-',dir=work) as directory:
            base = Path(directory)
            disk = base/'disk.img'
            profile = upgrade.PROFILES[board]
            gpt = board == 'oec-turbo'
            boot_start, boot_size, root_start = profile['geometry'][-1 if emmc else 0]
            with disk.open('wb') as stream:
                stream.truncate((root_start+2048+128+int(gpt))*upgrade.MIB)
            partition_type = '0fc63daf-8483-4772-8e79-3d69d8477de4' if gpt else '83'
            boot_type = partition_type if gpt else f'{profile["fat_types"][0]:x}'
            self.run_command('sfdisk',disk,input=(
                ('label: gpt\n' if gpt else 'label: dos\nlabel-id: 0x12345678\n') +
                f'start={boot_start*2048},size={boot_size*2048},type={boot_type}\n'
                f'start={root_start*2048},size={1024*2048},type={partition_type}\n'
                f'start={(root_start+1024)*2048},size={1024*2048},type={partition_type}\n'
                f'start={(root_start+2048)*2048},size={128*2048},type={partition_type}\n'))
            loop = loop_devices.attach(disk)
            mounts = []
            try:
                p1,p2,p3,p4 = map(str, loop_devices.partition_nodes(loop,numbers=(1,2,3,4)))
                upgrade.check_device_geometry(upgrade.table(disk),board)
                if profile['boot_fs'] == 'ext4':
                    self.run_command('mkfs.ext4', '-F', '-m', '0', '-L', 'BOOT', p1)
                else:
                    self.run_command('mkfs.vfat','-F','16' if board=='onecloud' else '32','-s','8',
                                     '-n','EMMC_BOOT' if emmc else 'BOOT',p1)
                self.run_command('mkfs.btrfs','-f','-m','single',p2)
                self.run_command('mkfs.ext4','-F',p4)
                boot,active,shared = (base/name for name in ('boot','active','shared'))
                for path,dev,fs in ((boot,p1,profile['boot_fs']),(active,p2,'btrfs'),(shared,p4,'ext4')):
                    path.mkdir(); self.run_command('mount','-t',fs,dev,path); mounts.append(path)
                self.fixture_root(active,board)
                (shared/'one-kvm').mkdir()
                (shared/'one-kvm/one-kvm.db').write_bytes(b'persisted-application-data')
                env_name = profile['boot_config']
                (boot/env_name).write_text(environment(board))
                if board == 'orangepi-zero':
                    for name in ('boot.cmd', 'boot.scr'):
                        shutil.copyfile(ROOT/'tests/fixtures/orangepi-zero'/name, boot/name)
                (boot/'u-boot-keep.bin').write_bytes(b'old-bootloader-file')
                old_extlinux = None
                if board in ('onecloud-pro', 'oec-turbo'):
                    (boot/'extlinux').mkdir()
                    old_extlinux = 'LABEL One-KVM\n' + ''.join('  ' + k + ' ' + v + '\n' for k,v in upgrade.parse_env(environment(board)).items())
                    (boot/'extlinux/extlinux.conf').write_text(old_extlinux)
                self.run_command('mount','-o','remount,ro',active)
                self.run_command('sync')
                active_digest = self.digest(p2)
                with disk.open('rb') as stream:
                    reserved = stream.read(boot_start*upgrade.MIB)
                uploaded = base/'uploaded'
                self.fixture_root(uploaded,board,uploaded=True)
                uploaded_boot = base/'uploaded-boot'
                (uploaded_boot/'dtb'/profile['dtb_platform']).mkdir(parents=True)
                (uploaded_boot/'zImage').write_bytes(b'new-kernel-fixture'*256)
                write_initramfs(uploaded_boot/'uInitrd', 'arm' if identity(board)['arch'] == 'arm' else 'arm64')
                dtb = 'dtb/'+profile['dtb_platform']+'/'+profile['dtb']
                (uploaded_boot/dtb).write_bytes(b'board-specific-dtb:'+board.encode())
                payloads = ['zImage','uInitrd',dtb]
                if board == 'orangepi-zero':
                    for name in ('boot.cmd', 'boot.scr'):
                        shutil.copyfile(ROOT/'tests/fixtures/orangepi-zero'/name, uploaded_boot/name)
                    (uploaded_boot/'armbianEnv.txt').write_text(environment(board))
                    (uploaded_boot/'.next').touch()
                    for name in upgrade.sunxi.OVERLAYS:
                        path = uploaded_boot/name
                        path.parent.mkdir(parents=True, exist_ok=True)
                        path.write_bytes(b'matching-overlay-fixture:' + name.encode())
                    payloads = list(upgrade.sunxi.PAYLOAD_FILES)
                if board=='onecloud':
                    self.run_command('mkimage','-A','arm','-O','linux','-T','kernel','-C','none',
                                     '-a','0x00208000','-e','0x00208000','-d',uploaded_boot/'zImage',uploaded_boot/'uImage')
                    payloads.append('uImage')
                info = identity(board)
                info['boot_payload']={name:self.digest(uploaded_boot/name) for name in payloads}
                (uploaded/'etc/one-kvm-os-release').write_text(json.dumps(info))
                jobs = shared/'firmware/jobs'; jobs.mkdir(parents=True)
                job = jobs/('a'*24); job.mkdir()
                dev = dict(root=p2,target=p3,slot=2,slot_size=1024*upgrade.MIB,boot=str(boot),
                           shared=str(shared),identity=identity(board),target_mounts=[],
                           env=environment(board),extlinux=old_extlinux)
                upgrade.write_slot(dev,job,uploaded_boot,uploaded,keep,config_source=active)
                self.assertEqual(self.digest(p2),active_digest,'active rootfs changed')
                with disk.open('rb') as stream:
                    self.assertEqual(stream.read(boot_start*upgrade.MIB),reserved,'reserved disk bytes changed')
                self.assertEqual((shared/'one-kvm/one-kvm.db').read_bytes(),b'persisted-application-data')
                self.assertEqual((boot/'u-boot-keep.bin').read_bytes(),b'old-bootloader-file')
                parse = upgrade.sunxi.parse_env if board == 'orangepi-zero' else upgrade.parse_env
                env = parse((boot/env_name).read_text())
                # Slot switching references the installed Btrfs UUID, not the disk ID.
                if board == 'orangepi-zero':
                    self.assertEqual(env['rootdev'], 'UUID=' + self.run_command('blkid', '-s', 'UUID', '-o', 'value', p3))
                    upgrade.sunxi.validate_boot(boot, upgrade.sha)
                    for name in ('boot.cmd', 'boot.scr'):
                        self.assertEqual((boot/name).read_bytes(), (ROOT/'tests/fixtures/orangepi-zero'/name).read_bytes())
                    kernel_path = env['prefix'] + 'zImage'
                    for name in upgrade.sunxi.STAGED_FILES:
                        self.assertEqual((boot/env['prefix'].lstrip('/')/name).read_bytes(), (uploaded_boot/name).read_bytes())
                else:
                    self.assertIn('root=UUID=' + self.run_command('blkid', '-s', 'UUID', '-o', 'value', p3), env['APPEND'])
                    kernel_path = env['LINUX']
                self.assertEqual((boot/kernel_path.lstrip('/')).read_bytes(),(uploaded_boot/profile['kernel']).read_bytes())
                if board in ('onecloud-pro', 'oec-turbo'):
                    self.assertEqual(upgrade.extlinux_values((boot/'extlinux/extlinux.conf').read_text()),env)
                installed = base/'installed'; installed.mkdir()
                self.run_command('mount','-t','btrfs','-o','ro,rescue=nologreplay',p3,installed); mounts.append(installed)
                self.assertEqual((installed/'etc/shadow').read_text(),'root:user-password-hash\n')
                self.assertEqual((installed/'etc/dropbear/dropbear_ed25519_host_key').read_bytes(),b'user-ssh-key')
                self.assertEqual((installed/'etc/config/network').read_text(),'user-network\n' if keep else 'factory-network\n')
                self.assertEqual((installed/'etc/one-kvm-image/eth0.mac').read_text(),'02:00:11:22:33:44\n')
                self.assertTrue((installed/'.snapshots/etc-000').is_dir())
                self.assertFalse((installed/'root/.todo_rootfs_resize').exists())
                self.assertIn(self.run_command('blkid','-s','UUID','-o','value',p3),(installed/'etc/fstab').read_text())
                uci = ('uci','-c',installed/'etc/config','-t',base/'uci-deltas')
                (base/'uci-deltas').mkdir()
                self.assertEqual(self.run_command(*uci,'get','fstab.one_kvm_boot.uuid'),
                                 self.run_command('blkid','-s','UUID','-o','value',p1))
                self.assertEqual(self.run_command(*uci,'get','fstab.one_kvm_boot.fstype'),profile['boot_fs'])
                mount_config = self.run_command(*uci,'show','fstab')
                self.assertEqual(mount_config.count(".target='/boot'"),1)
                self.assertNotIn(".label='BOOT'",mount_config)
                self.assertEqual(self.run_command(*uci,'get','fstab.other.uuid'),'unrelated')
                # Simulate the next boot's identity; execute actual boot-result cleanup.
                (job/'image.img').write_bytes(b'discarded-upload')
                state = shared/'firmware/status.json'
                state.write_text(json.dumps(dict(phase='rebooting',target=p3,job_id=job.name)))
                newdev = dict(dev,root=p3,slot=3,env=(boot/env_name).read_text())
                with patch.object(upgrade,'device',return_value=newdev), patch.object(upgrade,'STATE',state), patch.object(upgrade,'JOBS',jobs):
                    upgrade.main(['boot-check'])
                self.assertEqual(json.loads(state.read_text())['phase'],'booted')
                self.assertFalse((job/'image.img').exists())
                self.assertTrue((job/(Path(env_name).stem + '.before.txt')).exists())
            finally:
                for path in reversed(mounts):
                    subprocess.run(['umount',str(path)],check=True,capture_output=True)
                loop_devices.detach(loop,disk)

    def test_n1_usb_slot_upgrade(self):
        self.exercise('n1')

    def test_orangepi_zero_armbian_ext4_slot_upgrade(self):
        self.exercise('orangepi-zero')

    def test_orangepi_zero_reset_network_preserves_password_and_shared(self):
        self.exercise('orangepi-zero', keep=False)

    def test_onecloud_emmc_slot_upgrade(self):
        self.exercise('onecloud',emmc=True)

    def test_onecloud_reset_network_keeps_mac_password_and_shared(self):
        self.exercise('onecloud',keep=False)

    def test_pro_v12_emmc_slot_upgrade(self):
        self.exercise('onecloud-pro',emmc=True)

    def test_oect_gpt_ext4_boot_slot_upgrade(self):
        self.exercise('oec-turbo')

    def test_oect_reset_network_keeps_password_mac_and_shared(self):
        self.exercise('oec-turbo',keep=False)


if __name__=='__main__':
    unittest.main()
