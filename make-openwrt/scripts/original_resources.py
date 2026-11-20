"""Verified, relocatable original inputs; expanded files stay in the build cache."""
import fcntl
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import tarfile
import tempfile

ROOT = Path(__file__).resolve().parents[2]
RESOURCES = ROOT / 'resources'
COVERED_SOURCES = {'ophub_openwrt', 'ophub_armbian', 'uboot', 'luci_amlogic', 'firmware'}
SUNXI_KERNEL_INPUTS = 'orangepi-zero-kernel-inputs'


def digest(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def index():
    return json.loads((RESOURCES / 'manifest.json').read_text())


def sunxi_kernel_lock():
    return index()['bundles'][SUNXI_KERNEL_INPUTS]['source']['lock']


def safe_path(base, name):
    relative = PurePosixPath(name)
    if relative.is_absolute() or '..' in relative.parts or not relative.parts:
        raise ValueError('Unsafe original resource path: ' + name)
    path = base / str(relative)
    if not path.resolve().is_relative_to(base.resolve()):
        raise ValueError('Original resource escapes its directory: ' + name)
    return path


def checked_file(name, record):
    base = materialize(record['bundle']) if 'bundle' in record else RESOURCES
    path = safe_path(base, name)
    if not path.is_file() or path.is_symlink() or path.stat().st_size != record['size'] or digest(path) != record['sha256']:
        raise ValueError('Original resource checksum differs: ' + name)
    return path


def validate_source(key, lock=None):
    data = index()
    if lock is None:
        lock = json.loads((ROOT / 'config/upstreams.lock.json').read_text())
    if data['sources'][key] != lock['sources'][key]:
        raise ValueError('Original resources differ from the upstream source lock: ' + key)
    matches = [(name, record) for name, record in data['files'].items()
               if name.startswith('upstream/' + key + '/')]
    if not matches:
        raise ValueError('No bundled original resources for ' + key)
    for name, record in matches:
        checked_file(name, record)


def source_file(workspace, relative):
    """Prefer the checked-in original file; keep optional checkout compatibility."""
    name = 'upstream/' + relative
    data = index()
    if name in data['files']:
        validate_source(relative.split('/', 1)[0])
        return checked_file(name, data['files'][name])
    return Path(workspace) / 'sources' / relative


def materialize(name, cache=None):
    record = index()['bundles'][name]
    archive = checked_file(record['path'], record)
    cache = Path(cache or os.environ.get('ONE_KVM_RESOURCE_CACHE', ROOT / 'work/original-resources'))
    cache.mkdir(parents=True, exist_ok=True)
    output = cache / (name + '-' + record['sha256'][:16])
    def verify(directory):
        for filename, item in record['files'].items():
            path = safe_path(directory, filename)
            if not path.is_file() or path.is_symlink() or path.stat().st_size != item['size'] or digest(path) != item['sha256']:
                raise ValueError('Expanded original resource checksum differs: ' + filename)
    with (cache / (name + '.lock')).open('a') as guard:
        fcntl.flock(guard, fcntl.LOCK_EX)
        if output.exists():
            if output.is_symlink() or not output.is_dir():
                raise ValueError('Unsafe expanded original resource cache: ' + name)
            verify(output)
            return output
        with tempfile.TemporaryDirectory(prefix='.' + name + '-', dir=cache) as temporary:
            temporary = Path(temporary)
            with tarfile.open(archive, 'r:xz') as stream:
                members = stream.getmembers()
                if (len(members) != len(record['files']) or {m.name for m in members} != record['files'].keys()
                        or any(not m.isfile() or m.size != record['files'][m.name]['size'] for m in members)):
                    raise ValueError('Unexpected files in original resource bundle: ' + name)
                stream.extractall(temporary, filter='data')
            verify(temporary)
            os.rename(temporary, output)
    return output


def archive_path(directory, recorded):
    """Prefer colocated exports, including older manifests with absolute paths."""
    local = Path(directory) / Path(recorded).name
    return local if local.is_file() else Path(directory) / recorded


