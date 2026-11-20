"""Bounded GPT validation shared by image imports and firmware upgrades."""
import struct
import zlib

SECTOR = 512
GPT_PREFIX_BYTES = 34 * SECTOR
# Linux filesystem data GUID, encoded in the GPT entry's mixed-endian form.
LINUX_DATA = bytes.fromhex('af3dc60f838472478e793d69d8477de4')
EFI_SYSTEM = bytes.fromhex('28732ac11ff8d211ba4b00a0c93ec93b')
BIOS_BOOT = bytes.fromhex('4861682149646f6e744e656564454649')


def guid_text(data):
    value = (data[:4][::-1] + data[4:6][::-1] + data[6:8][::-1] + data[8:]).hex()
    return '-'.join((value[:8], value[8:12], value[12:16], value[16:20], value[20:]))


def require(value, message):
    if not value:
        raise ValueError(message)


def header(data):
    require(len(data) >= 92 and data[:8] == b'EFI PART', 'Invalid GPT signature')
    revision, size, crc, reserved = struct.unpack_from('<IIII', data, 8)
    require(revision == 0x10000 and size == 92 and reserved == 0, 'Unsupported GPT header')
    require(zlib.crc32(data[:16] + b'\0' * 4 + data[20:size]) == crc, 'GPT header CRC mismatch')
    current, alternate, first, last = struct.unpack_from('<4Q', data, 24)
    entries, count, stride, entries_crc = struct.unpack_from('<QIII', data, 72)
    require(count == 128 and stride == 128, 'Unsupported GPT entry array')
    return dict(current=current, alternate=alternate, first=first, last=last,
                entries=entries, entries_crc=entries_crc, disk_id=data[56:72])


def primary_gpt(data, allow_vm=False):
    data = bytes(data)
    require(len(data) >= GPT_PREFIX_BYTES, 'Truncated GPT prefix')
    require(data[510:512] == b'\x55\xaa' and data[450] == 0xee
            and all(data[i:i + 16] == b'\0' * 16 for i in (462, 478, 494)),
            'Expected a protective GPT MBR without hybrid partitions')
    info = header(data[512:1024])
    require(info['current'] == 1 and info['entries'] == 2 and info['first'] >= 34
            and info['first'] <= info['last'] < info['alternate'] - 32,
            'Invalid primary GPT geometry')
    entries = data[1024:GPT_PREFIX_BYTES]
    require(zlib.crc32(entries) == info['entries_crc'], 'GPT entries CRC mismatch')
    parts = []
    guids = set()
    bios = None
    for index in range(128):
        entry = entries[index * 128:(index + 1) * 128]
        if entry == b'\0' * 128:
            if index < 4:
                parts.append(dict(start=0, size=0, type=0))
            continue
        is_bios = allow_vm and index == 127 and entry[:16] == BIOS_BOOT
        require(is_bios or (index < 4 and (entry[:16] == LINUX_DATA
                or allow_vm and index == 0 and entry[:16] == EFI_SYSTEM)),
                'Unsupported GPT partition type or number')
        first, last = struct.unpack_from('<QQ', entry, 32)
        require(info['first'] <= first <= last <= info['last'], 'GPT partition is outside usable space')
        require(entry[16:32] != b'\0' * 16 and entry[16:32] not in guids, 'Missing or duplicate GPT partition GUID')
        guids.add(entry[16:32])
        part = dict(start=first * SECTOR, size=(last - first + 1) * SECTOR,
                    type=0xef if entry[:16] == EFI_SYSTEM else 0x83)
        require(all(not old['size'] or part['start'] >= old['start'] + old['size']
                    or part['start'] + part['size'] <= old['start'] for old in parts),
                'Overlapping GPT partitions')
        if is_bios:
            bios = part
        else:
            if allow_vm:
                part['partuuid'] = guid_text(entry[16:32])
            parts.append(part)
    info['partitions'] = parts
    info['disk_bytes'] = (info['alternate'] + 1) * SECTOR
    info['raw_entries'] = entries
    if allow_vm:
        info['bios_grub'] = bios
        if bios is None:
            for part in parts:
                part.pop('partuuid', None)
    return info


def read_gpt(path, allow_vm=False):
    with open(path, 'rb') as stream:
        info = primary_gpt(stream.read(GPT_PREFIX_BYTES), allow_vm=allow_vm)
        stream.seek(info['alternate'] * SECTOR)
        backup = header(stream.read(SECTOR))
        require(backup['current'] == info['alternate'] and backup['alternate'] == 1
                and backup['entries'] == info['alternate'] - 32
                and all(backup[key] == info[key] for key in ('first', 'last', 'disk_id', 'entries_crc')),
                'GPT backup header differs from primary')
        stream.seek(backup['entries'] * SECTOR)
        require(stream.read(32 * SECTOR) == info['raw_entries'], 'GPT backup entry array differs')
    return info
