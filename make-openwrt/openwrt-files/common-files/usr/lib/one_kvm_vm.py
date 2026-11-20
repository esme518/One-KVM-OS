"""x86 GPT/ext4 and GRUB adapter for the shared firmware upgrade service."""
import json
import os
from pathlib import Path
import re
import shutil
import struct

MIB = 1024 * 1024
BOOT_START = MIB // 4
BOOT_SIZE = 64 * MIB
ROOT_START = BOOT_START + BOOT_SIZE
SLOT_SIZE = 1024 * MIB
SPARE_START = 1089 * MIB
DATA_START = SPARE_START + SLOT_SIZE
UPGRADE_BYTES = 1089 * MIB
DISK_BYTES = 4096 * MIB
ENGINE = 'one-kvm-x86-grub-v1'
LAYOUT = 'vm-gpt-boot-rootfs1-rootfs2-shared-ext4-v1'


def require(ok, message):
    if not ok:
        raise ValueError(message)


def geometry(info, installed=False):
    parts = info['partitions']
    require(info.get('bios_grub') == dict(start=34*512, size=(512-34)*512, type=0x83),
            'VM BIOS boot partition differs')
    require(len(parts) == 4 and parts[0]['start'] == BOOT_START
            and parts[0]['size'] == BOOT_SIZE and parts[0]['type'] in (0x83, 0xef)
            and parts[1]['start'] == ROOT_START and parts[1]['size'] == SLOT_SIZE
            and parts[1]['type'] == 0x83, 'VM BOOT/root geometry differs')
    full = bool(parts[2]['size'] or parts[3]['size'])
    if full:
        require(parts[2]['start'] == SPARE_START and parts[2]['size'] == SLOT_SIZE
                and parts[2]['type'] == 0x83 and parts[3]['type'] == 0x83
                and parts[3]['start'] == DATA_START and parts[3]['size'] >= 128*MIB,
                'VM requires matching root slots and an independent data partition')
        require(parts[3]['start'] + parts[3]['size'] <= info['disk_bytes'] - 33*512,
                'VM data overlaps the backup GPT')
    else:
        require(not installed and info['disk_bytes'] == UPGRADE_BYTES,
                'Single-slot VM disks must be replaced with the A/B image')
    if not installed:
        require(info['disk_bytes'] == (DISK_BYTES if full else UPGRADE_BYTES),
                'Unsupported VM image capacity')
    return parts


def grub(boot_uuid, partuuid, kernel='/boot/vmlinuz'):
    require(re.fullmatch(r'[0-9A-Fa-f-]+', boot_uuid or '') is not None, 'Invalid BOOT UUID')
    require(re.fullmatch(r'[0-9a-fA-F-]{36}', partuuid or '') is not None, 'Invalid root PARTUUID')
    require(re.fullmatch(r'/boot/vmlinuz|/one-kvm-upgrades/[0-9a-f]{24}/vmlinuz', kernel) is not None,
            'Invalid GRUB kernel path')
    return ('# One-KVM OS x86 A/B v1\nset default=0\nset timeout=3\n'
            'serial --unit=0 --speed=115200\nterminal_input console serial\n'
            'terminal_output console serial\n'
            f'# BOOT UUID {boot_uuid}\nset root=(hd0,gpt1)\n'
            'menuentry "One-KVM OS" {\n'
            f'  linux {kernel} root=PARTUUID={partuuid} rootwait console=tty1 console=ttyS0,115200n8 noinitrd\n'
            '}\n')


def grub_root(text):
    values = re.findall(r'(?m)^\s*linux\s+(\S+)\s+root=PARTUUID=([0-9a-fA-F-]{36})(?:\s|$)', text)
    require(len(values) == 1 and text.startswith('# One-KVM OS x86 A/B v1\n'),
            'Missing or ambiguous managed GRUB entry')
    return values[0]


def check_mount(mounts, path, source, fs):
    rows = [row for row in mounts if row[1] == path]
    # OpenWrt block hotplug can stack identical BOOT mounts during first boot.
    # Every visible layer must still belong to the expected disk and be writable.
    require(rows and all(Path(row[0]).resolve() == source and row[2] == fs
                        and 'rw' in row[3].split(',') for row in rows),
            path + ' must be writable on the VM boot disk')


