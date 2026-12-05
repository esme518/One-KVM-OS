#!/usr/bin/env python3
"""Assemble an Amlogic board image using locked OpenWrt and ophub inputs."""
import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import shlex
import sys
import subprocess
import tarfile
import tempfile
import time
import uuid
import struct
from board_profiles import kernel_source, load_board
import loop_devices
import root_initramfs
import rockchip_image
import sunxi_image
from stage_files import configure_luci, stage
from native_dependencies import dependency_record
from remote_access import install as install_remote_access
from original_resources import source_file, archive_path
from rootfs_checks import verify as verify_rootfs

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'make-openwrt/openwrt-files/common-files/usr/lib'))
import one_kvm_ota as ota
import one_kvm_sunxi as sunxi_boot
MIB = 1024 * 1024


def run(*arguments, **kwargs):
    command = [str(item) for item in arguments]
    print('[执行] ' + shlex.join(command), flush=True)
    started = time.monotonic()
    try:
        result = subprocess.run(command, check=True, **kwargs)
    except subprocess.CalledProcessError as error:
        print(f'[失败] {command[0]} 退出码 {error.returncode}，耗时 {time.monotonic() - started:.1f} 秒', file=sys.stderr, flush=True)
        raise
    print(f'[完成] {command[0]}，耗时 {time.monotonic() - started:.1f} 秒', flush=True)
    return result


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def create_amlogic_disk(image, bootloader, boot_mb, root_mb, disk_id, boot_partition_type):
    with image.open('xb') as stream:
        stream.truncate((4 + boot_mb + root_mb) * MIB)
        if bootloader:
            with bootloader.open('rb') as source:
                stream.write(source.read(444))
                source.seek(512)
                stream.seek(512)
                shutil.copyfileobj(source, stream)
    table = (f'label: dos\nlabel-id: 0x{disk_id}\nunit: sectors\n'
             f'start=8192, size={boot_mb * 2048}, type={boot_partition_type}, bootable\n'
             f'size={root_mb * 2048}, type=83\n')
    run('sfdisk', '--wipe', 'never', image, input=table.encode())


def check_hdmi_console(root):
    """Check the staged runtime and hash the inittab installed in the image."""
    inittab = root / 'etc/inittab'
    if 'tty0::respawnlate:/usr/libexec/one-kvm-hdmi-login' not in inittab.read_text().splitlines():
        raise ValueError('HDMI banner must start on tty0 after system initialization')
    for name in ('usr/libexec/one-kvm-hdmi-login', 'usr/libexec/one-kvm-web-endpoint', 'sbin/askfirst'):
        path = root / name
        if not path.is_file() or not path.stat().st_mode & 0o111:
            raise ValueError(f'HDMI console executable missing: {name}')
    if (not any(root.glob('usr/lib/python3.*/lib-dynload/_sqlite3*.so'))
            or not any(root.glob('usr/lib/python3.*/sqlite3/__init__.py*'))):
        raise ValueError('HDMI banner requires python3-sqlite3; rebuild the OpenWrt rootfs')
    return digest(inittab)


def unpack(archive, destination):
    with tarfile.open(archive, 'r:gz') as tar:
        for item in tar:
            if item.name.startswith('/') or '..' in Path(item.name).parts:
                raise ValueError(f'unsafe archive member: {item.name}')
    run('tar', '-xzf', archive, '-C', destination, '--numeric-owner')


def put(directory, name, text, mode=0o644):
    path = directory / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    path.chmod(mode)


def check_rootfs_architecture(rootfs, board):
    with tarfile.open(rootfs, 'r:gz') as archive:
        matches = [m for m in archive if str(PurePosixPath(m.name)) == 'usr/bin/one-kvm']
        if len(matches) != 1 or not matches[0].isfile():
            raise ValueError('rootfs must contain one regular One-KVM ELF')
        with archive.extractfile(matches[0]) as stream:
            header = stream.read(40)
    expected = {'arm': (1, 40), 'aarch64': (2, 183)}[board['architecture']]
    if (len(header) < 20 or header[:4] != b'\x7fELF' or header[5] != 1
            or (header[4], struct.unpack('<H', header[18:20])[0]) != expected):
        raise ValueError('rootfs One-KVM ELF architecture differs from board profile')
    if board['architecture'] == 'arm' and (len(header) < 40 or not struct.unpack('<I', header[36:40])[0] & 0x400):
        raise ValueError('rootfs ARM ELF must use the hard-float ABI')


