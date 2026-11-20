#!/usr/bin/python3
"""Install a matching, signed Docker APK export without downloading kernel APKs."""
import hashlib
import json
import os
from pathlib import Path
import subprocess


def installed_versions(database):
    result = {}
    for entry in database.read_text().split('\n\n'):
        fields = dict(line.split(':', 1) for line in entry.splitlines() if ':' in line and line[:2] in ('P:', 'V:'))
        if 'P' in fields and 'V' in fields:
            result[fields['P']] = fields['V']
    return result


def validate(directory, *, database=Path('/lib/apk/db/installed'), release=None):
    manifest = json.loads((directory / 'manifest.json').read_text())
    if manifest['board'] != 'n1' or (release or os.uname().release) != manifest['kernel_release']:
        raise ValueError('Docker APKs do not match the running N1 kernel')
    installed = installed_versions(database)
    for item in manifest['required_base_kernel_packages']:
        if installed.get(item['name']) != item['version']:
            raise ValueError('Base firmware kernel package differs: ' + item['name'])
    for item in manifest['packages']:
        path = directory / item['file']
        if Path(item['file']).name != item['file'] or path.is_symlink():
            raise ValueError('Unsafe APK path')
        with path.open('rb') as stream:
            if hashlib.file_digest(stream, 'sha256').hexdigest() != item['sha256']:
                raise ValueError('APK checksum differs: ' + item['file'])
    with (directory / 'packages.adb').open('rb') as stream:
        if hashlib.file_digest(stream, 'sha256').hexdigest() != manifest['index_sha256']:
            raise ValueError('APK repository index checksum differs')
    return manifest


def main():
    directory = Path(__file__).resolve().parent
    if os.geteuid() != 0:
        raise PermissionError('Run the Docker installer as root')
    manifest = validate(directory)
    subprocess.run(['/usr/libexec/one-kvm-shared-ready'], check=True)
    # Only keys already trusted by the firmware are used. Never force unsigned
    # packages, fetch a rolling snapshot, or replace the installed kernel.
    subprocess.run(['apk', '--no-network', '--repositories-file', '/dev/null',
                    '--repository', str(directory / 'packages.adb'), 'add',
                    *manifest['requested']], check=True)
    subprocess.run(['/etc/init.d/dockerd', 'enable'], check=True)
    subprocess.run(['/etc/init.d/dockerd', 'start'], check=True)


if __name__ == '__main__':
    main()
