#!/usr/bin/env python3
"""Split verified original boot resources from local pinned checkouts and imports."""
import argparse
import copy
import json
import os
from pathlib import Path
import shutil
import subprocess
import tarfile
import tempfile

from original_resources import ROOT, SUNXI_KERNEL_INPUTS, checked_file, digest, index


def portable_table(table):
    table = copy.deepcopy(table)
    table.pop('device', None)
    for part in table['partitions']:
        part.pop('node', None)
    return table


def file_record(path):
    return {'sha256': digest(path), 'size': path.stat().st_size}


def bundle(output, name, files, provenance):
    path = output / (name + '.tar.xz')
    records = {name: file_record(source) for name, source in files.items()}
    with tarfile.open(path, 'w:xz', preset=9) as stream:
        for name, source in sorted(files.items()):
            member = tarfile.TarInfo(name)
            member.size = source.stat().st_size
            member.mode = 0o755 if source.stat().st_mode & 0o111 else 0o644
            with source.open('rb') as content:
                stream.addfile(member, content)
    return {'path': path.name, **file_record(path), 'files': records, 'source': provenance}


def collect(args):
    output = args.output
    output.mkdir(parents=True, exist_ok=False)
    lock = json.loads((ROOT / 'config/upstreams.lock.json').read_text())
    selected = {
        'ophub_openwrt': ['LICENSE', *['make-openwrt/openwrt-files/' + name for name in (
            'platform-files/amlogic/rootfs/etc/inittab', 'common-files/etc/model_database.conf',
            'common-files/usr/sbin/openwrt-tf')]],
        'luci_amlogic': ['LICENSE', 'luci-app-amlogic/root/usr/sbin/openwrt-install-amlogic',
                        'luci-app-amlogic/root/usr/sbin/openwrt-backup'],
        'ophub_armbian': ['LICENSE', *['build-armbian/armbian-files/platform-files/amlogic/bootfs/' + name for name in (
            'boot.cmd', 'boot.scr', 's905_autoscript.cmd', 's905_autoscript', 'aml_autoscript.cmd',
            'aml_autoscript', 'emmc_autoscript.cmd', 'emmc_autoscript', 'boot-emmc.cmd', 'boot-emmc.scr', 'boot-emmc.ini')]],
        'uboot': ['LICENSE', 'u-boot/amlogic/bootloader/u-boot-2015-phicomm-n1.bin',
                  'u-boot/amlogic/overload/u-boot-n1.bin', 'u-boot/amlogic/overload/u-boot-zyxq.bin'],
        'firmware': ['LICENSE', *['firmware/brcm/' + name for name in (
            'brcmfmac43455-sdio.bin', 'brcmfmac43455-sdio.phicomm,n1.bin',
            'brcmfmac43455-sdio.phicomm,n1.txt', 'brcmfmac43455-sdio.txt', 'brcmfmac43455-sdio.clm_blob')]],
    }
    result = {'schema_version': 1, 'sources': {}, 'files': {}, 'bundles': {}}
    for key, names in selected.items():
        source = args.workspace / 'sources' / key
        commit = subprocess.check_output(['git', '-C', source, 'rev-parse', 'HEAD'], text=True).strip()
        dirty = subprocess.check_output(['git', '-C', source, 'status', '--porcelain'], text=True).strip()
        if commit != lock['sources'][key]['commit'] or dirty:
            raise ValueError('Expected a pristine pinned checkout: ' + key)
        result['sources'][key] = lock['sources'][key]
        for name in names:
            original = source / name
            relative = 'upstream/' + key + '/' + name
            target = output / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(original, target)
            result['files'][relative] = file_record(target)
    binaries = {name: output / name for name in result['files']
                if name.endswith('.bin') and result['files'][name]['size'] > 65536}
    result['bundles']['upstream-binaries'] = bundle(output, 'upstream-binaries', binaries,
        {'repositories': ['uboot', 'firmware'], 'versions': 'sources in manifest.json'})
    for name, path in binaries.items():
        result['files'][name]['bundle'] = 'upstream-binaries'
        path.unlink()
    # Keep the existing checked boot and kernel inputs for the Zero.
    bundled = index()['bundles']
    for name in (SUNXI_KERNEL_INPUTS, 'orangepi-zero-armbian'):
        record = bundled[name]
        shutil.copyfile(checked_file(record['path'], record), output / record['path'])
        result['bundles'][name] = record
    with tempfile.TemporaryDirectory(prefix='original-resource-metadata-') as temporary:
        temporary = Path(temporary)
        oect = json.loads((args.oect_export / 'export.json').read_text())
        loader = copy.deepcopy(oect['rockchip_bootloader'])
        original = args.oect_export / Path(loader['path']).name
        board = json.loads((ROOT / 'config/boards/oec-turbo.json').read_text())
        if digest(original) != loader['sha256'] or oect['source']['sha256'] != board['reference_image_sha256']:
            raise ValueError('OECT original resource checksum differs')
        loader['path'] = original.name
        loader['partition_table'] = portable_table(loader['partition_table'])
        loader['source_sha256'] = oect['source']['sha256']
        meta = temporary / 'loader.json'
        meta.write_text(json.dumps(loader, indent=2) + '\n')
        result['bundles']['oec-turbo-loader'] = bundle(output, 'oec-turbo-loader',
            {'loader.json': meta, original.name: original},
            {'filename': oect['source'].get('filename') or Path(oect['source']['path']).name,
             'image_sha256': oect['source']['sha256']})
        burn = json.loads((ROOT / 'config/burn/onecloud.json').read_text())
        burn_files = {}
        for item in burn['items'].values():
            if 'sha256' not in item:
                continue
            original = args.burn_assets / item['file']
            if digest(original) != item['sha256']:
                raise ValueError('OneCloud burn resource checksum differs')
            burn_files[original.name] = original
        for name, expected in [('commands.txt', burn['commands_sha256']),
                               (burn['aml_tool']['filename'], burn['aml_tool']['sha256'])]:
            original = args.burn_assets / name
            if digest(original) != expected:
                raise ValueError('OneCloud burn tool/commands checksum differs')
            burn_files[name] = original
        result['bundles']['onecloud-burn'] = bundle(output, 'onecloud-burn', burn_files, burn['template'])
    (output / 'manifest.json').write_text(json.dumps(result, indent=2) + '\n')
    sums = {**{name: item for name, item in result['files'].items() if 'bundle' not in item},
            **{item['path']: item for item in result['bundles'].values()}}
    sums['manifest.json'] = file_record(output/'manifest.json')
    (output / 'sha256sums').write_text(''.join(item['sha256'] + '  ' + name + '\n' for name, item in sorted(sums.items())))
    print(json.dumps({'files': len(result['files']), 'bundles': len(result['bundles']),
                      'stored_bytes': sum(item['size'] for item in sums.values())}, indent=2))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--workspace', required=True, type=Path)
    parser.add_argument('--oect-export', required=True, type=Path)
    parser.add_argument('--burn-assets', required=True, type=Path)
    parser.add_argument('--output', type=Path, default=ROOT/'resources')
    args = parser.parse_args()
    destination = args.output.resolve()
    if destination.exists():
        parser.error('output already exists; use a new directory')
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='.original-resource-import-', dir=destination.parent) as temporary:
        args.output = Path(temporary)/'resources'
        collect(args)
        os.rename(args.output, destination)