def prepare_onecloud_boot(boot):
    # hzyitc OneCloud U-Boot runs boot.scr with bootdev="usb 0"/"mmc 0".
    # Its legacy bootm expects a uImage, not an ARM64 booti payload.
    # Keep the kernel below the DTB at 0x21800000. These addresses match
    # the hzyitc/Armbian OneCloud boot script and avoid U-Boot's script buffer.
    if (boot / 'zImage').stat().st_size + 64 > 16 * MIB:
        raise ValueError('OneCloud kernel exceeds the 16 MiB boot load region')
    run('mkimage', '-A', 'arm', '-O', 'linux', '-T', 'kernel', '-C', 'none',
        '-a', '0x00208000', '-e', '0x00208000', '-n', 'One-KVM OneCloud',
        '-d', boot / 'zImage', boot / 'uImage')
    put(boot, 'boot.cmd',
        'if fatload ${bootdev} 0x20800000 uEnv.txt; then\n'
        '  env import -t 0x20800000 ${filesize}\n'
        '  setenv bootargs ${APPEND}\n'
        '  if fatload ${bootdev} 0x20800000 ${LINUX}; then\n'
        '    if fatload ${bootdev} 0x22000000 ${INITRD}; then\n'
        '      if fatload ${bootdev} 0x21800000 ${FDT}; then\n'
        '        bootm 0x20800000 0x22000000 0x21800000\n'
        '      fi\n    fi\n  fi\nfi\n')
    run('mkimage', '-A', 'arm', '-T', 'script', '-C', 'none',
        '-n', 'One-KVM OneCloud boot', '-d', boot / 'boot.cmd', boot / 'boot.scr')


def prepare_model_metadata(root, workspace, board):
    # Keep the upstream command name on every board, including reused rootfs.
    (root / 'usr/sbin/one-kvm-install-emmc').unlink(missing_ok=True)
    put(root, 'etc/flippy-openwrt-release',
        f"PLATFORM='{board['platform']}'\nMODEL_ID='{board['ophub_model_id'] or ''}'\n"
        f"MODEL_NAME='{board['name']}'\nSOC='{board['soc']}'\n"
        f"FDTFILE='{board['dtb']}'\nBOARD='{board['ophub_board']}'\n"
        f"KERNEL_VERSION='{board['kernel_version']}'\nBOOT_CONF='{board['boot_config']}'\nMAINLINE_UBOOT=''\n"
        f"ANDROID_UBOOT='{('/lib/u-boot/' + board['uboot_emmc']) if board['uboot_emmc'] else ''}'\n"
        f"UBOOT_OVERLOAD='{board['uboot_overload'] or ''}'\n")
    if not board['emmc_install']:
        for name in ('usr/sbin/one-kvm-install-emmc', 'usr/sbin/openwrt-install-amlogic'):
            (root / name).unlink(missing_ok=True)
        return
    if board['id'] == 'onecloud':
        # Local model 805 extends ophub's selection table; it is not an upstream ID.
        put(root, 'etc/model_database.txt',
            '805:Xunlei-OneCloud:s805:meson8b-onecloud.dtb::::S805-1GB\n')
        return
    database = source_file(workspace, 'ophub_openwrt/make-openwrt/openwrt-files/common-files/etc/model_database.conf')
    ids = board.get('emmc_model_ids', [board['ophub_model_id']])
    records = [line.split(':')[:8] for line in database.read_text().splitlines()
               if line.split(':')[0].strip() in {str(i) for i in ids}]
    if len(records) != len(ids):
        raise ValueError('pinned board model records missing or ambiguous')
    put(root, 'etc/model_database.txt', ''.join(
        ':'.join('' if field.strip() in ('NA', 'NULL') else field.strip()
                 for field in row) + '\n' for row in records))


def inputs(rootfs, kernel_dir, workspace, destination, board_name="n1"):
    board = load_board(board_name)
    kernel = json.loads((kernel_dir / 'export.json').read_text())
    if kernel.get('board', 'n1') != board['id']:
        raise ValueError('kernel export board does not match the selected board')
    check_rootfs_architecture(rootfs, board)
    if board.get('rkmpp'):
        verify_rootfs(rootfs, require_rkmpp=True)
    release = board['kernel_version'] + board['kernel_localversion']
    if kernel['kernel_name'] != release or kernel['kernel_version'] != board['kernel_version']:
        raise ValueError('kernel export does not match the board profile')
    if kernel.get('kernel_source') != kernel_source(board):
        raise ValueError('kernel export does not match the locked BSP source')
    expected = {'boot': f'boot-{release}.tar.gz',
                'dtb': f'dtb-{board["platform"]}-{release}.tar.gz',
                'modules': f'modules-{release}.tar.gz'}
    for kind, filename in expected.items():
        item = kernel['archives'][kind]
        path = archive_path(kernel_dir, item['path'])
        item['path'] = str(path.resolve())
    lock = json.loads((ROOT / 'config/upstreams.lock.json').read_text())
    sources = {}
    for key, spec in lock['sources'].items():
        path = workspace / 'sources' / key
        sources[key] = str(path)
    manifest = {'board': board['id'], 'rootfs': {'path': str(rootfs), 'sha256': digest(rootfs)},
                'kernel': {'version': board['kernel_version'], 'name': release, **kernel['archives']},
                'sources': sources}
    if 'kernel_source' in kernel:
        manifest['kernel']['source'] = kernel['kernel_source']
    destination.write_text(json.dumps(manifest, indent=2) + '\n')
    return board, kernel, manifest


