"""Assemble Rockchip disks with their original board-specific loaders."""
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import struct
import uuid
from original_resources import materialize

MIB = 1024 * 1024


def create(image, kernel, board, root_size_mib):
    reference = materialize('oec-turbo-loader')
    loader = json.loads((reference / 'loader.json').read_text())
    if (loader['source_sha256'] != board['reference_image_sha256']
            or loader['sha256'] != kernel['rockchip_bootloader']['sha256']):
        raise ValueError('Bundled Rockchip loader differs from the kernel reference')
    prefix = reference / loader['path']
    with prefix.open('rb') as stream:
        if hashlib.file_digest(stream, 'sha256').hexdigest() != loader['sha256']:
            raise ValueError('Rockchip reference bootloader prefix checksum differs')
    if prefix.stat().st_size != board['bootfs_start_mib'] * MIB:
        raise ValueError('Unexpected Rockchip bootloader prefix size')
    table = loader['partition_table']
    boot, root = table['partitions']
    if ((boot['start'], boot['size'], root['start']) !=
            (board['bootfs_start_mib'] * 2048, board['bootfs_size_mib'] * 2048,
             board['rootfs_start_mib'] * 2048)):
        raise ValueError('Reference GPT differs from board geometry')
    with image.open('xb') as target, prefix.open('rb') as source:
        shutil.copyfileobj(source, target)
        target.truncate((board['rootfs_start_mib'] + root_size_mib + 1) * MIB)
    layout = (f'label: gpt\nlabel-id: {table["id"]}\nunit: sectors\n'
              f'start={boot["start"]}, size={boot["size"]}, type={boot["type"]}, uuid={boot["uuid"]}, name="primary"\n'
              f'start={root["start"]}, size={root_size_mib * 2048}, type={root["type"]}, uuid={root["uuid"]}, name="primary"\n')
    subprocess.run(['sfdisk', '--wipe', 'never', '--wipe-partitions', 'never', str(image)],
                   input=layout.encode(), check=True)
    # GPT metadata occupies the first 34 sectors. Every following loader byte
    # before BOOT must be identical to the known reference, including gaps.
    with image.open('rb') as target, prefix.open('rb') as source:
        target.seek(34 * 512); source.seek(34 * 512)
        while block := source.read(MIB):
            if target.read(len(block)) != block:
                raise ValueError('Rockchip loader bytes changed during GPT assembly')
    return root['uuid']


SEEVE_LOADER = 'seeve-loader-prefix.bin'


def seeve_reference_files(board):
    return {SEEVE_LOADER: board['loader_sha256'], **board['wifi_firmware_sha256']}


def checked_reference(path, expected):
    with path.open('rb') as stream:
        if hashlib.file_digest(stream, 'sha256').hexdigest() != expected:
            raise ValueError(f'Seeve reference checksum differs: {path.name}')
    return path


def export_seeve_reference(reference, output, board):
    record = {}
    for name, expected in seeve_reference_files(board).items():
        source = checked_reference(reference / name, expected)
        target = output / name
        if source.resolve() != target.resolve():
            shutil.copyfile(source, target)
        record[name] = {'path': name, 'sha256': expected}
    return record


def create_seeve(image, kernel, board, root_size_mib, kernel_dir):
    expected = seeve_reference_files(board)
    if kernel['seeve_reference'] != {
            name: {'path': name, 'sha256': checksum} for name, checksum in expected.items()}:
        raise ValueError('Seeve reference does not match the board profile')
    prefix = checked_reference(kernel_dir / SEEVE_LOADER, expected[SEEVE_LOADER])
    boot_start, root_start = board['bootfs_start_mib'], board['rootfs_start_mib']
    boot_size = board['bootfs_size_mib']
    if prefix.stat().st_size != boot_start * MIB or boot_start + boot_size != root_start:
        raise ValueError('Unexpected Seeve loader size or partition geometry')
    disk_id = uuid.uuid4().hex[:8]
    with image.open('xb') as target, prefix.open('rb') as source:
        shutil.copyfileobj(source, target)
        target.truncate((root_start + root_size_mib) * MIB)
    layout = (f'label: dos\nlabel-id: 0x{disk_id}\nunit: sectors\n'
              f'start={boot_start * 2048}, size={boot_size * 2048}, type=83, bootable\n'
              f'start={root_start * 2048}, size={root_size_mib * 2048}, type=83\n')
    subprocess.run(['sfdisk', '--wipe', 'never', '--wipe-partitions', 'never', str(image)],
                   input=layout.encode(), check=True)
    with image.open('rb') as target, prefix.open('rb') as source:
        if target.read(440) != source.read(440):
            raise ValueError('Seeve bootstrap bytes changed during MBR assembly')
        target.seek(512)
        source.seek(512)
        while block := source.read(MIB):
            if target.read(len(block)) != block:
                raise ValueError('Seeve loader bytes changed during MBR assembly')
    return disk_id + '-02'


