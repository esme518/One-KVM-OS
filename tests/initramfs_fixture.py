"""Small cpio/mkimage payloads for structural upgrade validation tests."""
import gzip
from pathlib import Path
import subprocess
import tempfile


def write_initramfs(path, arch='arm64', empty=False):
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        if not empty:
            for name in ('init', 'bin/busybox', 'usr/sbin/blkid'):
                file = root / name
                file.parent.mkdir(parents=True, exist_ok=True)
                file.write_bytes(b'#!/bin/sh\nexit 0\n')
                file.chmod(0o755)
            (root / 'bin/sh').symlink_to('busybox')
            (root / 'etc').mkdir()
            (root / 'etc/one-kvm-initramfs').write_text('uuid-root-v1\n')
        paths = ['.'] + [str(p.relative_to(root)) for p in sorted(root.rglob('*'))]
        cpio = subprocess.run(['cpio', '--null', '-o', '-H', 'newc', '--owner=0:0'],
                              input=('\0'.join(paths) + '\0').encode(), cwd=root,
                              check=True, capture_output=True).stdout
        archive = root / 'archive.gz'
        archive.write_bytes(gzip.compress(cpio, mtime=0))
        subprocess.run(['mkimage', '-A', arch, '-O', 'linux', '-T', 'ramdisk', '-C', 'none',
                        '-d', str(archive), str(path)], check=True, capture_output=True)
