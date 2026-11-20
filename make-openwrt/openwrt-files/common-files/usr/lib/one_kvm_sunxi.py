"""Orange Pi Zero slot booting through the unchanged official Armbian script."""
import re
import shutil

DTB = 'sun8i-h2-plus-orangepi-zero.dtb'
DTB_DIR = 'dtb/allwinner'
OVERLAYS = tuple(DTB_DIR + '/overlay/sun8i-h3-' + name for name in
                 ('usbhost2.dtbo', 'usbhost3.dtbo', 'tve.dtbo', 'fixup.scr'))
STAGED_FILES = ('zImage', 'uInitrd', '.next', DTB_DIR + '/' + DTB, *OVERLAYS)
PAYLOAD_FILES = (*STAGED_FILES, 'boot.cmd', 'boot.scr', 'armbianEnv.txt')
SCRIPT_HASHES = {
    'boot.cmd': '6ba58d26367f8cf8cf70d8768727c3f297cc344c62a88a299c40cf2730862f4b',
    'boot.scr': 'f73cc13367ca5ecab0ede7fa7892e5e9d43ce1572ed11ab68beea5850e54efda',
}
UUID = r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}'
PREFIX = r'/one-kvm-upgrades/[0-9a-f]{24}/'


def require(ok, message):
    if not ok:
        raise ValueError('Armbian: ' + message)


def parse_env(text):
    values = {}
    for line in text.splitlines():
        if not line.strip() or line.startswith('#'):
            continue
        require('=' in line, 'invalid environment line')
        key, value = line.split('=', 1)
        require(re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*', key) and key not in values,
                'invalid or duplicate environment key')
        values[key] = value
    require(re.fullmatch('UUID=' + UUID, values.get('rootdev', '')), 'invalid root UUID')
    require(values.get('rootfstype') == 'btrfs', 'root must be Btrfs')
    require(values.get('fdtfile') == DTB, 'unexpected device tree')
    require(values.get('overlays', '').split() == ['usbhost2', 'usbhost3', 'tve']
            and values.get('overlay_prefix') == 'sun8i-h3', 'unsupported overlay selection')
    require(not re.search(r'(?:^|\s)root(?:fstype)?=', values.get('extraargs', '') + ' ' + values.get('extraboardargs', '')),
            'ambiguous root override')
    prefix = values.get('prefix', '/')
    require(prefix == '/' or re.fullmatch(PREFIX, prefix), 'invalid boot payload prefix')
    if prefix != '/':
        require(values.get('fdtdir') == prefix + DTB_DIR, 'DTB path differs from boot payload')
    else:
        require(values.get('fdtdir', '/dtb/allwinner') in ('/dtb', '/dtb/allwinner'), 'unexpected factory DTB directory')
    return values


def next_env(text, target_uuid, prefix):
    require(re.fullmatch(UUID, target_uuid), 'invalid target UUID')
    require(re.fullmatch(PREFIX, prefix + '/'), 'invalid boot payload prefix')
    values = parse_env(text)
    values.update(rootdev='UUID=' + target_uuid, prefix=prefix + '/', fdtdir=prefix + '/' + DTB_DIR)
    return ''.join(key + '=' + value + '\n' for key, value in values.items())


def validate_boot(boot, checksum):
    for name, expected in SCRIPT_HASHES.items():
        path = boot / name
        require(path.is_file() and not path.is_symlink() and checksum(path) == expected,
                'official boot script changed: ' + name)
    values = parse_env((boot / 'armbianEnv.txt').read_text())
    directory = boot / values.get('prefix', '/').lstrip('/')
    for name in STAGED_FILES:
        path = directory / name
        require(path.is_file() and not path.is_symlink()
                and path.resolve().is_relative_to(boot.resolve()), 'missing/unsafe boot payload: ' + name)
    require((directory / 'zImage').stat().st_size <= 16 * 1024 * 1024, 'kernel exceeds load region')
    require((directory / '.next').stat().st_size == 0, 'invalid mainline marker')
    return values


def stage_payload(source, target, expected, checksum):
    for name in STAGED_FILES:
        destination = target / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source / name, destination)
        require(checksum(destination) == expected[name], 'staged boot checksum mismatch: ' + name)
