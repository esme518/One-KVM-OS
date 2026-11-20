"""Install pinned static remote access clients for an image's architecture."""
import argparse
import hashlib
import json
from pathlib import Path, PurePosixPath
import shutil
import struct
import subprocess
import tarfile
import tempfile
import urllib.request
import zipfile

ROOT = Path(__file__).resolve().parents[2]
LOCK = ROOT / 'config/remote-access.lock.json'


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def download(asset, cache):
    cache.mkdir(parents=True, exist_ok=True)
    target = cache / asset['archive']
    if target.is_file():
        if digest(target) != asset['sha256']:
            raise ValueError('cached remote access archive checksum differs: ' + str(target))
        return target
    # Publish only a complete, verified download, including with concurrent builds.
    with tempfile.TemporaryDirectory(dir=cache, prefix='.download-') as temporary:
        pending = Path(temporary) / target.name
        with urllib.request.urlopen(asset['url'], timeout=120) as response:
            with pending.open('wb') as stream:
                shutil.copyfileobj(response, stream)
        if digest(pending) != asset['sha256']:
            raise ValueError('remote access download checksum differs: ' + asset['archive'])
        pending.replace(target)
    return target


def read_binary(archive, name):
    if zipfile.is_zipfile(archive):
        with zipfile.ZipFile(archive) as source:
            matches = [item for item in source.infolist()
                       if not item.is_dir() and PurePosixPath(item.filename).name == name]
            if len(matches) != 1:
                raise ValueError(f'expected one {name} in {archive.name}')
            return source.read(matches[0])
    with tarfile.open(archive, 'r:gz') as source:
        matches = [item for item in source if item.isfile() and PurePosixPath(item.name).name == name]
        if len(matches) != 1:
            raise ValueError(f'expected one {name} in {archive.name}')
        return source.extractfile(matches[0]).read()


def check_static_elf(path, architecture):
    header = path.read_bytes()[:20]
    expected = {'arm': (1, 40), 'aarch64': (2, 183), 'x86_64': (2, 62)}[architecture]
    if (len(header) != 20 or header[:4] != b'\x7fELF' or header[5] != 1
            or (header[4], struct.unpack('<H', header[18:20])[0]) != expected):
        raise ValueError(f'{path.name}: ELF architecture differs from {architecture}')
    details = subprocess.check_output(['readelf', '-lW', '-dW', str(path)], text=True)
    if 'INTERP' in details or '(NEEDED)' in details:
        raise ValueError(path.name + ': remote access client must be static for OpenWrt musl')


def install(destination, board, cache=None):
    destination = Path(destination)
    cache = Path(cache) if cache else ROOT / 'work/downloads/remote-access'
    lock = json.loads(LOCK.read_text())
    architecture = board['architecture']
    installed = {}
    # Validate every executable before installing any of them.
    with tempfile.TemporaryDirectory(prefix='one-kvm-remote-access-') as temporary:
        staging = Path(temporary)
        for name, spec in lock['tools'].items():
            asset = spec['assets'][architecture]
            archive = download(asset, cache)
            for binary in spec['binaries']:
                path = staging / binary
                path.write_bytes(read_binary(archive, binary))
                path.chmod(0o755)
                check_static_elf(path, architecture)
                installed[binary] = {'version': spec['version'], 'sha256': digest(path),
                                     'reported_version': asset.get('reported_version', spec['version'].lstrip('v')),
                                     'archive_sha256': asset['sha256'], 'url': asset['url']}
        executable_dir = destination / 'usr/bin'
        executable_dir.mkdir(parents=True, exist_ok=True)
        for path in staging.iterdir():
            shutil.copy2(path, executable_dir / path.name)
    licenses = destination / 'usr/share/licenses/one-kvm-remote-access'
    licenses.mkdir(parents=True, exist_ok=True)
    for path in (ROOT / 'config/licenses').glob('remote-access-*.txt'):
        shutil.copyfile(path, licenses / path.name)
    # All board kernel exports ship tun.ko; load it before EasyTier can start.
    modules = destination / 'etc/modules.d/31-one-kvm-remote-access'
    modules.parent.mkdir(parents=True, exist_ok=True)
    modules.write_text('tun\n')
    return installed


if __name__ == '__main__':
    from board_profiles import load_board
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', required=True, type=Path)
    parser.add_argument('--board', default='n1')
    parser.add_argument('--cache', type=Path)
    args = parser.parse_args()
    install(args.root, load_board(args.board), args.cache)
