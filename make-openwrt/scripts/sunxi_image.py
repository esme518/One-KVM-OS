"""Preserve the official Armbian Zero loader and boot script for OpenWrt."""
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import tarfile

from board_profiles import load_board

MIB = 1024 * 1024
BOOT_START = 4 * MIB
# The locked original U-Boot loads zImage at 0x42000000 and FDT at 0x43000000.
KERNEL_LOAD_LIMIT = 16 * MIB
ASSETS = ('boot.cmd', 'boot.scr', 'boot.bmp', '.next', 'armbianEnv.txt')


def digest(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def preserved_digest(data):
    """Hash every original prefix byte except the four MBR partition entries."""
    return hashlib.sha256(data[:446] + data[510:]).hexdigest()


def export_reference(reference, output):
    record = json.loads((reference / 'reference.json').read_text())
    board = load_board('orangepi-zero')
    if record['board'] != board['id'] or record['source_sha256'] != board['reference_image_sha256']:
        raise ValueError('Armbian reference identity differs')
    for field in ('prefix', 'assets'):
        item = record[field]
        source = reference / item['path']
        if digest(source) != item['sha256']:
            raise ValueError('Armbian reference artifact checksum differs: ' + field)
        if field == 'prefix':
            item['preserved_sha256'] = preserved_digest(source.read_bytes())
        if source.resolve() != (output / source.name).resolve():
            shutil.copyfile(source, output / source.name)
        item['path'] = source.name
    return record


def create(image, kernel, board, root_size_mib, kernel_dir):
    record = kernel['armbian_reference']
    if record['board'] != board['id'] or record['source_sha256'] != board['reference_image_sha256']:
        raise ValueError('Armbian reference identity differs')
    prefix = Path(kernel_dir) / record['prefix']['path']
    if digest(prefix) != record['prefix']['sha256'] or prefix.stat().st_size != BOOT_START:
        raise ValueError('Armbian loader prefix checksum or size differs')
    data = prefix.read_bytes()
    if data[8196:8204] != b'eGON.BT0':
        raise ValueError('Invalid Armbian SPL header')
    with image.open('xb') as target:
        target.write(data)
        target.truncate((4 + board['bootfs_size_mib'] + root_size_mib) * MIB)
    disk_id = record['partition_table']['id']
    table = (f'label: dos\nlabel-id: {disk_id}\nunit: sectors\n'
             f'start=8192, size={board["bootfs_size_mib"] * 2048}, type=83, bootable\n'
             f'size={root_size_mib * 2048}, type=83\n')
    subprocess.run(['sfdisk', '--wipe', 'never', '--wipe-partitions', 'never', str(image)],
                   input=table.encode(), check=True)
    # Only the four MBR partition entries may differ, including after sfdisk.
    with image.open('rb') as stream:
        actual = stream.read(BOOT_START)
    if actual[:446] != data[:446] or actual[510:] != data[510:]:
        raise ValueError('Armbian SPL/U-Boot or reserved bytes changed')
    return disk_id.removeprefix('0x') + '-02'


def prepare_boot(boot, kernel, kernel_dir, board, root_uuid):
    reference = kernel['armbian_reference']
    asset = Path(kernel_dir) / reference['assets']['path']
    if digest(asset) != reference['assets']['sha256']:
        raise ValueError('Armbian boot asset checksum differs')
    with tarfile.open(asset) as stream:
        if set(stream.getnames()) != set(ASSETS):
            raise ValueError('Unexpected Armbian boot assets')
        for entry in stream.getmembers():
            if not entry.isfile():
                raise ValueError('Armbian boot asset must be a regular file')
        stream.extractall(boot, filter='data')
    for name, expected in reference['boot_files'].items():
        if digest(boot / name) != expected:
            raise ValueError('Armbian boot file checksum differs: ' + name)
    env = boot / 'armbianEnv.txt'
    values = dict(line.split('=', 1) for line in env.read_text().splitlines() if '=' in line and not line.startswith('#'))
    values.update(rootdev='UUID=' + root_uuid, rootfstype='btrfs',
                  fdtfile=board['dtb'], console='serial',
                  extraargs='rw rootflags=compress=zstd:6 net.ifnames=0')
    # Keep the reference overlays: exported DTBOs come from this same kernel build.
    env.write_text(''.join(f'{key}={value}\n' for key, value in values.items()))
    return {name: digest(boot / name) for name in ('boot.cmd', 'boot.scr')}
