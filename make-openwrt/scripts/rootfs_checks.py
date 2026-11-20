"""Check the rootfs archive actually produced by an administrator build."""
import argparse
import hashlib
import json
from pathlib import Path, PurePosixPath
import tarfile


def verify(rootfs, expected_manifest=None, require_rkmpp=False):
    with tarfile.open(rootfs, 'r:gz') as archive:
        members = {}
        for entry in archive:
            name = str(PurePosixPath(entry.name))
            if name in members:
                raise ValueError('Duplicate rootfs entry: ' + name)
            members[name] = entry

        def regular(name, executable=False):
            entry = members.get(name)
            if entry is None or not entry.isfile() or (executable and not entry.mode & 0o111):
                raise ValueError('Required rootfs file missing or invalid: ' + name)
            return archive.extractfile(entry)

        with regular('lib/apk/db/installed') as stream:
            installed = {line[2:] for line in stream.read().decode().splitlines() if line.startswith('P:')}
        if not {'one-kvm', 'ttyd'}.issubset(installed):
            raise ValueError('Rootfs package inventory is missing one-kvm or ttyd')
        with regular('usr/bin/ttyd', executable=True) as stream:
            if stream.read(4) != b'\x7fELF':
                raise ValueError('Rootfs ttyd is not an ELF executable')
        with regular('usr/share/one-kvm/manifest.json') as stream:
            manifest = json.load(stream)
        if require_rkmpp and ('rkmpp' not in manifest.get('features', [])
                              or not {'rockchip-mpp', 'librga', 'libffmpeg'}.issubset(installed)):
            raise ValueError('Rootfs is missing the One-KVM RKMPP feature or its runtime packages')
        with regular('usr/bin/one-kvm', executable=True) as stream:
            checksum = hashlib.file_digest(stream, 'sha256').hexdigest()
        if checksum != manifest['sha256']:
            raise ValueError('Rootfs application differs from its packaged manifest')
        if expected_manifest is not None:
            expected = json.loads(Path(expected_manifest).read_text())
            if checksum != expected['sha256']:
                raise ValueError('Rootfs contains a stale application; differs from the current build')
        return {'application_sha256': checksum, 'application_version': manifest['version'],
                'ttyd': '/usr/bin/ttyd', 'installed_packages': len(installed)}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--rootfs', type=Path, required=True)
    parser.add_argument('--application-manifest', type=Path)
    args = parser.parse_args()
    print(json.dumps(verify(args.rootfs, args.application_manifest), indent=2))