def payload(boot, root, info, api):
    for name in ('usr/libexec/one-kvm-upgrade', 'www/index.html'):
        require((root / name).is_file() and not (root / name).is_symlink(), 'Missing VM runtime: ' + name)
    require(set(info.get('boot_payload', {})) == {'boot/vmlinuz'}, 'Missing VM kernel digest')
    path = boot / 'boot/vmlinuz'
    require(path.is_file() and not path.is_symlink() and path.stat().st_size <= 64*MIB
            and api.sha(path) == info['boot_payload']['boot/vmlinuz'], 'VM kernel checksum differs')
    with path.open('rb') as stream:
        data = stream.read(0x238)
    require(len(data) == 0x238 and data[0x202:0x206] == b'HdrS'
            and struct.unpack_from('<H', data, 0x236)[0] & 1, 'Expected a 64-bit x86 bzImage')
    binary = root / 'usr/bin/one-kvm'
    require(binary.is_file() and not binary.is_symlink(), 'Missing VM application')
    with binary.open('rb') as stream:
        elf = stream.read(20)
    require(elf[:6] == b'\x7fELF\x02\x01' and elf[18:20] == b'\x3e\x00', 'VM application is not x86_64')


def device(api, identity):
    from one_kvm_disk import read_gpt
    require(os.uname().machine == 'x86_64', 'VM adapter requires x86_64')
    mounts = api.mount_table()
    roots = [row for row in mounts if row[1] == '/']
    require(len(roots) == 1 and roots[0][2] == 'ext4', 'VM root must be ext4')
    entries = [row.split() for row in Path('/proc/self/mountinfo').read_text().splitlines()]
    ids = [row[2] for row in entries if row[4] == '/']
    require(len(ids) == 1, 'Ambiguous root mount')
    sysdev = (Path('/sys/dev/block') / ids[0]).resolve(strict=True)
    root = Path('/dev') / sysdev.name
    slot = int((sysdev / 'partition').read_text())
    parent = sysdev.parent.name
    require(slot in (2, 3) and re.fullmatch(r'(?:[hsv]d[a-z]+|nvme\d+n\d+)', parent),
            'Unsupported VM root device')
    disk = Path('/dev') / parent
    require(disk.is_block_device() and root.is_block_device(), 'VM disk is missing')
    info = read_gpt(disk, allow_vm=True)
    parts = geometry(info, installed=True)
    bootdev, shareddev = api.part_device(parent, 1), api.part_device(parent, 4)
    for path, source, fs in (('/boot', bootdev, 'vfat'), ('/mnt/shared', shareddev, 'ext4')):
        check_mount(mounts, path, source, fs)
    rootargs = re.findall(r'(?:^|\s)root=([^\s]+)', Path('/proc/cmdline').read_text())
    require(rootargs == ['PARTUUID=' + parts[slot-1]['partuuid']], 'VM boot root differs')
    env = Path('/boot/boot/grub/grub.cfg').read_text()
    kernel, reference = grub_root(env)
    require(reference == parts[slot-1]['partuuid'] and (Path('/boot') / kernel.lstrip('/')).is_file(),
            'VM GRUB differs from running root')
    target = api.part_device(parent, 5-slot)
    require(not any(Path(row[0]).resolve() == target for row in mounts), 'Inactive VM slot is mounted')
    require(str(target) not in Path('/proc/swaps').read_text(), 'Inactive VM slot is swap')
    return dict(root=str(root), target=str(target), slot=slot, boot='/boot', shared='/mnt/shared',
                target_mounts=[], env=env, slot_size=SLOT_SIZE, identity=identity, extlinux=None,
                partuuid=parts[4-slot]['partuuid'])