def verify_onecloud_codec(dtb, module_tree, firmware):
    for name in ('meson-vdec.ko', 'meson-venc.ko', 'v4l2-jpeg.ko'):
        module = module_tree / name
        if not module.is_file() or not module.stat().st_size:
            raise ValueError(f'OneCloud kernel export is missing {name}; rebuild the kernel export')

    def property_string(node, name, default=None):
        command = ['fdtget', '-t', 's']
        if default is not None:
            command += ['-d', default]
        return subprocess.check_output(
            command + [str(dtb), node, name], text=True, stderr=subprocess.DEVNULL).strip()

    parent = '/video-codec@d0050000'
    legacy = '/bus@d0000000/video-codec@50000'
    try:
        compatible = property_string(parent, 'compatible').split()
        parent_status = property_string(parent, 'status', 'okay')
        interrupts = property_string(parent, 'interrupt-names').split()
        clocks = property_string(parent, 'clock-names').split()
        legacy_enabled = (property_string(legacy, 'compatible', '')
                          and property_string(legacy, 'status', 'okay') != 'disabled')
    except subprocess.CalledProcessError as error:
        raise ValueError('OneCloud DTB is missing shared Meson8b codec resources; rebuild the kernel export') from error
    if ('amlogic,meson8b-vdec' not in compatible or parent_status not in ('okay', 'ok')
            or not {'vdec', 'esparser', 'venc'}.issubset(interrupts)
            or not {'dos_parser', 'dos', 'vdec_1', 'hcodec'}.issubset(clocks)
            or legacy_enabled):
        raise ValueError('OneCloud DTB must provide VDEC1 and HCODEC through the shared DOS node')

    if (not firmware.is_file()
            or digest(firmware) != 'fa99f5a7b12f95577c2ba9ff1697d8aa50524ec682df418f80de9f813dd87d34'):
        raise ValueError('OneCloud MJPEG firmware is missing or invalid: ' + str(firmware))


def firmware_basename(value):
    """Accept a stem or a regular disk image filename."""
    if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,159}', value):
        raise ValueError('invalid configuration value')
    for suffix in ('.img.xz', '.img'):
        if value.endswith(suffix):
            value = value[:-len(suffix)]
            break
    if value.lower().endswith(('.', '.burn')):
        raise ValueError('文件名必须为普通 .img / .img.xz 镜像名称，不支持 .burn.img')
    return value


