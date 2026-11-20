#!/usr/bin/env python3
"""Import the locked OECT reference kernel, modules, DTB and loader bytes."""
import argparse
import gzip
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import tarfile
import tempfile

from board_profiles import load_board
import loop_devices


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def import_kernel(image, output):
    board = load_board('oec-turbo')
    source_sha = digest(image)
    if source_sha != board['reference_image_sha256']:
        raise ValueError('OECT reference image SHA256 differs from the locked input')
    release = board['kernel_version'] + board['kernel_localversion']
    table = json.loads(subprocess.check_output(['sfdisk', '--json', str(image)]))['partitiontable']
    if table['label'] != 'gpt' or len(table['partitions']) != 2:
        raise ValueError('Expected the OECT reference two-partition GPT')
    output.mkdir(parents=True, exist_ok=False)
    prefix = output / 'rockchip-loader-prefix.bin'
    with image.open('rb') as src, prefix.open('xb') as dst:
        for _ in range(board['bootfs_start_mib']):
            data = src.read(1024 * 1024)
            if len(data) != 1024 * 1024:
                raise ValueError('Truncated reference loader')
            if any(data):
                dst.write(data)
            else:
                dst.seek(len(data), 1)
        dst.truncate()
    record = dict(board=board['id'], architecture=board['architecture'],
                  kernel_name=release, kernel_version=board['kernel_version'],
                  source=dict(filename=image.name, sha256=source_sha),
                  rockchip_bootloader=dict(path=prefix.name, sha256=digest(prefix), partition_table=table),
                  archives={})
    loop, mounted = None, []
    try:
        loop = loop_devices.attach(image, readonly=True)
        p1, p2 = loop_devices.partition_nodes(loop)
        with tempfile.TemporaryDirectory(prefix='import-oect-', dir=output) as directory:
            work = Path(directory)
            boot, root, dtbs = (work / name for name in ('boot', 'root', 'dtbs'))
            for path in (boot, root, dtbs):
                path.mkdir()
            for device, path in ((p1, boot), (p2, root)):
                subprocess.run(['mount', '-t', 'ext4', '-o', 'ro,noload', str(device), str(path)], check=True)
                mounted.append(path)
            config = (boot / ('config-' + release)).read_text()
            for option in ('BLK_DEV_INITRD', 'RD_GZIP', 'DEVTMPFS', 'EXT4_FS', 'BTRFS_FS',
                           'MMC_DW_ROCKCHIP', 'MMC_SDHCI_OF_DWCMSHC', 'DWMAC_ROCKCHIP',
                           'ROCKCHIP_MPP_SERVICE', 'USB_DWC3', 'USB_XHCI_HCD', 'USB_STORAGE'):
                if f'CONFIG_{option}=y\n' not in config:
                    raise ValueError('Reference kernel lacks built-in ' + option)
            modules = root / 'lib/modules'
            if not (modules / release / 'modules.builtin').is_file():
                raise ValueError('Reference modules do not match the kernel')
            original = boot / 'dtb/rockchip/rk3566-onethingcloud-oec.dtb'
            dtb = dtbs / board['dtb']
            shutil.copyfile(original, dtb)
            subprocess.run(['fdtput', '-t', 's', str(dtb), '/usb@fcc00000', 'dr_mode', 'peripheral'], check=True)
            host = subprocess.check_output(['fdtget', '-t', 's', str(dtb), '/usb@fd000000', 'dr_mode'], text=True).strip()
            if host != 'host':
                raise ValueError('OECT USB host controller must remain host')
            record['board_dtb'] = dict(name=board['dtb'], source_sha256=digest(original), sha256=digest(dtb),
                                       changes=[dict(node='/usb@fcc00000', property='dr_mode', value='peripheral')])
            record['image_sha256'] = digest(boot / 'Image')
            payload = work / 'boot-payload'
            payload.mkdir()
            shutil.copyfile(boot / 'Image', payload / ('vmlinuz-' + release))
            for name in ('config', 'System.map'):
                shutil.copyfile(boot / (name + '-' + release), payload / (name + '-' + release))
            # Assemble builds the actual rootfs-specific UUID initramfs.
            for kind, source, filename in (
                    ('boot', payload, f'boot-{release}.tar.gz'),
                    ('dtb', dtbs, f'dtb-rockchip-{release}.tar.gz'),
                    ('modules', modules, f'modules-{release}.tar.gz')):
                path = output / filename
                with tarfile.open(path, 'w:gz', dereference=False) as archive:
                    for child in sorted(source.iterdir()):
                        if kind == 'modules' and child.name != release:
                            continue
                        def clean(member):
                            if member.name.endswith('/build') or member.name.endswith('/source'):
                                return None
                            member.uid = member.gid = 0
                            member.uname = member.gname = 'root'
                            return member
                        archive.add(child, arcname=child.name, filter=clean)
                record['archives'][kind] = dict(path=path.name, sha256=digest(path))
                print('Exported', kind, path, flush=True)
            for path in reversed(mounted):
                subprocess.run(['umount', str(path)], check=True)
            mounted = []
    finally:
        for path in reversed(mounted):
            subprocess.run(['umount', str(path)], check=True)
        if loop:
            loop_devices.detach(loop, image)
    (output / 'export.json').write_text(json.dumps(record, indent=2) + '\n')
    items = [record['rockchip_bootloader'], *record['archives'].values()]
    (output / 'sha256sums').write_text(''.join(item['sha256'] + '  ' + Path(item['path']).name + '\n' for item in items))
    return record


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--image', required=True, type=Path)
    parser.add_argument('--output', required=True, type=Path)
    args = parser.parse_args()
    result = import_kernel(args.image.resolve(), args.output.resolve())
    print('OECT kernel imported:', result['kernel_name'])