def write_slot(dev, job, boot, root, keep, api, config_source):
    info = api.validate_payload(boot, root, dev['identity'])
    target = Path(dev['target'])
    parent = re.sub(r'p?[23]$', '', Path(dev['root']).name)
    expected_boot = api.part_device(parent, 1)
    check_mount(api.mount_table(), dev['boot'], expected_boot, 'vfat')
    require(target.is_block_device() and int(api.cmd('blockdev', '--getsize64', target)) == SLOT_SIZE,
            'VM spare slot size changed')
    require(not any(Path(row[0]).resolve() == target for row in api.mount_table()), 'VM spare slot is mounted')
    newroot = job / 'new-root'
    newroot.mkdir(exist_ok=True)
    api.cmd('mkfs.ext4', '-F', '-m', '0', '-L', 'ROOTFS' + str(4-dev['slot']), target)
    api.cmd('mount', '-t', 'ext4', target, newroot)
    try:
        for entry in root.iterdir():
            if entry.name != 'lost+found':
                api.cmd('cp', '-a', entry, newroot)
        api.restore_settings(config_source, newroot, keep)
        # BOOT is already checked against the parent disk by device().
        boot_source = {str(Path(r[0]).resolve()) for r in api.mount_table() if r[1] == dev['boot']}
        require(len(boot_source) == 1, 'VM BOOT mount changed')
        boot_source = boot_source.pop()
        require(Path(boot_source) == expected_boot, 'VM BOOT changed to another disk')
        check_mount(api.mount_table(), dev['boot'], Path(boot_source), 'vfat')
        boot_uuid = api.cmd('blkid', '-s', 'UUID', '-o', 'value', boot_source)
        (newroot / 'etc/fstab').write_text('UUID=' + api.cmd('blkid', '-s', 'UUID', '-o', 'value', target)
                    + ' / ext4 defaults 0 1\nUUID=' + boot_uuid + ' /boot vfat defaults 0 2\n')
        api.bind_boot_mount(newroot, boot_uuid)
        # Do not rerun factory networking on a configured upgraded guest.
        if keep:
            for name in ('90-one-kvm-os', '95-one-kvm-web', '99-one-kvm-vm'):
                (newroot / 'etc/uci-defaults' / name).unlink(missing_ok=True)
        api.cmd('sync', '-f', newroot)
        api.validate_payload(boot, newroot, dev['identity'])
    finally:
        api.cmd('umount', newroot)
    api.cmd('mount', '-t', 'ext4', '-o', 'ro,noload', target, newroot)
    try:
        api.validate_payload(boot, newroot, dev['identity'])
        for name in ('usr/bin/one-kvm', 'usr/libexec/one-kvm-upgrade', 'etc/shadow'):
            source = config_source if name == 'etc/shadow' else root
            require(api.sha(source / name) == api.sha(newroot / name), 'VM slot readback differs: ' + name)
    finally:
        api.cmd('umount', newroot)
    staged = Path(dev['boot']) / 'one-kvm-upgrades' / job.name
    check_mount(api.mount_table(), dev['boot'], expected_boot, 'vfat')
    staged.mkdir(parents=True, exist_ok=False)
    shutil.copyfile(boot / 'boot/vmlinuz', staged / 'vmlinuz')
    require(api.sha(staged / 'vmlinuz') == info['boot_payload']['boot/vmlinuz'], 'VM staged kernel differs')
    api.cmd('sync', '-f', staged)
    updated = grub(boot_uuid, dev['partuuid'], '/one-kvm-upgrades/' + job.name + '/vmlinuz')
    switch_boot(dev, job, updated, api)


def switch_boot(dev, job, updated, api):
    config = Path(dev['boot']) / 'boot/grub/grub.cfg'
    require(config.is_file() and not config.is_symlink() and config.read_text() == dev['env'], 'VM GRUB changed')
    api.atomic(job / 'uEnv.before.txt', dev['env'])
    api.atomic(job / 'grub.after.cfg', updated)
    try:
        api.atomic(config, updated)
        require(config.read_text() == updated, 'VM GRUB readback differs')
    except Exception as error:
        try:
            api.atomic(config, dev['env'])
            require(config.read_text() == dev['env'], 'VM GRUB restore differs')
        except Exception:
            raise api.BootSwitchError(str(error), True) from error
        raise
