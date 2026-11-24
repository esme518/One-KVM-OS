#!/usr/bin/env python3
"""Export a built board kernel into the ophub boot/DTB/modules archive contract."""
import argparse
import gzip
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import tarfile
import tempfile
import copy
from original_resources import materialize, sunxi_kernel_lock

from board_profiles import kernel_source, load_board
from rockchip_image import verify_seeve_dtb

def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def package_image_encoding(packaged, built):
    """Debian arm64 installs Image.gz; the boot archive needs the raw Image."""
    expected = digest(built)
    if digest(packaged) == expected:
        return 'raw'
    with packaged.open('rb') as stream:
        if stream.read(2) != b'\x1f\x8b':
            raise ValueError('kernel package image differs from built source')
    checksum = hashlib.sha256()
    length = 0
    try:
        with gzip.open(packaged, 'rb') as stream:
            while block := stream.read(1024 * 1024):
                length += len(block)
                if length > built.stat().st_size:
                    raise ValueError('kernel package image differs from built source')
                checksum.update(block)
    except (OSError, EOFError):
        raise ValueError('invalid compressed kernel package image') from None
    if length != built.stat().st_size or checksum.hexdigest() != expected:
        raise ValueError('kernel package image differs from built source')
    return 'gzip'


def export(source, deb, output, board_name="n1", reference_dir=None):
    board = load_board(board_name)
    arch = board["kernel_arch"]
    seeve = board['id'] == 'seeve-rk3399'
    oect = board['id'] == 'oec-turbo'
    locked_source = kernel_source(board)
    if locked_source:
        commit = subprocess.check_output(['git', '-C', str(source), 'rev-parse', 'HEAD'], text=True).strip()
        if commit != locked_source['commit']:
            raise ValueError('kernel source checkout does not match the board lock')
    release = board['kernel_version'] + board['kernel_localversion']
    if (source / 'include/config/kernel.release').read_text().strip() != release:
        raise ValueError('kernel release does not match board profile')
    package = subprocess.check_output(['dpkg-deb', '-f', str(deb), 'Package'], text=True).strip()
    if package != 'linux-image-' + release:
        raise ValueError('kernel package does not match built source')
    config = (source / '.config').read_text()
    # The kernel archive has a placeholder initramfs. Image assembly replaces it
    # with the target rootfs's UUID resolver. Storage/filesystems stay built in.
    if board['platform'] == 'allwinner':
        boot_drivers = ('USB_MUSB_HDRC', 'USB_MUSB_SUNXI', 'USB_MUSB_GADGET',
                        'PHY_SUN4I_USB', 'USB_EHCI_HCD', 'USB_EHCI_HCD_PLATFORM')
    elif board['platform'] == 'rockchip':
        boot_drivers = ('USB_DWC3', 'USB_XHCI_HCD', 'USB_XHCI_PLATFORM',
                        'USB_EHCI_HCD_PLATFORM', 'PHY_ROCKCHIP_INNO_USB2',
                        'MMC_SDHCI_OF_DWCMSHC' if oect else 'MMC_SDHCI_OF_ARASAN',
                        'DWMAC_ROCKCHIP', 'ROCKCHIP_MPP_SERVICE')
    elif arch == 'arm':
        boot_drivers = ('USB_DWC2', 'PHY_MESON8B_USB2')
    else:
        boot_drivers = ('USB_DWC3', 'USB_DWC3_MESON_G12A', 'USB_XHCI_HCD',
                        'USB_XHCI_PLATFORM', 'PHY_MESON_GXL_USB2')
    for option in (*boot_drivers, 'SCSI', 'BLK_DEV_SD', 'BLK_DEV_INITRD', 'RD_GZIP', 'DEVTMPFS', 'DEVTMPFS_MOUNT',
                   'EXT4_FS', 'BTRFS_FS', 'USB_STORAGE', 'MMC_BLOCK', board['kernel_mmc_driver']):
        if f'CONFIG_{option}=y\n' not in config:
            raise ValueError(f'CONFIG_{option} must be built in for root initramfs boot')
    if seeve:
        for option in ('CPU_RK3399', 'DWMAC_ROCKCHIP', 'ROCKCHIP_MPP_SERVICE', 'ROCKCHIP_MPP_RKVDEC',
                       'ROCKCHIP_MPP_VDPU2', 'ROCKCHIP_MPP_VEPU2', 'ROCKCHIP_MULTI_RGA', 'DMABUF_HEAPS',
                       'ARM64_VA_BITS_48'):
            if f'CONFIG_{option}=y\n' not in config:
                raise ValueError(f'Seeve requires CONFIG_{option}=y')
        if 'CONFIG_BRCMFMAC=m\n' not in config:
            raise ValueError('Seeve requires modular brcmfmac')
    image = source / 'arch' / arch / 'boot' / board['kernel_image']
    if board['platform'] == 'allwinner':
        from sunxi_image import KERNEL_LOAD_LIMIT
        if image.stat().st_size > KERNEL_LOAD_LIMIT:
            raise ValueError('Sunxi zImage exceeds the original 16 MiB U-Boot load region')
    with image.open('rb') as stream:
        stream.seek(56 if arch == 'arm64' else 36)
        if stream.read(4) != (b'ARMd' if arch == 'arm64' else b'\x18\x28\x6f\x01'):
            raise ValueError('kernel image architecture/magic differs from board profile')
    output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=board['id'] + '-kernel-export-', dir=output) as temporary:
        work = Path(temporary)
        extracted = work / 'deb'
        subprocess.run(['dpkg-deb', '-x', str(deb), str(extracted)], check=True)
        packaged_image = extracted / 'boot' / ('vmlinuz-' + release)
        encoding = package_image_encoding(packaged_image, image)
        if (extracted / 'boot' / ('config-' + release)).read_text() != config:
            raise ValueError('kernel package config differs from built source')
        boot = work / 'boot'
        dtbs = work / 'dtbs'
        empty = work / 'empty-initramfs'
        for directory in (boot, dtbs, empty):
            directory.mkdir()
        shutil.copyfile(image, boot / ('vmlinuz-' + release))
        for name in ('config', 'System.map'):
            shutil.copyfile(extracted / 'boot' / (name + '-' + release), boot / (name + '-' + release))
        archive = subprocess.check_output(['cpio', '-o', '-H', 'newc', '--reproducible'],
                                          input=b'.\n', cwd=empty)
        ramdisk = boot / ('initrd.img-' + release)
        ramdisk.write_bytes(gzip.compress(archive, mtime=0))
        subprocess.run(['mkimage', '-A', arch, '-O', 'linux', '-T', 'ramdisk',
                        '-C', 'gzip', '-n', 'One-KVM kernel placeholder',
                        '-d', str(ramdisk), str(boot / ('uInitrd-' + release))], check=True)
        dtb_directory = source / 'arch' / arch / 'boot/dts' / board.get('kernel_dtb_directory', 'amlogic')
        if board['platform'] == 'rockchip':
            shutil.copyfile(dtb_directory / board.get('kernel_dtb', board['dtb']), dtbs / board['dtb'])
        else:
            for path in dtb_directory.glob('*.dtb'):
                shutil.copyfile(path, dtbs / path.name)
        if board['platform'] == 'allwinner':
            overlays = source / 'arch/arm/boot/dts/allwinner/overlay'
            if overlays.is_dir():
                (dtbs / 'overlay').mkdir()
                for pattern in ('*.dtbo', '*.scr'):
                    for path in overlays.glob(pattern):
                        shutil.copyfile(path, dtbs / 'overlay' / path.name)
        dtb = dtbs / board['dtb']
        original_dtb_sha256 = digest(dtb)
        dtb_changes = []
        if arch == 'arm64' and board['platform'] == 'amlogic':
            usb_path = '/soc/usb@d0078080'
            compatible = subprocess.check_output(['fdtget', '-t', 's', str(dtb), usb_path, 'compatible'], text=True)
            expected_usb = 'amlogic,meson-gxm-usb-ctrl' if board['soc'] == 's912' else 'amlogic,meson-gxl-usb-ctrl'
            if expected_usb not in compatible:
                raise ValueError('Board USB controller path changed')
            # Keep the gadget PHY in device mode before DWC2 probes. With OTG,
            # the glue driver switches to host before creating the children and
            # DWC2's first reset times out. The separate DWC3 host serves the boot disk.
            subprocess.run(['fdtput', '-t', 's', str(dtb), usb_path, 'dr_mode', 'peripheral'], check=True)
            for node, mode in (('usb@c9000000', 'host'), ('usb@c9100000', 'peripheral')):
                child_mode = subprocess.check_output(
                    ['fdtget', '-t', 's', str(dtb), usb_path + '/' + node, 'dr_mode'], text=True).strip()
                if child_mode != mode:
                    raise ValueError(f'Board USB {node} must remain {mode}')
            dtb_changes.append({'node': usb_path, 'property': 'dr_mode', 'value': 'peripheral'})
        if board['platform'] == 'allwinner':
            mode = subprocess.check_output(['fdtget', '-t', 's', str(dtb),
                                            '/soc/usb@1c19000', 'dr_mode'], text=True).strip()
            if mode not in ('otg', 'peripheral'):
                raise ValueError('Unexpected Orange Pi Zero MUSB controller role')
            subprocess.run(['fdtput', '-t', 's', str(dtb), '/soc/usb@1c19000',
                            'dr_mode', 'peripheral'], check=True)
            dtb_changes.append({'node': '/soc/usb@1c19000', 'property': 'dr_mode', 'value': 'peripheral'})
            # EHCI0/OHCI0 share PHY0 with MUSB. If either host probes, the
            # sunxi PHY driver reroutes PHY0 to host despite MUSB's dr_mode.
            for node in ('/soc/usb@1c1a000', '/soc/usb@1c1a400'):
                subprocess.run(['fdtput', '-t', 's', str(dtb), node,
                                'status', 'disabled'], check=True)
                dtb_changes.append({'node': node, 'property': 'status', 'value': 'disabled'})
        if seeve:
            verify_seeve_dtb(dtb)
            for node, driver in (('/mpp-srv', 'rockchip,mpp-service'),
                                 ('/vepu@ff650000', 'rockchip,vpu-encoder-v2'),
                                 ('/vdpu@ff650400', 'rockchip,vpu-decoder-v2'),
                                 ('/rkvdec@ff660000', 'rockchip,rkv-decoder-rk3399'),
                                 ('/rga@ff680000', 'rockchip,rga2')):
                actual = subprocess.check_output(['fdtget', '-t', 's', str(dtb), node, 'compatible'], text=True)
                if driver not in actual.split():
                    raise ValueError(f'Seeve DTB is missing {driver} at {node}')
            # Use the RK3399 OTG0 controller for gadget, keeping OTG1 in host mode.
            gadget = '/usb@fe800000/usb@fe800000'
            subprocess.run(['fdtput', '-t', 's', str(dtb), gadget, 'dr_mode', 'peripheral'], check=True)
            dtb_changes.append({'node': gadget, 'property': 'dr_mode', 'value': 'peripheral'})
        if oect:
            compatible = subprocess.check_output(['fdtget', '-t', 's', str(dtb), '/', 'compatible'], text=True)
            if board['compatible'] not in compatible.split():
                raise ValueError('OECT DTB does not match the board profile')
            for node, mode in (('/usb@fcc00000', 'peripheral'), ('/usb@fd000000', 'host')):
                actual = subprocess.check_output(['fdtget', '-t', 's', str(dtb), node, 'dr_mode'], text=True).strip()
                if actual != mode:
                    raise ValueError(f'OECT USB controller {node} must be {mode}')
        modules = extracted / 'lib/modules'
        module_tree = modules / release
        for name in ('build', 'source'):
            path = module_tree / name
            if path.is_symlink():
                path.unlink()
        result = {'board': board['id'], 'architecture': board['architecture'], 'kernel_version': board['kernel_version'], 'kernel_name': release,
                  'kernel_deb_sha256': digest(deb), 'image_sha256': digest(image),
                  'package_image_encoding': encoding, 'package_image_sha256': digest(packaged_image),
                  'initramfs': 'empty-newc placeholder; image assembly must build the UUID resolver',
                  'board_dtb': {'name': board['dtb'], 'source_sha256': original_dtb_sha256,
                                'sha256': digest(dtb), 'changes': dtb_changes},
                  'archives': {}}
        if locked_source:
            result['kernel_source'] = locked_source
        if board['platform'] == 'allwinner':
            from sunxi_image import export_reference
            if reference_dir is None:
                reference_dir = materialize('orangepi-zero-armbian')
            result['armbian_reference'] = export_reference(reference_dir, output)
            provenance = source / 'armbian-source.json'
            result['armbian_source'] = json.loads(provenance.read_text())
            if result['armbian_source']['lock'] != sunxi_kernel_lock():
                raise ValueError('Kernel Armbian source provenance differs from the board lock')
        for kind, directory, name in (
                ('boot', boot, f'boot-{release}.tar.gz'),
                ('dtb', dtbs, f'dtb-{board["platform"]}-{release}.tar.gz'),
                ('modules', modules, f'modules-{release}.tar.gz')):
            destination = output / name
            def root_owned(entry):
                entry.uid = entry.gid = 0
                entry.uname = entry.gname = 'root'
                return entry
            with destination.open('wb') as raw, gzip.GzipFile(fileobj=raw, mode='wb', mtime=0) as compressed:
                with tarfile.open(fileobj=compressed, mode='w') as tar:
                    for child in sorted(directory.iterdir()):
                        tar.add(child, arcname=child.name, filter=root_owned)
            result['archives'][kind] = {'path': str(destination.resolve()), 'sha256': digest(destination)}
        portable = copy.deepcopy(result)
        for item in portable['archives'].values():
            item['path'] = Path(item['path']).name
        (output / 'export.json').write_text(json.dumps(portable, indent=2) + '\n')
        checksum_items = list(result['archives'].values())
        if 'armbian_reference' in result:
            checksum_items.extend(result['armbian_reference'][key] for key in ('prefix', 'assets'))
        (output / 'sha256sums').write_text(''.join(
            item['sha256'] + '  ' + Path(item['path']).name + '\n'
            for item in checksum_items))
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--board', default='n1')
    parser.add_argument('--source', type=Path, required=True)
    parser.add_argument('--deb', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(export(args.source.resolve(), args.deb.resolve(), args.output.resolve(), args.board), indent=2))
