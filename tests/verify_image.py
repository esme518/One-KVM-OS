#!/usr/bin/env python3
"""Read-only integration checks for an assembled board image (requires root)."""
import argparse
import hashlib
import json
import lzma
from pathlib import Path
import re
import struct
import subprocess
import tempfile
import zlib
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "make-openwrt/scripts"))
import loop_devices
import sunxi_image
from root_initramfs import qemu_for_arch
from application_features import FUNCTIONAL_FEATURES
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'make-openwrt/openwrt-files/common-files/usr/lib'))
from one_kvm_boot import validate_initramfs
from one_kvm_disk import read_gpt

LEGACY_USB_DRIVER_PATTERNS = {
    'r8152': ('r8152',),
    'asix': ('asix',),
    'ax88179': ('ax88179_178a',),
    'cdc': ('cdc_ether', 'cdc_ncm', 'rndis_host'),
    'rtl8xxxu': ('rtl8xxxu', 'rtl8192cu'),
    'rtw88': ('rtw88_.*u', '8821cu', '8822bu', '8192eu', '8723du', 'rtl8821cu', 'rtl8822bu', 'rtl8192eu'),
    'mt76': ('mt7601u', 'mt76x0u', 'mt76x2u', 'mt7663u', 'mt7921u', 'mt7925u'),
    'ath9k': ('ath9k_htc',),
}


def run(*args):
    return subprocess.check_output([str(a) for a in args], text=True).strip()


def guest_run(root, qemu, *args):
    """Use the target's real absolute paths without QEMU -L path rewriting.

    Execute the static emulator by descriptor so no host binary or library has
    to be copied into the read-only image. In particular, kmod must resolve its
    module paths inside the target root, just as it does on the actual board.
    """
    child = '''import os, shutil, sys
fd = os.open(shutil.which(sys.argv[2]), os.O_RDONLY)
os.chroot(sys.argv[1])
os.chdir('/')
os.execve(fd, [sys.argv[2], *sys.argv[3:]],
          {'PATH': '/usr/sbin:/usr/bin:/sbin:/bin', 'PYTHONDONTWRITEBYTECODE': '1'})
'''
    return run(sys.executable, '-c', child, root, qemu, *args)


def installed_packages(root, qemu):
    # APK 3 snapshots expose installed-package selection under two spellings.
    # Query the actual guest database and require its core application entry.
    error = None
    for executable in ('/usr/bin/apk', '/sbin/apk'):
        for selection in (('--installed',), ('--from', 'installed')):
            try:
                packages = json.loads(guest_run(root, qemu, executable, '--no-network',
                    'query', *selection, '--format', 'json', '--fields', 'name', '*'))
                names = {p['name'] for p in packages}
                if 'one-kvm' in names:
                    return names
            except (subprocess.CalledProcessError, json.JSONDecodeError) as failure:
                error = failure
    raise ValueError('Cannot read the guest installed-package inventory') from error


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def legacy_payload(path, kind):
    data = path.read_bytes()
    if len(data) < 64:
        raise ValueError('truncated U-Boot image: ' + path.name)
    magic, header_crc, _, size, _, _, payload_crc = struct.unpack('>7I', data[:28])
    header = data[:4] + b'\0' * 4 + data[8:64]
    payload = data[64:]
    if (magic != 0x27051956 or data[29:32] != bytes((2, kind, 0))
            or size != len(payload) or zlib.crc32(header) != header_crc
            or zlib.crc32(payload) != payload_crc):
        raise ValueError('invalid ARM U-Boot header or checksum: ' + path.name)
    return payload


def onecloud_boot_geometry(image, offset):
    """Check the BPB and cluster count, not just the cosmetic FAT type label."""
    with image.open('rb') as stream:
        stream.seek(offset)
        sector = stream.read(512)
    if len(sector) != 512 or sector[510:] != b'\x55\xaa':
        raise ValueError('invalid BOOT filesystem boot sector')
    bytes_per_sector = struct.unpack_from('<H', sector, 11)[0]
    sectors_per_cluster = sector[13]
    reserved = struct.unpack_from('<H', sector, 14)[0]
    fats = sector[16]
    root_entries = struct.unpack_from('<H', sector, 17)[0]
    total = struct.unpack_from('<H', sector, 19)[0] or struct.unpack_from('<I', sector, 32)[0]
    fat16_sectors = struct.unpack_from('<H', sector, 22)[0]
    fat_sectors = fat16_sectors or struct.unpack_from('<I', sector, 36)[0]
    if bytes_per_sector != 512 or sectors_per_cluster != 8:
        raise ValueError('OneCloud legacy U-Boot requires FAT16 with 4 KiB clusters')
    root_sectors = (root_entries * 32 + bytes_per_sector - 1) // bytes_per_sector
    clusters = (total - reserved - fats * fat_sectors - root_sectors) // sectors_per_cluster
    if not (4085 <= clusters < 65525 and fat16_sectors and root_entries):
        raise ValueError('OneCloud legacy U-Boot requires a fixed FAT16 root directory')
    return {'fat_bits': 16, 'bytes_per_sector': bytes_per_sector,
            'sectors_per_cluster': sectors_per_cluster, 'root_entries': root_entries,
            'data_clusters': clusters}