def assemble(rootfs, kernel_dir, workspace, output, os_version=None, release_source=None, board_name="n1",
             *, compress=True, filename=None, luci_enabled=True):
    selected_board = load_board(board_name)
    if release_source and not selected_board["ota_enabled"]:
        raise ValueError("OTA adapter is not implemented for this board")
    if filename:
        filename = firmware_basename(filename)
    os_version = os_version or 'local-' + time.strftime('%Y%m%d-%H%M%S', time.gmtime())
    ota.identifier(os_version)
    if os.geteuid() != 0:
        raise ValueError('loop filesystem assembly requires root')
    native_dependencies = dependency_record(workspace / 'build/openwrt')
    admin_manifest = {'interface': 'LuCI', 'theme': 'Argon', 'entry': 'independent',
                      'one_kvm_http_default': 8080, 'one_kvm_https_default': 8443,
                      'luci_http_default': 8081, 'luci_https_default': 8444, 'upload_upgrade': selected_board['ota_enabled'],
                      'source': json.loads((ROOT / 'config/upstreams.lock.json').read_text())['sources']['luci_argon']}
    for executable in ('losetup', 'sfdisk', 'mkfs.vfat', 'mkfs.btrfs', 'mkfs.ext4',
                       'mount', 'umount', 'depmod', 'xz', 'mkimage', 'btrfs', 'cpio', 'readelf'):
        if not shutil.which(executable):
            raise ValueError(f'required host tool missing: {executable}')
    if selected_board['id'] == 'onecloud' and not shutil.which('fdtget'):
        raise ValueError('required host tool missing: fdtget')
    root_initramfs.qemu_for_arch(selected_board['kernel_arch'])
    output.mkdir(parents=True, exist_ok=True)
    board, kernel, manifest = inputs(rootfs, kernel_dir, workspace, output / 'build-inputs.json', board_name)
    release = kernel['kernel_name']
    print(f'[组装] 设备 {board["id"]}，内核 {release}，基础系统 {rootfs}', flush=True)
    name = filename or ('one-kvm-os_' + board['id'] + '_' + release + '_' + os_version)
    image = output / (name + '.img')
    compressed = output / (name + '.img.xz')
    if image.exists() or compressed.exists():
        raise ValueError('output already exists; use a new output directory')
    boot_mb, root_mb = board['bootfs_size_mib'], board['rootfs_size_mib']
    print(f'[组装] 创建镜像：BOOT {boot_mb} MiB，系统分区 {root_mb} MiB', flush=True)
    # The legacy OneCloud FAT reader cannot follow a fragmented FAT32 root
    # directory. Match its Armbian FAT16 BOOT, with a fixed root and 4 KiB clusters.
    boot_fat_bits = board.get('bootfs_fat_bits', 32)
    boot_partition_type = {16: 'e', 32: 'c'}[boot_fat_bits]
    if board['rootfs_slots'] != 2 or board['data_partition']['partition'] != 4:
        raise ValueError('expected ophub ROOTFS1/ROOTFS2/SHARED partition contract')
    if board['data_partition']['filesystem'] != 'ext4':
        raise ValueError('SHARED must be ext4 on every storage medium')
    disk_id = uuid.uuid4().hex[:8]
    root_partuuid = disk_id + '-02'
    root_uuid = str(uuid.uuid4())
    bootloader = source_file(workspace, 'uboot/u-boot/amlogic/bootloader/' + board['uboot_emmc']) if board['uboot_emmc'] else None
    overload = source_file(workspace, 'uboot/u-boot/amlogic/overload/' + board['uboot_overload']) if board['uboot_overload'] else None
    inittab = source_file(workspace, 'ophub_openwrt/make-openwrt/openwrt-files/platform-files/amlogic/rootfs/etc/inittab')
    boot_resources = ('boot.cmd', 'boot.scr', 's905_autoscript.cmd',
                      's905_autoscript', 'aml_autoscript.cmd', 'aml_autoscript',
                      'emmc_autoscript.cmd', 'emmc_autoscript',
                      'boot-emmc.cmd', 'boot-emmc.scr', 'boot-emmc.ini') if board['kernel_arch'] == 'arm64' and board['platform'] == 'amlogic' else ()
    if bootloader and bootloader.stat().st_size > 4 * MIB:
        raise ValueError('bootloader exceeds the reserved first 4 MiB')
    if board['id'] == 'seeve-rk3399':
        seeve_resources = rockchip_image.seeve_resources(board)
        root_partuuid = rockchip_image.create_seeve(image, board, root_mb, seeve_resources)
    elif board['platform'] == 'rockchip':
        root_partuuid = rockchip_image.create_oect(image, board, root_mb)
    elif board['platform'] == 'allwinner':
        root_partuuid = sunxi_image.create(image, kernel, board, root_mb, kernel_dir)
    else:
        create_amlogic_disk(image, bootloader, boot_mb, root_mb, disk_id, boot_partition_type)
    boot_filesystem = board.get('bootfs_filesystem', 'vfat')
    loop = None
    mounted = []
    with tempfile.TemporaryDirectory(prefix=board['id'] + '-image-', dir=output) as temporary:
        work = Path(temporary)
        boot, root = (work / item for item in ('boot', 'root'))
        for path in (boot, root):
            path.mkdir()
        try:
            loop = loop_devices.attach(image)
            partitions = loop_devices.partition_nodes(loop)
            format_boot = (['mkfs.ext4', '-F', '-m', '0', '-L', 'BOOT'] if boot_filesystem == 'ext4'
                           else ['mkfs.vfat', '-F', str(boot_fat_bits), '-n', 'BOOT'])
            if board['platform'] == 'allwinner' or board['id'] == 'seeve-rk3399':
                format_boot += ['-O', '^metadata_csum,^64bit']
            if 'bootfs_sectors_per_cluster' in board:
                format_boot += ['-s', str(board['bootfs_sectors_per_cluster'])]
            run(*format_boot, partitions[0])
            root_features = ['-O', '^block-group-tree'] if board['id'] == 'seeve-rk3399' else []
            run('mkfs.btrfs', '-f', '-L', 'ROOTFS1', '-U', root_uuid, '-m', 'single',
                *root_features, partitions[1])
            for partition, path, filesystem in zip(partitions, (boot, root), (boot_filesystem, 'btrfs')):
                arguments = ['mount', '-t', filesystem]
                if filesystem == 'btrfs':
                    arguments += ['-o', 'compress=zstd:6']
                run(*arguments, partition, path)
                mounted.append(path)
            # Ophub keeps /etc as a subvolume for configuration snapshots.
            run('btrfs', 'subvolume', 'create', root / 'etc')
            print('[组装] 解包基础系统、内核模块和启动文件', flush=True)
            unpack(rootfs, root)
            shutil.rmtree(root / 'lib/modules', ignore_errors=True)
            (root / 'lib/modules').mkdir(parents=True)
            unpack(Path(kernel['archives']['modules']['path']), root / 'lib/modules')
            module_tree = root / 'lib/modules' / release
            for path in list(module_tree.rglob('*.ko')):
                link = module_tree / path.name
                if not link.exists():
                    link.symlink_to(path.relative_to(module_tree))
            run('depmod', '-b', root, release)
            unpack(Path(kernel['archives']['boot']['path']), boot)
            for resource in boot_resources:
                original = source_file(workspace, 'ophub_armbian/build-armbian/armbian-files/platform-files/amlogic/bootfs/' + resource)
                shutil.copyfile(original, boot / resource)
            shutil.copyfile(inittab, root / 'etc/inittab')
            if board['id'] == 'onecloud':
                # Register a fixed virtual terminal alongside the serial login.
                # Waiting for rcS can leave HDMI showing logs without a reader.
                console_inittab = root / 'etc/inittab'
                console_inittab.write_text(console_inittab.read_text().replace(
                    'tty0::respawnlate:/usr/libexec/one-kvm-hdmi-login',
                    'tty1::askfirst:/usr/libexec/login.sh'))
            dtb_directory = 'dtb/' + board['platform']
            (boot / dtb_directory).mkdir(parents=True)
            unpack(Path(kernel['archives']['dtb']['path']), boot / dtb_directory)
            shutil.copyfile(boot / ('vmlinuz-' + release), boot / 'zImage')
            # Kernel exports cannot include the rootfs's userspace runtime.
            # Replace their placeholder with a tested UUID resolver for this image.
            initramfs = root_initramfs.build(root, boot, board['kernel_arch'], release)
            if overload:
                shutil.copyfile(overload, boot / board['uboot_overload'])
                shutil.copyfile(overload, boot / 'u-boot.ext')
            # FFmpeg's encoder queues plus the HCODEC workspace exceed the
            # S805 kernel's 64 MiB default CMA pool at 1920x1080.
            cma_arg = f' cma={board["cma_mib"]}M' if 'cma_mib' in board else ''
            console = board.get('serial_console', 'ttyS2,1500000n8' if board['platform'] == 'rockchip' else 'ttyAML0,115200n8')
            put(boot, 'uEnv.txt',
                f'LINUX=/zImage\nINITRD=/uInitrd\nFDT=/{dtb_directory}/{board["dtb"]}\n'
                f'APPEND=root=UUID={root_uuid} rootfstype=btrfs rootflags=compress=zstd:6 '
                f'rw rootwait console={console} console=tty0 no_console_suspend net.ifnames=0{cma_arg}\n')
            if board['platform'] == 'allwinner':
                sunxi_image.prepare_boot(boot, kernel, kernel_dir, board, root_uuid)
                (boot / 'uEnv.txt').unlink()
            elif board['kernel_arch'] == 'arm':
                env = boot / 'uEnv.txt'
                env.write_text(env.read_text().replace('LINUX=/zImage\n', 'LINUX=/uImage\n'))
                prepare_onecloud_boot(boot)
            elif board['id'] == 'seeve-rk3399':
                rockchip_image.prepare_seeve_boot(boot)
            elif board['id'] in ('onecloud-pro', 'oec-turbo'):
                # Mainline U-Boot's distro scan finds the current USB/MMC device.
                append = next(line[7:] for line in (boot / 'uEnv.txt').read_text().splitlines()
                              if line.startswith('APPEND='))
                put(boot, 'extlinux/extlinux.conf',
                    'LABEL One-KVM\n  LINUX /zImage\n  INITRD /uInitrd\n'
                    f'  FDT /{dtb_directory}/{board["dtb"]}\n  APPEND {append}\n')
                if board['platform'] == 'rockchip':
                    rockchip_image.prepare_boot(boot)
                    text = (root / 'etc/inittab').read_text()
                    (root / 'etc/inittab').write_text(text.replace('ttyAML0::', 'ttyS2::'))
            if bootloader and board['emmc_install']:
                (root / 'lib/u-boot').mkdir(parents=True, exist_ok=True)
                shutil.copyfile(bootloader, root / 'lib/u-boot' / board['uboot_emmc'])
            if board['id'] != 'seeve-rk3399' and board['platform'] != 'allwinner':
                shutil.copytree(ROOT / 'vendor/meson-codec/rootfs', root, dirs_exist_ok=True)
            regulatory_db = stage(root, board)
            if board['id'] == 'onecloud':
                verify_onecloud_codec(boot / dtb_directory / board['dtb'], module_tree,
                                      root / 'lib/firmware/meson/vdec/meson8b_mjpeg.bin')
            print('[组装] 配置平台服务、设备固件和存储布局', flush=True)
            # Full kmod resolves device alias patterns; ubox kmodloader still
            # handles OpenWrt startup lists. Share the legacy options/blacklist
            # file with kmod's standard modprobe.d configuration discovery.
            (root / 'etc/modprobe.d').mkdir(exist_ok=True)
            legacy_options = root / 'etc/modprobe.d/00-openwrt.conf'
            if not legacy_options.exists() and not legacy_options.is_symlink():
                legacy_options.symlink_to('../modules.conf')
            if not (root / 'sbin/kmod').is_file():
                raise ValueError('On-demand device aliases require the full kmod package; rebuild rootfs')
            # The pinned offline rootfs installer can overwrite absolute
            # alternative symlinks in package order. Select kmod's declared
            # alternatives here, just as its live package installation does.
            for entry in (root / 'lib/apk/packages/kmod.alternatives').read_text().split():
                priority, target, source = entry.split(':')
                if priority != '200' or not target.startswith('/sbin/') or source != '/sbin/kmod':
                    raise ValueError('Unexpected official kmod alternative: ' + entry)
                link = root / target.lstrip('/')
                if link.exists() and not link.is_symlink():
                    raise ValueError('kmod alternative would replace a regular file: ' + target)
                link.unlink(missing_ok=True)
                link.symlink_to(source)
            if board['id'] in ('onecloud', 'onecloud-pro') and (root / 'etc/one-kvm-image/eth0.mac').exists():
                raise ValueError('Factory rootfs contains a generated MAC; rebuild from an unbooted rootfs')
            remote_clients = install_remote_access(root, board, cache=os.environ.get('ONE_KVM_REMOTE_CACHE'))
            if not (root / 'usr/lib/uhttpd_ucode.so').is_file():
                raise ValueError('LuCI entry requires uhttpd-mod-ucode in the built rootfs')
            run('python3', ROOT / 'make-openwrt/scripts/prepare-wifi-runtime.py', '--root', root)
            spec = importlib.util.spec_from_file_location('luci_profile', ROOT / 'make-openwrt/scripts/prepare-luci.py')
            luci_profile = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(luci_profile)
            luci_profile.menu(root, board["ota_enabled"])
            luci_profile.wireless_menu(root)
            admin_acl = root / 'usr/share/rpcd/acl.d/one-kvm-upgrade.json'
            json.loads(admin_acl.read_text())
            admin_acl_sha256 = digest(admin_acl)
            put(root, 'usr/share/one-kvm/admin-manifest.json', json.dumps(admin_manifest, indent=2) + '\n')
            wifi_firmware = {}
            if board['id'] == 'seeve-rk3399':
                firmware_target = root / 'lib/firmware/brcm'
                firmware_target.mkdir(parents=True, exist_ok=True)
                wifi_firmware = board['wifi_firmware_sha256']
                for name in wifi_firmware:
                    shutil.copyfile(seeve_resources / name, firmware_target / name)
                license_path = root / 'usr/share/licenses/seeve-bcm4356'
                license_path.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(seeve_resources / 'LICENCE.cypress', license_path / 'LICENCE.cypress')
                put(root, 'usr/share/one-kvm/wifi-firmware.json', json.dumps(wifi_firmware, indent=2) + '\n')
            elif board['wifi']:
                firmware_names = ('brcmfmac43455-sdio.bin', 'brcmfmac43455-sdio.phicomm,n1.bin',
                                  'brcmfmac43455-sdio.phicomm,n1.txt', 'brcmfmac43455-sdio.txt',
                                  'brcmfmac43455-sdio.clm_blob')
                firmware_target = root / 'lib/firmware/brcm'
                firmware_target.mkdir(parents=True, exist_ok=True)
                firmware_sources = {name: source_file(workspace, 'firmware/firmware/brcm/' + name) for name in firmware_names}
                wifi_firmware = {name: digest(path) for name, path in firmware_sources.items()}
                for name in firmware_names:
                    shutil.copyfile(firmware_sources[name], firmware_target / name)
                license_path = root / 'usr/share/licenses/one-kvm-wifi'
                license_path.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source_file(workspace, 'firmware/LICENSE'), license_path / 'firmware-repository-LICENSE')
                put(root, 'usr/share/one-kvm/wifi-firmware.json', json.dumps(wifi_firmware, indent=2) + '\n')
            if release_source:
                source = ota.loads(release_source.read_bytes())
                if set(source) != {'schema_version', 'server_url', 'channel'} or source['schema_version'] != 2:
                    raise ValueError('invalid release source configuration')
                ota.base_url(source['server_url'], True)
                ota.identifier(source['channel'])
                shutil.copyfile(release_source, root / 'etc/one-kvm-release-source.json')
            spec = importlib.util.spec_from_file_location('ophub_storage', ROOT / 'make-openwrt/scripts/prepare-ophub-storage.py')
            storage = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(storage)
            storage_provenance = storage.prepare(workspace, root, board["id"], rootfs_size_mib=root_mb)
            # Keep the pinned dockerd service and add the same shared-mount check
            # used by One-KVM before the daemon can create its data directory.
            dockerd_init = root / 'etc/init.d/dockerd'
            docker_installed = dockerd_init.is_file()
            if docker_installed:
                daemon_text = dockerd_init.read_text()
                marker = 'start_service() {\n'
                dockerd_init.write_text(daemon_text.replace(marker, marker + '\t/usr/libexec/one-kvm-shared-ready || { logger -t dockerd "SHARED is not mounted writable"; return 1; }\n', 1))
            for path in (root / 'boot', root / 'mnt/shared', root / '.snapshots', root / '.reserved'):
                path.mkdir(parents=True, exist_ok=True)
            put(root, 'etc/config/fstab',
                "config global\n\toption auto_mount '1'\n\toption anon_mount '0'\n\toption auto_swap '0'\n"
                f"config mount\n\toption target '/boot'\n\toption label 'BOOT'\n\toption fstype '{boot_filesystem}'\n\toption enabled '1'\n")
            put(root, 'etc/fstab',
                f'UUID={root_uuid} / btrfs defaults,compress=zstd:6 0 0\n'
                f'LABEL=BOOT /boot {boot_filesystem} defaults 0 2\n')
            config = root / 'etc/config/one-kvm'
            config_text = config.read_text().replace("option enabled '0'", "option enabled '1'")
            if board['id'] != 'seeve-rk3399' and board['platform'] != 'allwinner':
                config_text = config_text.replace("option v4l2m2m_allow '0'", "option v4l2m2m_allow '1'")
            config.write_text(config_text)
            for service, order in (('one-kvm', 95), ('fstab', 11), ('one-kvm-shared', 12), ('one-kvm-modalias', 18), ('one-kvm-platform', 19), ('dockerd', 99), ('one-kvm-upgrade-health', 99)):
                if service == 'one-kvm-upgrade-health' and not board['ota_enabled']:
                    (root / 'etc/rc.d' / 'S99one-kvm-upgrade-health').unlink(missing_ok=True)
                    continue
                if service == 'dockerd' and not docker_installed:
                    continue
                if not (root / 'etc/init.d' / service).is_file():
                    raise ValueError(f'required service missing: {service}')
                link = root / 'etc/rc.d' / f'S{order:02d}{service}'
                link.parent.mkdir(exist_ok=True)
                if not link.exists() and not link.is_symlink():
                    link.symlink_to('../init.d/' + service)
            for old_modules in (root / 'etc/modules.d').glob('30-one-kvm-*'):
                old_modules.unlink()
            put(root, 'etc/modules.d/30-one-kvm-' + board['id'],
                ('meson-vdec\nmeson-venc\n' if board['platform'] == 'amlogic' else
                 '' if board['platform'] == 'allwinner' else 'dwc3-of-simple\n') +
                ('brcmfmac\n' if board['id'] == 'seeve-rk3399' else '') +
                'libcomposite\nusb_f_hid\nusb_f_mass_storage\n')
            put(root, 'etc/one-kvm-os-release', json.dumps({
                'board': board['id'], 'arch': board['architecture'], 'platform': board['platform'], 'kernel': release,
                'upgrade_engine': board['upgrade_engine'],
                'version': os_version,
                'layout_version': board['layout_version'], 'layout': board['upgrade_layout'],
                'ota_enabled': board['ota_enabled'],
                'remote_ota_capable': board['ota_enabled'], 'remote_ota_enabled': bool(release_source),
                'upload_upgrade': board['ota_enabled'],
                'boot_payload': {name: digest(boot / name) for name in
                                 (('zImage', 'uInitrd', dtb_directory + '/' + board['dtb']) +
                                  (('uImage',) if board['id'] == 'onecloud' else ()) +
                                  (('boot.cmd', 'boot.scr', 'uEnv.txt') if board['id'] == 'seeve-rk3399' else ()) +
                                  (('boot.cmd', 'boot.scr', 'armbianEnv.txt', '.next', *sunxi_boot.OVERLAYS)
                                   if board['platform'] == 'allwinner' else ()))},
            }, indent=2) + '\n')
            put(root, 'root/.todo_rootfs_resize', 'yes\n')
            prepare_model_metadata(root, workspace, board)
            # Set the requested factory password once when assembling the image.
            # No first-boot script resets an existing password during upgrades.
            shadow = root / 'etc/shadow'
            password_hash = subprocess.check_output(['openssl', 'passwd', '-6', '-stdin'],
                                                     input=b'1234\n').decode().strip()
            entries = shadow.read_text().splitlines()
            roots = [index for index, line in enumerate(entries) if line.startswith('root:')]
            if len(roots) != 1:
                raise ValueError('root account missing or ambiguous in target shadow')
            fields = entries[roots[0]].split(':')
            fields[1] = password_hash
            entries[roots[0]] = ':'.join(fields)
            shadow.write_text('\n'.join(entries) + '\n')
            shadow.chmod(0o600)
            try:
                application_manifest = json.loads((root / 'usr/share/one-kvm/manifest.json').read_text())
            except (OSError, ValueError):
                application_manifest = {}
            configure_luci(root, luci_enabled)
            admin_manifest['luci_enabled'] = luci_enabled
            inittab_sha256 = digest(root / 'etc/inittab')
            run('btrfs', 'subvolume', 'snapshot', '-r', root / 'etc', root / '.snapshots/etc-000')
            run('sync', '-f', root)
        finally:
            # Cleanup only mounts and the loop device created by this invocation.
            for path in reversed(mounted):
                run('umount', path)
            if loop:
                loop_devices.detach(loop, image)
    partition_table = json.loads(subprocess.check_output(['sfdisk', '--json', str(image)], text=True))
    if compress:
        run('xz', '-9', '-T0', '--no-adjust', '--memlimit-compress=4GiB', '-k', image)
    record = {'board': board['id'], 'status': 'assembled', 'kernel': release,
              'layout_version': board['layout_version'], 'partition_table': partition_table,
              'partitions': {'boot_mib': boot_mb, 'rootfs1_mib': root_mb, 'rootfs2_mib': root_mb,
                             'shared_partition': 4, 'shared_filesystem': 'ext4',
                             'shared_size_policy': 'remaining-device-space', 'initial_partition_count': 2,
                             'root_partuuid': root_partuuid, 'root_uuid': root_uuid},
              'ophub_storage': storage_provenance, 'initramfs': initramfs,
              'board_config': board,
              'docker': {'enabled': docker_installed, 'preinstalled': docker_installed,
                         'kernel_support': True, 'data_root': '/mnt/shared/docker', 'storage_driver': 'overlay2'},
              'factory_login': {'ssh_user': 'root', 'default_password': '1234',
                                'password_set_at': 'image-assembly; before factory etc snapshot'},
              'admin': admin_manifest, 'admin_acl_sha256': admin_acl_sha256, 'wifi_firmware': wifi_firmware,
              'regulatory_db': regulatory_db,
              'rootfs_sha256': manifest['rootfs']['sha256'], 'kernel_export': kernel,
              'application': application_manifest,
              'remote_access': remote_clients,
              'native_dependencies': native_dependencies,
              'upstream_lock': json.loads((ROOT / 'config/upstreams.lock.json').read_text()),
              'openwrt_config_sha256': digest(workspace / 'build/openwrt/.config'),
              'assembly_script_sha256': digest(Path(__file__).resolve()),
              'build_parallelism': {name: os.environ.get(variable) for name, variable in
                                    (('make', 'MAKE_JOBS'), ('rust', 'JOBS'), ('ffmpeg_lto', 'FFMPEG_LTO_JOBS'))},
              'build_script_sha256': digest(Path(os.environ.get('ONE_KVM_BUILD_SCRIPT',
                                            ROOT / 'package/one-kvm/build-openwrt.sh'))),
              'boot_resources': {name: digest(source_file(workspace,
                  'ophub_armbian/build-armbian/armbian-files/platform-files/amlogic/bootfs/' + name)) for name in boot_resources},
              'runtime_helpers': {name: digest(ROOT / 'make-openwrt/openwrt-files/common-files' / name)
                                  for name in ('usr/lib/one_kvm_boot.py', 'usr/lib/one_kvm_disk.py', 'usr/lib/one_kvm_ota.py', 'usr/lib/one_kvm_sunxi.py')},
              'inittab_sha256': inittab_sha256,
              'module_loading': {
                  'method': 'procd hotplug + official kmod modprobe; attached-device coldplug',
                  'buses': ['usb', 'hid', 'scsi'],
                  'files': {name: digest(ROOT / 'make-openwrt/openwrt-files/common-files' / name)
                            for name in ('usr/libexec/one-kvm-modalias', 'etc/init.d/one-kvm-modalias',
                                         'etc/hotplug.d/usb/10-one-kvm-modalias',
                                         'etc/hotplug.d/hid/10-one-kvm-modalias',
                                         'etc/hotplug.d/scsi/10-one-kvm-modalias')},
              },
              'source_adaptations': {path.stem: json.loads(path.read_text())
                                     for path in sorted((ROOT / 'config/source-adaptations').glob('*.json'))},
              'bootloader_sha256': digest(bootloader) if bootloader else None,
              'overload_sha256': digest(overload) if overload else None,
              'image': {'path': str(image), 'sha256': digest(image)},
              'compressed_image': {'format': 'img.xz', 'path': str(compressed),
                                   'sha256': digest(compressed)} if compress else None}
    (output / 'image-manifest.json').write_text(json.dumps(record, indent=2) + '\n')
    (output / 'sha256sums').write_text(''.join(
        record[key]['sha256'] + '  ' + Path(record[key]['path']).name + '\n'
        for key in ('image', 'compressed_image') if record[key]))
    return record


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--board', default='n1')
    parser.add_argument('--rootfs', type=Path, required=True)
    parser.add_argument('--kernel-dir', type=Path)
    parser.add_argument('--workspace', type=Path)
    parser.add_argument('--output', type=Path)
    parser.add_argument('--os-version')
    parser.add_argument('--release-source-config', type=Path)
    parser.add_argument('--no-compress', action='store_true')
    parser.add_argument('--filename', help='image filename or stem (.img / .img.xz)')
    parser.add_argument('--disable-luci', action='store_true', help='disable LuCI HTTP service; retain One-KVM and SSH')
    args = parser.parse_args()
    args.workspace = args.workspace or ROOT / 'work' / args.board
    args.kernel_dir = args.kernel_dir or ROOT / 'output/kernel' / args.board
    args.output = args.output or ROOT / 'output/images' / (args.board + '-ophub')
    result = assemble(args.rootfs.resolve(), args.kernel_dir.resolve(),
                      args.workspace.resolve(), args.output.resolve(), args.os_version,
                      args.release_source_config, args.board, compress=not args.no_compress,
                      filename=args.filename, luci_enabled=not args.disable_luci)
    print(f'[组装] 镜像完成：{result["image"]["path"]}', flush=True)
    print(f'[组装] SHA-256：{result["image"]["sha256"]}', flush=True)
    print(f'[组装] 详细产物清单：{args.output / "image-manifest.json"}', flush=True)
