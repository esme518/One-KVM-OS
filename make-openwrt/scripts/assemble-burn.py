#!/usr/bin/env python3
"""Package OneCloud OpenWrt as an offline Amlogic USB Burning Tool image."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import uuid

import loop_devices
from original_resources import materialize
from root_initramfs import qemu_for_arch
from stage_files import configure_luci

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'make-openwrt/openwrt-files/common-files/usr/lib'))
from one_kvm_boot import validate_initramfs
sys.path.insert(0, str(ROOT / 'tests'))
from verify_image import guest_run
MIB = 1024 * 1024
REPLACED = {'PARTITION:boot:sparse', 'PARTITION:rootfs:sparse'}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def digest(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def run(*args, **kwargs):
    print('[burn] ' + ' '.join(map(str, args)), flush=True)
    return subprocess.run(list(map(str, args)), check=True, **kwargs)


def output_name(value):
    require(isinstance(value, str) and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,159}', value),
            'Invalid burn image filename')
    for suffix in ('.burn.img.xz', '.burn.img', '.img.xz', '.img'):
        if value.endswith(suffix):
            value = value[:-len(suffix)]
            break
    require(value and not value.endswith('.'), 'Invalid burn image filename')
    return value + '.burn.img'


def items(directory):
    result = {}
    for line in (Path(directory) / 'commands.txt').read_text().splitlines():
        fields = line.split(':')
        require(len(fields) == 4, 'Invalid AmlImg command')
        key, name = ':'.join(fields[:3]), fields[3]
        require(key not in result and Path(name).name == name and name not in ('.', '..'),
                'Unsafe or duplicate AmlImg item')
        result[key] = Path(directory) / name
    return result


def check_assets(directory, lock):
    require(digest(Path(directory) / 'commands.txt') == lock['commands_sha256'], 'Burn commands differ from pinned OneCloud template')
    entries = items(directory)
    require(entries.keys() == lock['items'].keys(), 'Unexpected burn item layout')
    for key, entry in entries.items():
        if key not in REPLACED:
            require(entry.is_file() and not entry.is_symlink() and digest(entry) == lock['items'][key]['sha256'],
                    'Board boot payload differs: ' + key)
    return entries


def put(root, name, data, mode=0o644):
    path = Path(root) / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(data)
    path.chmod(mode)


def check_bootloader(entry, lock):
    """The pinned vendor bootloader must stay byte-identical.

    Preserve the known-working vendor bytes, including disk ID and partition
    table. The exact cause of the previous seven-byte failure still requires
    burning logs or UART evidence; byte differences alone do not establish it.
    """
    require(entry.is_file() and not entry.is_symlink(), 'Bootloader item must be a regular file')
    require(digest(entry) == lock['items']['PARTITION:bootloader:normal']['sha256'],
            'Bootloader differs from the pinned OneCloud template')
    return entry


def configure_root(root, boot, root_uuid, boot_uuid, disable_luci):
    info = json.loads((root / 'etc/one-kvm-os-release').read_text())
    require(info['board'] == 'onecloud' and info['arch'] == 'arm', 'Only S805 OneCloud burn images are supported')
    require(info.get('upgrade_engine') == 'one-kvm-ophub-onecloud-v1' and info.get('upload_upgrade') is True,
            'Source image must provide the standard OneCloud upgrade adapter')
    env = (boot / 'uEnv.txt').read_text()
    append = re.findall(r'^APPEND=(.*)$', env, re.M)
    require(len(append) == 1 and len(re.findall(r'(?<!\S)root=\S+', append[0])) == 1, 'Ambiguous boot root')
    require('rootfstype=btrfs' in append[0].split(), 'Source root must use Btrfs')
    # The root reference is the Btrfs filesystem UUID, so slot switching never
    # depends on the disk ID inside the vendor bootloader.
    arguments = re.sub(r'(?<!\S)root=\S+', 'root=UUID=' + root_uuid, append[0])
    (boot / 'uEnv.txt').write_text(re.sub(r'^APPEND=.*$', lambda match: 'APPEND=' + arguments, env, flags=re.M))
    put(root, 'etc/fstab', f'UUID={root_uuid} / btrfs defaults,compress=zstd:6 0 0\nUUID={boot_uuid} /boot vfat defaults 0 2\n')
    put(root, 'etc/config/fstab', "config global\n option auto_mount '1'\n option anon_mount '0'\n option auto_swap '0'\n"
        "config mount 'one_kvm_boot'\n option target '/boot'\n option uuid '" + boot_uuid + "'\n option fstype 'vfat'\n option enabled '1'\n")
    if disable_luci:
        configure_luci(root, False)
    # Identity, upgrade menu, health check and ROOTFS2/SHARED provisioning are
    # inherited unchanged from the ordinary OneCloud image.
    return info


def partition_offsets(image):
    with image.open('rb') as stream:
        header = stream.read(512)
    require(len(header) == 512 and header[510:] == b'\x55\xaa', 'Source must be an assembled DOS disk image')
    parts = []
    for index in (0, 1):
        start, sectors = struct.unpack_from('<II', header, 454 + index * 16)
        parts.append((start * 512, sectors * 512))
    require(parts[0] == (4 * MIB, 256 * MIB) and parts[1][0] == 260 * MIB
            and parts[1][1] >= 1024 * MIB and sum(parts[1]) == image.stat().st_size,
            'Unexpected source image geometry')
    return parts


def assemble(manifest_path, output, template=None, assets=None, aml_tool=None, filename=None, disable_luci=False):
    require(os.geteuid() == 0, 'Burn packaging requires root for disposable loop filesystems')
    lock = json.loads((ROOT / 'config/burn/onecloud.json').read_text())
    source = json.loads(manifest_path.read_text())
    require(source['board'] == 'onecloud', 'Burn format is supported only for S805 OneCloud')
    image = Path(source['image']['path']).resolve()
    require(image.is_file() and digest(image) == source['image']['sha256'], 'Source image SHA256 differs')
    parts = partition_offsets(image)
    if template is None and assets is None:
        assets = materialize('onecloud-burn')
    require(bool(template) != bool(assets), 'Choose one pinned burn template or asset directory')
    tool = Path(aml_tool or (Path(assets or template.parent) / lock['aml_tool']['filename'])).resolve()
    require(tool.is_file() and digest(tool) == lock['aml_tool']['sha256'], 'AmlImg tool differs from pinned version')
    output.mkdir(parents=True, exist_ok=True)
    name = output_name(filename or image.stem)
    final = output / name
    require(not final.exists(), 'Burn output already exists')
    qemu = qemu_for_arch('arm')
    for command in ('mkfs.vfat', 'mkfs.btrfs', 'btrfs', 'mount', 'umount', 'blkid', 'img2simg', 'simg2img'):
        require(shutil.which(command), 'Missing burn packaging tool: ' + command)
    with tempfile.TemporaryDirectory(prefix='onecloud-burn-', dir=output) as temporary:
        work = Path(temporary); pack = work / 'pack'; pack.mkdir()
        if template:
            require(digest(template) == lock['template']['sha256'], 'Burn template differs from pinned S805 reference')
            extracted = work / 'template'
            run(tool, 'unpack', template, extracted)
        else:
            extracted = Path(assets)
        source_items = check_assets(extracted, lock)
        shutil.copyfile(extracted / 'commands.txt', pack / 'commands.txt')
        for key, path in source_items.items():
            if key not in REPLACED:
                shutil.copyfile(path, pack / path.name)
        bootloader = check_bootloader(pack / source_items['PARTITION:bootloader:normal'].name, lock)
        original_bootloader = bootloader.read_bytes()
        vendor_root_bytes = struct.unpack_from('<I', original_bootloader, 474)[0] * 512
        require(2 * parts[1][1] + 129 * MIB <= vendor_root_bytes,
                'Burn layout has insufficient capacity for both root slots and SHARED')
        boot_raw, root_raw = work / 'boot.raw', work / 'root.raw'
        for path, size in ((boot_raw, parts[0][1]), (root_raw, parts[1][1])):
            with path.open('xb') as stream:
                stream.truncate(size)
        root_uuid = str(uuid.uuid4())
        run('mkfs.vfat', '-F', '16', '-s', '8', '-n', 'EMMC_BOOT', boot_raw)
        run('mkfs.btrfs', '-f', '-m', 'single', '-L', 'EMMC_ROOTFS1', '-U', root_uuid, root_raw)
        mounted, loops = [], []
        try:
            source_loop = loop_devices.attach(image, readonly=True); loops.append((source_loop, image))
            nodes = loop_devices.partition_nodes(source_loop)
            targets = []
            for index, (device, fs, opts) in enumerate(((nodes[0], 'vfat', 'ro'), (nodes[1], 'btrfs', 'ro,rescue=nologreplay'))):
                path = work / ('source-' + str(index)); path.mkdir()
                run('mount', '-t', fs, '-o', opts, device, path); mounted.append(path); targets.append(path)
            for path, fs in ((boot_raw, 'vfat'), (root_raw, 'btrfs')):
                loop = loop_devices.attach(path, partitions=False); loops.append((loop, path))
                target = work / ('new-' + fs); target.mkdir()
                options = ['-o', 'compress=zstd:6'] if fs == 'btrfs' else []
                run('mount', '-t', fs, *options, loop, target); mounted.append(target); targets.append(target)
            oldboot, oldroot, boot, root = targets
            validate_initramfs(oldboot / 'uInitrd', 'arm')
            kernel_config = (oldboot / ('config-' + source['kernel'])).read_text()
            for flag in ('BTRFS_FS', 'BLK_DEV_INITRD', 'DEVTMPFS', 'MMC_BLOCK', 'MMC_MESON_MX_SDHC'):
                require('CONFIG_' + flag + '=y\n' in kernel_config, 'Burn kernel requires built-in ' + flag)
            require(json.loads((oldroot / 'etc/one-kvm-os-release').read_text())['board'] == 'onecloud', 'Source board metadata differs')
            app = json.loads((oldroot / 'usr/share/one-kvm/manifest.json').read_text())
            require(digest(oldroot / 'usr/bin/one-kvm') == app['sha256'] == source['application']['sha256'], 'Source application differs')
            for entry in oldboot.iterdir():
                run('cp', '-a', entry, boot)
            run('btrfs', 'subvolume', 'create', root / 'etc')
            for entry in oldroot.iterdir():
                if entry.name not in ('.snapshots', '.reserved', 'lost+found'):
                    if entry.name == 'etc':
                        run('cp', '-a', str(entry) + '/.', root / 'etc')
                    else:
                        run('cp', '-a', entry, root)
            boot_uuid = subprocess.check_output(['blkid', '-s', 'UUID', '-o', 'value', str(boot_raw)], text=True).strip()
            info = configure_root(root, boot, root_uuid, boot_uuid, disable_luci)
            for name in ('.snapshots', '.reserved'):
                (root / name).mkdir(exist_ok=True)
            run('btrfs', 'subvolume', 'snapshot', '-r', root / 'etc', root / '.snapshots/etc-000')
            require((root / 'root/.todo_rootfs_resize').is_file(), 'Standard first boot provisioning flag is missing')
            require(digest(root / 'usr/bin/one-kvm') == app['sha256'], 'Burn application changed')
            require(digest(root / 'usr/libexec/one-kvm-upgrade') == digest(oldroot / 'usr/libexec/one-kvm-upgrade'), 'Upgrade executable changed')
            upgrade_files = source.get('upgrade_overlay_sha256', {})
            for name, expected in upgrade_files.items():
                require(digest(root / name) == expected, 'Burn upgrade file changed: ' + name)
            for name, expected in info['boot_payload'].items():
                require(digest(boot / name) == expected, 'Standard boot payload changed: ' + name)
            run('mount', '--bind', boot, root / 'boot'); mounted.append(root / 'boot')
            upgrade_runtime = guest_run(root, qemu, '/usr/bin/python3', '-c',
                'import json,pathlib; p="/usr/libexec/one-kvm-upgrade"; '
                'm={"__name__":"upgrade_verify","__file__":p}; '
                'exec(compile(open(p).read(),p,"exec"),m); '
                'm["validate_payload"](pathlib.Path("/boot"),pathlib.Path("/"),json.load(open("/etc/one-kvm-os-release"))); '
                'print("upgrade-runtime-ok")')
            require(upgrade_runtime == 'upgrade-runtime-ok', 'Standard upgrade runtime check failed')
            smoke = guest_run(root, qemu, '/usr/bin/one-kvm', '--version').strip()
            require(smoke == 'one-kvm ' + app['version'], 'Burn application startup check failed')
            gostc_verified = app.get('extension_clients', {}).get('gostc') == 'gostc'
            if gostc_verified:
                require(digest(root / 'usr/bin/gostc') == digest(oldroot / 'usr/bin/gostc'), 'Burn GOSTC changed')
                guest_run(root, qemu, '/usr/bin/gostc', '-h')
            run('sync', '-f', root); run('sync', '-f', boot)
        finally:
            for path in reversed(mounted):
                run('umount', path)
            for loop, path in reversed(loops):
                loop_devices.detach(loop, path)
        raw_hashes = {'boot': digest(boot_raw), 'rootfs': digest(root_raw)}
        packed_items = items(pack)
        for kind, path in (('boot', boot_raw), ('rootfs', root_raw)):
            run('img2simg', path, packed_items['PARTITION:' + kind + ':sparse'])
        candidate = work / 'candidate.burn.img'
        run(tool, 'pack', candidate, pack)
        verified = work / 'verify'; run(tool, 'unpack', candidate, verified)
        verified_items = items(verified)
        require(verified_items.keys() == packed_items.keys(), 'Burn item layout changed during packing')
        for key, path in packed_items.items():
            require(digest(path) == digest(verified_items[key]), 'Burn round-trip differs: ' + key)
        for kind in ('boot', 'rootfs'):
            decoded = work / (kind + '-readback.raw')
            run('simg2img', verified_items['PARTITION:' + kind + ':sparse'], decoded)
            require(digest(decoded) == raw_hashes[kind], 'Sparse partition readback differs: ' + kind)
        record = {'schema_version': 1, 'board': 'onecloud', 'format': 'burn.img', 'online_upgrade': True,
                  'hardware_verified': False, 'source_image': source['image'], 'application': app,
                  'kernel': source['kernel'], 'layout': info['layout'], 'root_uuid': root_uuid, 'boot_uuid': boot_uuid,
                  'root_filesystem': 'btrfs', 'rootfs_slots': 2, 'upgrade_engine': info['upgrade_engine'],
                  'data': {'mountpoint': '/mnt/shared', 'partition': 4, 'filesystem': 'ext4', 'shares_root_partition': False},
                  'template': lock['template'], 'aml_tool': lock['aml_tool'],
                  'bootloader_preserved': {'sha256': hashlib.sha256(original_bootloader).hexdigest(),
                                           'bytes_patched': 0, 'matches_pinned_template': True},
                  'preserved_items': {key: digest(path) for key, path in source_items.items()
                                      if key not in REPLACED},
                  'partition_sha256': raw_hashes, 'round_trip_verified': True,
                  'application_smoke': smoke, 'gostc_runtime_verified': gostc_verified,
                  'upgrade_overlay_sha256': upgrade_files, 'boot_payload_preserved': True, 'upgrade_runtime_verified': True,
                  'luci_enabled': not disable_luci and source.get('admin', {}).get('luci_enabled', True),
                  'image': {'path': str(final.resolve()), 'sha256': digest(candidate), 'size_bytes': candidate.stat().st_size}}
        candidate.replace(final)
        (output / 'burn-manifest.json').write_text(json.dumps(record, indent=2) + '\n')
        (output / 'sha256sums').write_text(record['image']['sha256'] + '  ' + final.name + '\n')
        return record


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--image-manifest', required=True, type=Path)
    parser.add_argument('--output', required=True, type=Path)
    source = parser.add_mutually_exclusive_group()
    source.add_argument('--burn-template', type=Path)
    source.add_argument('--burn-assets', type=Path)
    parser.add_argument('--aml-tool', type=Path)
    parser.add_argument('--filename')
    parser.add_argument('--disable-luci', action='store_true')
    args = parser.parse_args()
    result = assemble(args.image_manifest.resolve(), args.output.resolve(), args.burn_template,
                      args.burn_assets, args.aml_tool, args.filename, args.disable_luci)
    print(json.dumps({'image': result['image'], 'online_upgrade': result['online_upgrade'], 'round_trip_verified': True}))