def verify(manifest_path, raw_only=False):
    record = json.loads(manifest_path.read_text())
    board = record['board_config']
    image = Path(record['image']['path'])
    compressed = Path(record['compressed_image']['path']) if record.get('compressed_image') else None
    checks = []

    def check(condition, name):
        if not condition:
            raise ValueError(name)
        checks.append(name)

    check(digest(image) == record['image']['sha256'], 'raw image SHA256')
    if not raw_only:
        check(compressed.name.endswith('.img.xz') and record['compressed_image'].get('format') == 'img.xz',
              'xz image format')
        check(digest(compressed) == record['compressed_image']['sha256'], 'xz image SHA256')
        with lzma.open(compressed, 'rb') as stream:
            check(hashlib.file_digest(stream, 'sha256').hexdigest() == record['image']['sha256'],
                  'xz decompresses to the raw image')
    table = json.loads(run('sfdisk', '--json', image))['partitiontable']['partitions']
    check(len(table) == 2 and table[0]['start'] == board.get('bootfs_start_mib', 4) * 2048,
          'initial board partition layout')
    boot_filesystem = board.get('bootfs_filesystem', 'vfat')
    if board.get('partition_table') == 'gpt':
        check(read_gpt(image)['disk_bytes'] == image.stat().st_size, 'GPT headers and backup entries are valid')
    check(table[0]['size'] == board['bootfs_size_mib'] * 2048, 'BOOT partition size')
    check(table[1]['size'] == board['rootfs_size_mib'] * 2048, 'ROOTFS1 partition size')
    if board['id'] == 'onecloud':
        onecloud_boot_geometry(image, table[0]['start'] * 512)
        check(table[0]['type'] == 'e', 'OneCloud FAT16 LBA partition type')
        check(True, 'OneCloud legacy FAT16 BOOT with 4 KiB clusters')
    loop = None
    mounted = []
    temporary = None
    try:
        loop = loop_devices.attach(image, readonly=True)
        loop_devices.partition_nodes(loop)
        temporary = tempfile.TemporaryDirectory(prefix='verify-one-kvm-image-')
        directory = temporary.name
        boot, root = (Path(directory) / name for name in ('boot', 'root'))
        for path in (boot, root):
            path.mkdir()
        run('mount', '-t', boot_filesystem, '-o', 'ro,noload' if boot_filesystem == 'ext4' else 'ro', loop + 'p1', boot)
        mounted.append(boot)
        run('mount', '-t', 'btrfs', '-o', 'ro,rescue=nologreplay', loop + 'p2', root)
        mounted.append(root)
        info = json.loads((root / 'etc/one-kvm-os-release').read_text())
        custom = record.get('customization')
        if custom and custom.get('drivers') is not None:
            firmware = json.loads((root / 'usr/share/one-kvm/usb-network-firmware.json').read_text())
            check(set(firmware['drivers']) == set(custom['drivers']), 'selected USB firmware groups')
            for name, expected in firmware['files'].items():
                check(digest(root / 'lib/firmware' / name) == expected, 'USB firmware ' + name)
        check(record['partition_table']['partitiontable']['partitions'][1]['size'] == board['rootfs_size_mib'] * 2048, 'requested system partition capacity')
        check(digest(root / 'etc/inittab') == record['inittab_sha256'], 'installed console inittab SHA256')
        if board['platform'] == 'rockchip':
            check('ttyS2::askfirst:/usr/libexec/login.sh' in (root / 'etc/inittab').read_text().splitlines(),
                  'Rockchip serial console uses ttyS2')
        elif board['id'] == 'orangepi-zero':
            check('ttyS0::askfirst:/usr/libexec/login.sh' in (root / 'etc/inittab').read_text().splitlines(),
                  'Orange Pi Zero serial console uses ttyS0')
        else:
            check('tty0::respawnlate:/usr/libexec/one-kvm-hdmi-login' in
                  (root / 'etc/inittab').read_text().splitlines(), 'HDMI banner starts automatically after init')
        check(any(root.glob('usr/lib/python3.*/lib-dynload/_sqlite3*.so')) and
              any(root.glob('usr/lib/python3.*/sqlite3/__init__.py*')), 'HDMI banner SQLite reader runtime')
        check(info['board'] == board['id'] and info['arch'] == board['architecture'], 'board identity')
        if board['kernel_arch'] == 'arm64' and board['emmc_install']:
            for name in ('emmc_autoscript', 'emmc_autoscript.cmd'):
                check((boot / name).is_file(), 'eMMC boot entry exists: ' + name)
                check(digest(boot / name) == record['boot_resources'].get(name),
                      'eMMC boot entry matches recorded ophub resource: ' + name)
            script = legacy_payload(boot / 'emmc_autoscript', 6)
            length, terminator = struct.unpack('>II', script[:8])
            check(terminator == 0 and len(script) == 8 + length
                  and script[8:] == (boot / 'emmc_autoscript.cmd').read_bytes(),
                  'emmc_autoscript header CRC and exact command payload')
        check((root / 'etc/apk/arch').read_text().strip() == board['openwrt_package_arch'], 'APK architecture matches board package ABI')
        feeds = [line for line in (root / 'etc/apk/repositories.d/distfeeds.list').read_text().splitlines()
                 if line and not line.startswith('#')]
        expected_feeds = ([] if board.get('openwrt_cpu') else
                          [f'https://downloads.openwrt.org/snapshots/targets/{board["openwrt_target"]}/packages/packages.adb'])
        expected_feeds += [f'https://downloads.openwrt.org/snapshots/packages/{board["openwrt_package_arch"]}/{name}/packages.adb'
                           for name in ('base', 'luci', 'packages', 'routing', 'telephony', 'video')]
        check(feeds == expected_feeds, 'APK feeds match board ABI and preserve the supported target feed policy')
        check(info['ota_enabled'] == board['ota_enabled'], 'OTA capability matches adapter')
        env_name = 'armbianEnv.txt' if board['platform'] == 'allwinner' else 'uEnv.txt'
        root_key = 'rootdev=UUID=' if board['platform'] == 'allwinner' else 'root=UUID='
        check(root_key + record['partitions']['root_uuid'] in (boot / env_name).read_text(),
              'boot arguments select ROOTFS1 by filesystem UUID')
        if 'cma_mib' in board:
            append = next(line for line in (boot / 'uEnv.txt').read_text().splitlines()
                          if line.startswith('APPEND='))
            check(f'cma={board["cma_mib"]}M' in append.split(), 'board encoder CMA boot argument')
            helper = root / 'usr/libexec/one-kvm-usb-device'
            check(helper.is_file() and bool(helper.stat().st_mode & 0o111),
                  'OneCloud USB role helper is executable')
            service = (root / 'etc/init.d/one-kvm-platform').read_text()
            check(service.index('/usr/libexec/one-kvm-usb-device') <
                  service.index('[ -d /sys/kernel/config/usb_gadget ]'),
                  'USB role selected before configfs early return')
            check((root / 'etc/rc.d/S19one-kvm-platform').is_symlink(), 'platform setup starts before One-KVM')
        for name, expected in info['boot_payload'].items():
            check(digest(boot / name) == expected, 'boot payload ' + name)
        validate_initramfs(boot / 'uInitrd', info['arch'])
        check(True, 'UUID root initramfs contains executable resolver and runtime')
        header = (root / 'usr/bin/one-kvm').read_bytes()[:20]
        check(struct.unpack('<H', header[18:20])[0] == (40 if board['architecture'] == 'arm' else 183),
              'application ELF architecture')
        check(digest(root / 'usr/bin/one-kvm') == record['application']['sha256'], 'application ELF SHA256')
        if record['application'].get('feature_profile') == 'full':
            check(set(FUNCTIONAL_FEATURES).issubset(record['application']['features']),
                  'all eleven application functional features compiled')
        if record['application'].get('extension_clients', {}).get('easyfrp') == 'easyfrpc':
            for binary in ('easyfrpc', 'easytier-core', 'easytier-cli', 'frpc'):
                path = root / 'usr/bin' / binary
                check(path.is_file() and bool(path.stat().st_mode & 0o111), 'preinstalled client ' + binary)
            if record['application'].get('extension_clients', {}).get('gostc') == 'gostc':
                path = root / 'usr/bin/gostc'
                check(path.is_file() and bool(path.stat().st_mode & 0o111), 'preinstalled client gostc')
            check((root / 'etc/modules.d/31-one-kvm-remote-access').read_text() == 'tun\n',
                  'TUN module autoload for EasyTier')
            check((root / 'etc/ssl/certs/ca-certificates.crt').is_file(), 'TLS CA bundle for remote access')
            check(not (root / 'usr/share/one-kvm/remote-access.json').exists()
                  and not (root / 'usr/share/one-kvm/remote-access.lock.json').exists(),
                  'no remote access runtime manifests')
        check((root / 'etc/rc.d/S95one-kvm').is_symlink(), 'application starts at boot')
        module_files = record['module_loading']['files']
        source_files = Path(__file__).resolve().parents[1] / 'make-openwrt/openwrt-files/common-files'
        for name, expected in record.get('runtime_helpers', {}).items():
            check(digest(root / name) == expected == digest(source_files / name),
                  'upgrade runtime helper matches tested source: ' + name)
        for name, expected in module_files.items():
            path = root / name
            check(path.is_file() and digest(path) == expected == digest(source_files / name),
                  'device module loading matches tested source: ' + name)
        check(bool((root / 'usr/libexec/one-kvm-modalias').stat().st_mode & 0o111),
              'device alias helper is executable')
        check((root / 'sbin/kmod').is_file() and bool((root / 'sbin/kmod').stat().st_mode & 0o111),
              'full official kmod is installed for device alias pattern matching')
        for command in ('depmod', 'insmod', 'lsmod', 'modinfo', 'modprobe', 'rmmod'):
            tool = root / 'sbin' / command
            check(tool.is_symlink() and str(tool.readlink()) in ('/sbin/kmod', 'kmod'),
                  command + ' selects the full official kmod tool')
        legacy_options = root / 'etc/modprobe.d/00-openwrt.conf'
        check(legacy_options.is_symlink() and str(legacy_options.readlink()) == '../modules.conf',
              'kmod also reads OpenWrt module options and blacklists')
        qemu = qemu_for_arch(board['kernel_arch'])
        if record['application'].get('feature_profile') == 'full':
            check(record['application']['version'] in guest_run(root, qemu, '/usr/bin/one-kvm', '--version'),
                  'full-featured application executes with target runtime libraries')
            check('GNU bash' in guest_run(root, qemu, '/bin/bash', '--version'),
                  'One-KVM terminal default shell is installed and executable')
            for binary, client in record['remote_access'].items():
                check(digest(root / 'usr/bin' / binary) == client['sha256'],
                      'locked remote client executable SHA256: ' + binary)
                version_arg = 'version' if binary == 'easyfrpc' else '--version'
                output = guest_run(root, qemu, '/usr/bin/' + binary, version_arg)
                check(client['reported_version'] in output,
                      'target remote client executable version: ' + binary)
        ttyd = root / 'usr/bin/ttyd'
        check(ttyd.is_file() and bool(ttyd.stat().st_mode & 0o111),
              'ttyd is installed at the path detected by One-KVM')
        check('ttyd' in guest_run(root, qemu, '/usr/bin/ttyd', '--version').lower(),
              'target ttyd executable and runtime libraries work')
        if (record.get('customization') or {}).get('application_import'):
            runtime = guest_run(root, qemu, '/usr/bin/python3', '-c',
                          'import json,pathlib,re,subprocess,time,fcntl,struct; print("import-v1-runtime")')
            check(runtime == 'import-v1-runtime', 'target Python supports application import v1 and HDMI runtime')
            check((root / 'usr/bin/curl').is_file(), 'target curl runtime is available for application API import')
        kmod = ['-0', 'modprobe', '/sbin/kmod', '-d', '/', '-S', record['kernel'],
                '-C', '/etc/modprobe.d']
        camera_alias = 'usb:v345Fp2131d2100dcEFdsc02dp01ic0Eisc01ip00in00'
        aliases = guest_run(root, qemu, *kmod, '--resolve-alias', camera_alias).splitlines()
        check('uvcvideo' in aliases, 'full kmod resolves a real USB camera device alias')
        dependencies = guest_run(root, qemu, *kmod, '--show-depends', camera_alias)
        check('uvcvideo' in dependencies, 'full kmod resolves USB driver dependencies without inserting modules')
        builtin = (root / 'lib/modules' / record['kernel'] / 'modules.builtin').read_text().splitlines()
        if not any(name.endswith('/ch341.ko') for name in builtin):
            ch341_alias = 'usb:v1A86p7523d8133dcFFdsc00dp00icFFisc01ip02in00'
            check('ch341' in guest_run(root, qemu, *kmod, '--resolve-alias', ch341_alias).splitlines(),
                  'loadable CH341 driver resolves from its real USB device alias')
        check((root / 'etc/rc.d/S18one-kvm-modalias').is_symlink(),
              'attached device discovery starts before platform and One-KVM setup')
        check(not (root / 'etc/modules.d/usb-kernel-export').exists(),
              'USB driver inventory is not preloaded')
        peripheral_boot = (root / ('etc/modules.d/30-one-kvm-' + board['id'])).read_text().splitlines()
        check('uvcvideo' not in peripheral_boot and 'snd-usb-audio' not in peripheral_boot,
              'USB camera and audio drivers are discovered from connected devices')
        if board['id'] == 'onecloud-pro':
            ethernet_boot = root / 'etc/modules.d/06-one-kvm-onecloud-pro-ethernet'
            check(ethernet_boot.is_file() and 'mdio-mux-meson-gxl' in ethernet_boot.read_text().splitlines(),
                  'Pro MDIO mux driver loads before netifd starts Ethernet')
            mdio_alias = 'of:NmdioT(null)Camlogic,gxl-mdio-mux'
            check('mdio_mux_meson_gxl' in guest_run(root, qemu, *kmod, '--resolve-alias', mdio_alias).splitlines(),
                  'Pro Ethernet MDIO device alias resolves to its driver')
            mdio_dependencies = guest_run(root, qemu, *kmod, '--show-depends', 'mdio-mux-meson-gxl')
            check('mdio-mux-meson-gxl.ko' in mdio_dependencies or 'builtin mdio_mux_meson_gxl' in mdio_dependencies,
                  'Pro MDIO mux driver is available to the target module loader')
        excluded=set(custom.get('excluded_packages', [])) if custom else set()
        if 'usbutils' not in excluded:
            usb_tool = root / 'usr/libexec/lsusb-usbutils'
            check(usb_tool.is_file() and bool(usb_tool.stat().st_mode & 0o111), 'usbutils lsusb implementation is executable')
            lsusb = root / 'usr/bin/lsusb'
            check(lsusb.is_symlink() and str(lsusb.readlink()) in
                  ('/usr/libexec/lsusb-usbutils', '../libexec/lsusb-usbutils'), 'lsusb selects usbutils through alternatives')
            usbreset = root / 'usr/bin/usbreset'
            check(usbreset.is_file() and bool(usbreset.stat().st_mode & 0o111), 'usbutils usbreset is executable')
            check((root / 'usr/share/hwdata/usb.ids').is_file(), 'USB vendor and product ID database is preinstalled')
        for package,relative in (('htop','usr/bin/htop'),('net-tools-netstat','usr/libexec/net-tools-netstat'),('net-tools-route','usr/libexec/net-tools-route'),('mii-tool','usr/sbin/mii-tool')):
            if package in excluded:continue
            path = root / relative
            check(path.is_file() and bool(path.stat().st_mode & 0o111), 'preinstalled executable ' + relative)
        for command in ('ifconfig', 'arp'):
            check((root / 'sbin' / command).is_symlink(), 'preinstalled BusyBox network command ' + command)
        for command in ('netstat', 'route'):
            if 'net-tools-'+command in excluded:continue
            path = root / 'sbin' / command
            check(path.is_symlink() and str(path.readlink()) in
                  (f'/usr/libexec/net-tools-{command}', f'../usr/libexec/net-tools-{command}'),
                  'net-tools alternative selected for ' + command)
        mac_hook = root / 'etc/uci-defaults/89-one-kvm-stable-mac'
        if board['id'] in ('onecloud', 'onecloud-pro', 'seeve-rk3399'):
            check(mac_hook.is_file(), 'Stable MAC configured before factory networking and DHCP')
            mac_helper = root / 'usr/libexec/one-kvm-stable-mac'
            check(mac_helper.is_file() and bool(mac_helper.stat().st_mode & 0o111), 'stable MAC helper is executable')
            mac_source = Path(__file__).resolve().parents[1] / 'make-openwrt/openwrt-files/common-files/usr/libexec/one-kvm-stable-mac'
            check(mac_helper.read_bytes() == mac_source.read_bytes(), 'image includes tested stable MAC implementation')
            check(not (root / 'etc/one-kvm-image/eth0.mac').exists(), 'factory image has no device-specific persisted MAC')
        else:
            check(not mac_hook.exists(), 'stable MAC generation is limited to supported boards')
        check((root / 'root/.todo_rootfs_resize').is_file(), 'first boot provisions ROOTFS2 and SHARED')
        provisioner = root / 'usr/sbin/openwrt-tf'
        check(digest(provisioner) == record['ophub_storage']['openwrt-tf']['adapted_sha256'],
              'first-boot provisioner matches recorded ophub adaptation')
        provision_source = Path(__file__).resolve().parents[1] / 'make-openwrt/scripts/ophub-tf-provision.sh'
        expected_provision = provision_source.read_text()
        if board['id'] == 'seeve-rk3399':
            expected_provision = expected_provision.replace('mkfs.btrfs -f -U', 'mkfs.btrfs -f -O ^block-group-tree -U')
        check((expected_provision in provisioner.read_text()) if board.get('partition_table') != 'gpt'
              else ('Expected a GPT partition table' in provisioner.read_text()
                    and 'parted --script --fix' in provisioner.read_text()),
              'image includes tested resumable storage provisioner')
        run('bash', '-n', provisioner)
        if board['id'] in ('onecloud', 'onecloud-pro'):
            rc_local = (Path(__file__).resolve().parents[1] / 'make-openwrt/openwrt-files/different-files'
                        / board['id'] / 'rootfs/etc/rc.local')
            check((root / 'etc/rc.local').read_bytes() == rc_local.read_bytes(),
                  'OneCloud / Pro rc.local switches to steady green after initialization')
        installer = root / 'usr/sbin/openwrt-install-amlogic'
        if board['emmc_install']:
            check(installer.is_file() and installer.read_text().startswith('#!/bin/bash\n'),
                  'ophub Bash eMMC installer')
            check(digest(installer) == record['ophub_storage']['openwrt-install-amlogic']['adapted_sha256'],
                  'eMMC installer matches recorded ophub adaptation')
            run('bash', '-n', installer)
        else:
            check(not installer.exists(), 'incompatible Amlogic eMMC installer is absent')
        check(not (root / 'usr/sbin/one-kvm-install-emmc').exists(), 'standard eMMC command without project alias')
        if board['id'] == 'onecloud':
            check((root / 'etc/model_database.txt').read_text().startswith('805:Xunlei-OneCloud:s805:'),
                  'OneCloud local model 805')
            text = installer.read_text()
            geometry = text[text.index(f'ROOT1="{board["rootfs_size_mib"]}"'):text.index('DST_TOTAL_MB=')]
            result = run('bash', '-c',
                         'uuidgen() { echo 12345678-1234-1234-1234-123456789abc; }; '
                         'blkid() { echo 87654321-02; }; AMLOGIC_SOC=s805; boxtype=805; root_devname=mmcblk0p2;\n'
                         + geometry + '\nprintf "%s %s %s %s %s %s" "$BLANK1" "$BOOT" "$BLANK2" "$ROOT1" "$ROOT2" "$BOOT_PARTITION_TYPE"')
            check(result == f'16 256 0 {board["rootfs_size_mib"]} {board["rootfs_size_mib"]} e', 'S805 eMMC reserved area and FAT16 branch')
        if board['id'] == 'n1':
            text = installer.read_text()
            geometry = text[text.index(f'ROOT1="{board["rootfs_size_mib"]}"'):text.index('DST_TOTAL_MB=')]
            result = run('bash', '-c', 'AMLOGIC_SOC=s905d; boxtype=101;\n' + geometry +
                         '\nprintf "%s %s %s" "$BLANK1" "$BOOT" "$BLANK2"')
            check(result == '68 256 476', 'N1 eMMC root starts at 800 MiB')
        if custom:
            installed = installed_packages(root, qemu)
            check(set(custom['software']).issubset(installed), 'all requested packages installed')
            check(not set(custom.get('excluded_packages', [])) & installed, 'excluded factory packages removed')
            if custom.get('drivers') is not None:
                modules = {p.name.split('.ko')[0] for p in (root / 'lib/modules').rglob('*.ko*')}
                for key, patterns in LEGACY_USB_DRIVER_PATTERNS.items():
                    if key not in custom['drivers']:
                        check(not any(re.fullmatch(pattern, name) for pattern in patterns for name in modules),
                              'disabled USB driver group removed: ' + key)
        if record['docker']['preinstalled']:
            check('Docker version' in guest_run(root, qemu, '/usr/bin/docker', '--version'), 'target Docker CLI executable')
            check('Docker version' in guest_run(root, qemu, '/usr/bin/dockerd', '--version'), 'target Docker daemon executable')
            check((root / 'etc/rc.d/S99dockerd').is_symlink(), 'Docker daemon enabled')
        if not record['docker']['preinstalled']:
            check(not any((root / name).exists() for name in
                          ('usr/bin/docker', 'usr/bin/dockerd', 'usr/bin/containerd',
                           'usr/sbin/runc', 'etc/init.d/dockerd')),
                  'optional Docker components are absent')
        if board['id'] != 'n1':
            check(not (root / 'etc/modules.d/06-one-kvm-n1-wifi').exists(), 'no inherited N1 Wi-Fi overlay')
        network_menu = json.loads((root / 'usr/share/luci/menu.d/luci-mod-network.json').read_text())
        check('uci' not in ((network_menu.get('admin/network/wireless') or {}).get('depends') or {}),
              'wireless menu is not hidden behind stale LuCI menu-cache state')
        if not board['ota_enabled']:
            menu = json.loads((root / 'usr/share/luci/menu.d/luci-mod-system.json').read_text())
            check('admin/system/flash' not in menu, 'unsupported upgrade page hidden')
            check(not (root / 'etc/rc.d/S99one-kvm-upgrade-health').is_symlink(), 'N1 boot health check disabled')
        else:
            menu = json.loads((root / 'usr/share/luci/menu.d/luci-mod-system.json').read_text())
            check(menu['admin/system/flash']['action']['path'] == 'one-kvm/upgrade', 'firmware upgrade menu enabled')
            check((root / 'etc/rc.d/S99one-kvm-upgrade-health').is_symlink(), 'upgrade boot result check enabled')
            script = root / 'usr/libexec/one-kvm-upgrade'
            check(script.read_bytes() == (source_files / 'usr/libexec/one-kvm-upgrade').read_bytes(),
                  'upgrade backend matches tested source')
            run('mount', '--bind', boot, root / 'boot')
            mounted.append(root / 'boot')
            run('mount', '-o', 'remount,bind,ro', root / 'boot')
            runtime = guest_run(root, qemu, '/usr/bin/python3', '-c',
                'import json,pathlib; p="/usr/libexec/one-kvm-upgrade"; '
                'm={"__name__":"upgrade_verify","__file__":p}; '
                'exec(compile(open(p).read(),p,"exec"),m); '
                'm["validate_payload"](pathlib.Path("/boot"),pathlib.Path("/"),json.load(open("/etc/one-kvm-os-release"))); '
                'print("upgrade-runtime-ok")')
            check(runtime == 'upgrade-runtime-ok', 'target Python validates real upgrade kernel/DTB/runtime payload')
        if board['id'] == 'onecloud':
            check((boot / 'uImage').is_file() and (boot / 'boot.scr').is_file(), 'ARM legacy U-Boot payload')
            check(legacy_payload(boot / 'uImage', 2) == (boot / 'zImage').read_bytes(),
                  'uImage header CRC and exact kernel payload')
            script = legacy_payload(boot / 'boot.scr', 6)
            length, terminator = struct.unpack('>II', script[:8])
            check(terminator == 0 and script[8:8 + length] == (boot / 'boot.cmd').read_bytes(),
                  'boot.scr header CRC and exact command payload')
            check('bootm 0x20800000 0x22000000 0x21800000' in (boot / 'boot.cmd').read_text(),
                  'hzyitc kernel/initramfs/DTB load addresses')
            check('0x20800000 ${LINUX}' in (boot / 'boot.cmd').read_text()
                  and 'LINUX=/uImage' in (boot / 'uEnv.txt').read_text(),
                  'OneCloud boot script supports staged kernel upgrades')
        elif board['id'] == 'orangepi-zero':
            reference = record['kernel_export']['armbian_reference']
            with image.open('rb') as stream:
                prefix = stream.read(sunxi_image.BOOT_START)
            check(reference['source_sha256'] == board['reference_image_sha256'], 'locked official Armbian reference')
            check(sunxi_image.preserved_digest(prefix) == reference['prefix']['preserved_sha256'],
                  'original Armbian SPL/U-Boot and reserved bytes unchanged outside MBR entries')
            for name in ('boot.cmd', 'boot.scr', '.next'):
                check(digest(boot / name) == reference['boot_files'][name], 'original Armbian boot resource ' + name)
            check('rootfstype=btrfs\n' in (boot / 'armbianEnv.txt').read_text(), 'Armbian script selects Btrfs OpenWrt root')
            check(not (boot / 'extlinux').exists(), 'original Armbian boot script is the only boot configuration')
            check(run('fdtget', '-t', 's', boot / 'dtb/allwinner' / board['dtb'],
                      '/soc/usb@1c19000', 'dr_mode') == 'peripheral', 'Orange Pi Zero MUSB device mode')
            overlays = [boot / 'dtb/allwinner/overlay' / ('sun8i-h3-' + name + '.dtbo')
                        for name in ('usbhost2', 'usbhost3', 'tve')]
            run('fdtoverlay', '-i', boot / 'dtb/allwinner' / board['dtb'],
                '-o', Path(directory) / 'combined.dtb', *overlays)
            check(True, 'original Armbian overlay selection applies to the new DTB')
            for node in ('/soc/usb@1c1a000', '/soc/usb@1c1a400'):
                check(run('fdtget', '-t', 's', Path(directory) / 'combined.dtb',
                          node, 'status') == 'disabled', 'PHY0 host controller disabled: ' + node)
            check(run('fdtget', '-t', 's', Path(directory) / 'combined.dtb',
                      '/soc/usb@1c1b000', 'status') == 'okay', 'USB-A host controller remains enabled')
        elif board['uboot_overload']:
            check(digest(boot / 'u-boot.ext') == record['overload_sha256'], 'board U-Boot overload')
            if board['id'] == 'onecloud-pro':
                check((boot / 'extlinux/extlinux.conf').is_file(), 'USB/MMC distro boot entry')
        if board['id'] == 'seeve-rk3399':
            with image.open('rb') as stream:
                prefix = stream.read(board['bootfs_start_mib'] * 1024 ** 2)
            check(hashlib.sha256(prefix[:440] + prefix[512:]).hexdigest() == board['loader_preserved_sha256'],
                  'original Seeve loader bytes preserved outside the MBR partition data')
            script = legacy_payload(boot / 'boot.scr', 6)
            length, terminator = struct.unpack('>II', script[:8])
            check(terminator == 0 and script[8:8 + length] == (boot / 'boot.cmd').read_bytes(),
                  'Seeve compiled boot script matches source and CRC')
            dtb = boot / 'dtb/rockchip' / board['dtb']
            for address, mode in (('fe800000', 'peripheral'), ('fe900000', 'host')):
                node = f'/usb@{address}/usb@{address}'
                check(run('fdtget', '-t', 's', dtb, node, 'dr_mode') == mode,
                      'Seeve USB controller mode: ' + mode)
            check(run('fdtget', '-t', 's', dtb, '/mpp-srv', 'compatible') == 'rockchip,mpp-service',
                  'Seeve Rockchip MPP device tree service')
            inventory = (root / 'lib/apk/db/installed').read_text().splitlines()
            check('rkmpp' in record['application']['features'] and
                  {'P:rockchip-mpp', 'P:librga', 'P:libffmpeg'}.issubset(inventory),
                  'One-KVM RKMPP feature and Rockchip runtime packages')
            for name, expected in board['wifi_firmware_sha256'].items():
                check(digest(root / 'lib/firmware/brcm' / name) == expected,
                      'original Seeve BCM4356 firmware ' + name)
        if board['id'] == 'oec-turbo':
            check(guest_run(root, qemu, '/usr/bin/jsonfilter', '-i', '/etc/one-kvm-os-release', '-e', '@.board') == board['id'],
                  'OECT shared mount can identify the board using target jsonfilter')
            check(run('fdtget', '-t', 's', boot / 'dtb/rockchip' / board['dtb'], '/usb@fcc00000', 'dr_mode') == 'peripheral',
                  'OECT OTG controller starts in peripheral mode')
            check(run('fdtget', '-t', 's', boot / 'dtb/rockchip' / board['dtb'], '/usb@fd000000', 'dr_mode') == 'host',
                  'OECT host USB controller is preserved')
            script = legacy_payload(boot / 'boot.scr', 6)
            length, terminator = struct.unpack('>II', script[:8])
            check(terminator == 0 and len(script) == length + 8 and script[8:] == (boot / 'boot.cmd').read_bytes(),
                  'OECT compiled boot script matches its source and CRC')
            runtime = guest_run(root, qemu, '/usr/bin/python3', '-c',
                'import pathlib; p="/usr/libexec/one-kvm-upgrade"; m={"__file__":p,"__name__":"verify_boot"}; '
                'exec(compile(open(p).read(),p,"exec"),m); '
                'assert m["extlinux_values"](pathlib.Path("/boot/extlinux/extlinux.conf").read_text()) == '
                'm["parse_env"](pathlib.Path("/boot/uEnv.txt").read_text()); print("oect-boot-ok")')
            check(runtime == 'oect-boot-ok', 'OECT extlinux and boot.scr select the same UUID and payload')
        if board['id'] == 'onecloud-pro':
            rows = (root / 'etc/model_database.txt').read_text().splitlines()
            check([int(row.split(':')[0]) for row in rows] == [201, 213, 214], 'all Pro eMMC model IDs')
            installer = (root / 'usr/sbin/openwrt-install-amlogic').read_text()
            geometry = installer[installer.index(f'ROOT1="{board["rootfs_size_mib"]}"'):installer.index('DST_TOTAL_MB=')]
            for model, expected in ((201, '68 512 220'), (213, '700 512 220'), (214, '68 512 220')):
                result = run('bash', '-c', f'AMLOGIC_SOC=s912; boxtype={model};\n' + geometry +
                             '\nprintf "%s %s %s" "$BLANK1" "$BOOT" "$BLANK2"')
                check(result == expected, f'ophub eMMC reserved area for model {model}')
    finally:
        for path in reversed(mounted):
            run('umount', path)
        if loop:
            loop_devices.detach(loop, image)
        if temporary:
            temporary.cleanup()
    return {'board': board['id'], 'passed': len(checks), 'checks': checks,
            'hardware_verified': False, 'image_sha256': record['image']['sha256']}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--raw-only', action='store_true', help='verify before unprivileged compression')
    parser.add_argument('--manifest', type=Path, required=True)
    args = parser.parse_args()
    result = verify(args.manifest.resolve(), args.raw_only)
    (args.manifest.parent / 'image-verification.json').write_text(json.dumps(result, indent=2) + '\n')
    print(json.dumps(result, indent=2))