def verify_seeve_dtb(dtb):
    route = '/display-subsystem/route/route-hdmi'
    vopb_hdmi = '/vop@ff900000/port/endpoint@2'
    try:
        connection = subprocess.check_output(
            ['fdtget', '-t', 'x', str(dtb), route, 'connect'],
            text=True, stderr=subprocess.DEVNULL).strip()
        endpoint = subprocess.check_output(
            ['fdtget', '-t', 'x', str(dtb), vopb_hdmi, 'phandle'],
            text=True, stderr=subprocess.DEVNULL).strip()
    except subprocess.CalledProcessError as exc:
        raise ValueError('Seeve DTB has no HDMI route; rebuild and export the kernel') from exc
    if connection != endpoint:
        raise ValueError('Seeve DTB HDMI route does not point to the VOPB HDMI endpoint')

    for node in ('/vdpu@ff650400', '/vepu@ff650000'):
        try:
            rates = subprocess.check_output(
                ['fdtget', '-t', 'u', str(dtb), node, 'rockchip,normal-rates'],
                text=True, stderr=subprocess.DEVNULL).split()
        except subprocess.CalledProcessError as exc:
            raise ValueError(f'Seeve DTB lacks VPU clock rates for {node}; rebuild and export the kernel') from exc
        if rates != ['338000000', '0']:
            raise ValueError(f'Seeve DTB must request 338 MHz on the shared VPU clock for {node}')


def prepare_seeve_boot(boot):
    verify_seeve_dtb(boot / 'dtb/rockchip/rk3399-seeve.dtb')
    # Addresses from the reference Armbian U-Boot, including the relocated Image.
    with (boot / 'zImage').open('rb') as image:
        image.seek(16)
        image_size = struct.unpack('<Q', image.read(8))[0]
    if max(image_size, (boot / 'zImage').stat().st_size) > 0x06000000 - 0x02200000:
        raise ValueError('Seeve Image overlaps the U-Boot initrd load region')
    text = """setenv env_addr_r 0x09000000
setenv kernel_addr_r 0x02080000
setenv ramdisk_addr_r 0x06000000
setenv fdt_addr_r 0x01f00000
if load ${devtype} ${devnum}:1 ${env_addr_r} /uEnv.txt; then
  env import -t ${env_addr_r} ${filesize}
  setenv bootargs ${APPEND}
  if load ${devtype} ${devnum}:1 ${kernel_addr_r} ${LINUX}; then
    if load ${devtype} ${devnum}:1 ${ramdisk_addr_r} ${INITRD}; then
      if load ${devtype} ${devnum}:1 ${fdt_addr_r} ${FDT}; then
        booti ${kernel_addr_r} ${ramdisk_addr_r} ${fdt_addr_r}
      fi
    fi
  fi
fi
"""
    (boot / 'boot.cmd').write_text(text)
    subprocess.run(['mkimage', '-A', 'arm', '-T', 'script', '-C', 'none',
                    '-n', 'One-KVM Seeve boot', '-d', str(boot / 'boot.cmd'), str(boot / 'boot.scr')], check=True)


def prepare_boot(boot):
    text = '''# One-KVM OECT: load the same UUID-aware payload as extlinux.
setenv env_addr_r 0x32000000
setenv kernel_addr_r 0x34000000
setenv ramdisk_addr_r 0x38000000
setenv fdt_addr_r 0x04080000
if load ${devtype} ${devnum}:1 ${env_addr_r} /uEnv.txt; then
  env import -t ${env_addr_r} ${filesize}
  setenv bootargs ${APPEND}
  if load ${devtype} ${devnum}:1 ${kernel_addr_r} ${LINUX}; then
    if load ${devtype} ${devnum}:1 ${ramdisk_addr_r} ${INITRD}; then
      if load ${devtype} ${devnum}:1 ${fdt_addr_r} ${FDT}; then
        fdt addr ${fdt_addr_r}
        booti ${kernel_addr_r} ${ramdisk_addr_r} ${fdt_addr_r}
      fi
    fi
  fi
fi
'''
    (boot / 'boot.cmd').write_text(text)
    subprocess.run(['mkimage', '-A', 'arm', '-T', 'script', '-C', 'none',
                    '-n', 'One-KVM OECT boot', '-d', str(boot / 'boot.cmd'), str(boot / 'boot.scr')], check=True)
