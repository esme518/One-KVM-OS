#!/usr/bin/env python3
"""Export one x86 installation/upgrade IMG plus QCOW2 and VMDK conversions."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess
import importlib.util
import shutil
import sys
import tempfile
import os
from stage_files import stage
from board_profiles import load_board

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'make-openwrt/openwrt-files/common-files/usr/lib'))
import one_kvm_vm as vm
from one_kvm_disk import read_gpt


def run(*args, **kwargs):
    return subprocess.run([str(arg) for arg in args], check=True, **kwargs)


def assemble(workspace, output, version):
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._+-]*', version):
        raise ValueError('Invalid OS version')
    source = workspace / 'build/openwrt/bin/targets/x86/64/openwrt-x86-64-generic-ext4-combined-efi.img'
    if not source.is_file():
        raise ValueError('Build the x86/64 ext4 combined EFI image first')
    output.mkdir(parents=True, exist_ok=False)
    name = 'one-kvm-os_vm_x86_64_' + version
    # The native two-partition image is only a staging file. Distribute the
    # complete disk image for both installation and firmware upgrades.
    base_image = output / '.rootfs-stage.img'
    run('cp', '--sparse=always', source, base_image)
    with base_image.open('r+b') as stream:
        stream.truncate(vm.UPGRADE_BYTES)
    run('sgdisk', '-e', base_image)
    vm.geometry(read_gpt(base_image, allow_vm=True))
    loop = subprocess.check_output(['losetup', '--find', '--show', '--partscan', str(base_image)], text=True).strip()
    try:
        run('udevadm', 'settle')
        # Each release needs distinct filesystem IDs so block hotplug cannot
        # mistake the read-only uploaded BOOT loop for the installed BOOT.
        run('fatlabel', '-i', loop+'p1', os.urandom(4).hex())
        run('tune2fs', '-U', 'random', loop+'p2')
        with tempfile.TemporaryDirectory(prefix='one-kvm-vm-') as directory:
            boot, root = Path(directory)/'boot', Path(directory)/'root'
            boot.mkdir(); root.mkdir()
            run('mount', '-t', 'vfat', loop+'p1', boot)
            try:
                run('mount', '-t', 'ext4', loop+'p2', root)
                try:
                    board = load_board('vm')
                    stage(root, board)
                    kernel_dirs = list((root/'lib/modules').iterdir())
                    if len(kernel_dirs) != 1:
                        raise ValueError('Expected one VM kernel module directory')
                    kernel = kernel_dirs[0].name
                    payload = hashlib.sha256((boot/'boot/vmlinuz').read_bytes()).hexdigest()
                    release = dict(board='vm', arch='x86_64', platform='x86', version=version,
                        kernel=kernel, upgrade_engine=vm.ENGINE, layout_version=1, layout=vm.LAYOUT,
                        ota_enabled=True, remote_ota_capable=True, remote_ota_enabled=True, upload_upgrade=True,
                        boot_payload={'boot/vmlinuz':payload})
                    (root/'etc/one-kvm-os-release').write_text(json.dumps(release,indent=2)+'\n')
                    boot_uuid = subprocess.check_output(['blkid','-p','-s','UUID','-o','value',loop+'p1'],text=True).strip()
                    root_uuid = subprocess.check_output(['blkid','-p','-s','UUID','-o','value',loop+'p2'],text=True).strip()
                    (root/'etc/fstab').write_text(f'UUID={root_uuid} / ext4 defaults 0 1\nUUID={boot_uuid} /boot vfat defaults 0 2\n')
                    (root/'etc/config/fstab').write_text("config global\n\toption anon_mount '0'\nconfig mount 'one_kvm_boot'\n\toption target '/boot'\n\toption uuid '"+boot_uuid+"'\n\toption fstype 'vfat'\n\toption enabled '1'\n")
                    spec = importlib.util.spec_from_file_location('vm_luci', ROOT/'make-openwrt/scripts/prepare-luci.py')
                    luci = importlib.util.module_from_spec(spec); spec.loader.exec_module(luci)
                    luci.menu(root, True)
                    luci.wireless_menu(root)
                    link = root/'etc/rc.d/S99one-kvm-upgrade-health'
                    link.unlink(missing_ok=True); link.symlink_to('../init.d/one-kvm-upgrade-health')
                    (boot/'boot/grub/grub.cfg').write_text(vm.grub(boot_uuid, read_gpt(base_image,allow_vm=True)['partitions'][1]['partuuid']))
                    run('sync', '-f', root); run('sync', '-f', boot)
                finally:
                    run('umount', root)
            finally:
                run('umount', boot)
    finally:
        run('losetup', '-d', loop)
    raw = output / (name + '.img')
    run('cp', '--sparse=always', base_image, raw)
    base_image.unlink()
    with raw.open('r+b') as stream:
        stream.truncate(vm.DISK_BYTES)
    run('sgdisk', '-e', '-a', '2048', '-n', f'3:{vm.SPARE_START//512}:+1024M', '-t', '3:8300', '-c', '3:ROOTFS2', raw)
    run('sgdisk', '-a', '2048', '-n', f'4:{vm.DATA_START//512}:0', '-t', '4:8300', '-c', '4:ONEKVM_DATA', raw)
    vm.geometry(read_gpt(raw, allow_vm=True), installed=True)
    loop = subprocess.check_output(['losetup','--find','--show','--partscan',str(raw)],text=True).strip()
    try:
        run('udevadm','settle')
        run('mkfs.ext4','-F','-m','0','-L','ROOTFS2',loop+'p3')
        run('mkfs.ext4','-F','-m','0','-L','ONEKVM_DATA',loop+'p4')
    finally:
        run('losetup','-d',loop)
    run('sgdisk', '-v', raw)
    formats = [('qcow2', []), ('vmdk', ['-o', 'subformat=monolithicSparse,compat6'])]
    artifacts = [raw]
    for fmt, options in formats:
        target = output / (name + '.' + fmt)
        run('qemu-img', 'convert', '-f', 'raw', '-O', fmt, *options, raw, target)
        artifacts.append(target)
    run('xz', '-9', '-T2', '-k', raw)
    artifacts.append(raw.with_suffix('.img.xz'))
    record = {'board': 'vm', 'architecture': 'x86_64', 'version': version,
              'boot': ['bios', 'uefi'], 'virtual_disk_size': 4 * 1024**3,
              'ota_enabled': True, 'img_usage': ['installation', 'firmware-upgrade'],
              'upgrade_artifact': raw.with_suffix('.img.xz').name,
              'upgrade_engine':vm.ENGINE, 'layout':vm.LAYOUT,
              'kernel':kernel, 'rootfs_slots':2, 'hardware_verified': False, 'artifacts': []}
    manifest = workspace / 'one-kvm-musl-manifest.json'
    record['application'] = json.loads(manifest.read_text())
    sums = []
    for path in artifacts:
        with path.open('rb') as stream:
            digest = hashlib.file_digest(stream, 'sha256').hexdigest()
        sums.append(digest + '  ' + path.name)
        record['artifacts'].append({'file': path.name, 'size': path.stat().st_size, 'sha256': digest})
    (output / 'image-manifest.json').write_text(json.dumps(record, indent=2) + '\n')
    (output / 'sha256sums').write_text('\n'.join(sums) + '\n')
    return record


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--workspace', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--os-version', required=True)
    args = parser.parse_args()
    print(json.dumps(assemble(args.workspace.resolve(), args.output.resolve(), args.os_version), indent=2))
