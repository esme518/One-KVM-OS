"""Validate the bounded UUID initramfs carried by an upgrade image."""
import io
import gzip
import stat
import struct
import zlib

LIMIT = 16 * 1024 * 1024


def validate_initramfs(path, arch):
    def require(ok, message):
        if not ok:
            raise ValueError('Invalid UUID initramfs: ' + message)

    require(64 < path.stat().st_size <= LIMIT, 'size')
    data = path.read_bytes()
    magic, checksum, _, size, _, _, payload_checksum = struct.unpack('>7I', data[:28])
    require(magic == 0x27051956 and size == len(data) - 64, 'U-Boot header')
    require(data[28:32] == bytes((5, {'arm': 2, 'aarch64': 22}[arch], 3, 0)),
            'U-Boot architecture/type/compression')
    require(zlib.crc32(data[:4] + b'\0' * 4 + data[8:64]) == checksum
            and zlib.crc32(data[64:]) == payload_checksum, 'U-Boot checksum')
    with gzip.GzipFile(fileobj=io.BytesIO(data[64:])) as stream:
        archive = stream.read(LIMIT + 1)
    require(len(archive) <= LIMIT, 'expanded size')
    entries, offset = {}, 0
    while True:
        header = archive[offset:offset + 110]
        require(len(header) == 110 and header[:6] == b'070701', 'newc header')
        fields = [int(header[i:i + 8], 16) for i in range(6, 110, 8)]
        mode, length, name_length = fields[1], fields[6], fields[11]
        offset += 110
        name = archive[offset:offset + name_length]
        require(name_length > 0 and len(name) == name_length and name[-1:] == b'\0', 'newc name')
        name = name[:-1].decode()
        offset = (offset + name_length + 3) & ~3
        content = archive[offset:offset + length]
        require(len(content) == length, 'newc content')
        offset = (offset + length + 3) & ~3
        if name == 'TRAILER!!!':
            break
        if name.startswith('./'):
            name = name[2:]
        require(not name.startswith('/') and '..' not in name.split('/') and name not in entries, 'unsafe/duplicate entry')
        entries[name] = (mode, content)
    for name in ('init', 'bin/busybox', 'usr/sbin/blkid'):
        mode, content = entries.get(name, (0, b''))
        require(stat.S_ISREG(mode) and mode & 0o111 and content, 'missing executable ' + name)
    require(entries.get('etc/one-kvm-initramfs', (0, b''))[1] == b'uuid-root-v1\n',
            'missing UUID resolver; rebuild the image')
    require(entries.get('bin/sh', (0, b''))[1] == b'busybox'
            and stat.S_ISLNK(entries['bin/sh'][0]), 'shell link')
    return entries
