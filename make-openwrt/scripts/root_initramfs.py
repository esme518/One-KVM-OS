"""Build the UUID resolver from the image's own BusyBox, blkid and libraries."""
import gzip
import hashlib
import os
from pathlib import Path
import posixpath
import re
import shutil
import stat
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]


def require(condition, message):
    if not condition:
        raise ValueError(message)


def qemu_for_arch(arch):
    """New qemu-user releases use static PIE binaries without a -static suffix."""
    name = {'arm': 'qemu-arm', 'arm64': 'qemu-aarch64'}[arch]
    for candidate in (name + '-static', name):
        executable = shutil.which(candidate)
        if not executable:
            continue
        result = subprocess.run(['readelf', '-l', '-d', '-W', executable],
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        if (result.returncode == 0 and not re.search(r'^\s*INTERP\b', result.stdout, re.M)
                and '(NEEDED)' not in result.stdout):
            return executable
    raise ValueError('A statically linked ' + name + ' or ' + name + '-static is required')


def guest_run(root, qemu, *args):
    """Run the static emulator by descriptor inside the target filesystem."""
    child = '''import os, shutil, sys
fd = os.open(shutil.which(sys.argv[2]), os.O_RDONLY)
os.chroot(sys.argv[1])
os.chdir('/')
os.execve(fd, [sys.argv[2], *sys.argv[3:]],
          {'PATH': '/usr/sbin:/usr/bin:/sbin:/bin', 'PYTHONDONTWRITEBYTECODE': '1'})
'''
    return subprocess.check_output(
        [sys.executable, '-c', child, str(root), str(qemu), *map(str, args)],
        text=True).strip()


def copy_runtime(root, target, guest, visited=None):
    """Copy a target ELF and its exact musl loader/libraries into the initramfs."""
    visited = set() if visited is None else visited
    guest = posixpath.normpath('/' + str(guest).lstrip('/'))
    if guest in visited:
        return
    visited.add(guest)
    source, destination = root / guest.lstrip('/'), target / guest.lstrip('/')
    destination.parent.mkdir(parents=True, exist_ok=True)
    if source.is_symlink():
        value = os.readlink(source)
        destination.symlink_to(value)
        actual = value if value.startswith('/') else posixpath.join(posixpath.dirname(guest), value)
        copy_runtime(root, target, actual, visited)
        return
    require(source.is_file(), 'Initramfs runtime missing: ' + guest)
    shutil.copy2(source, destination)
    with source.open('rb') as stream:
        elf = stream.read(4) == b'\x7fELF'
    if not elf:
        return
    program = subprocess.check_output(['readelf', '-lW', str(source)], text=True)
    dynamic = subprocess.check_output(['readelf', '-dW', str(source)], text=True)
    interpreter = re.search(r'Requesting program interpreter:\s*([^\]]+)', program)
    if interpreter:
        copy_runtime(root, target, interpreter[1], visited)
    for name in re.findall(r'\(NEEDED\).*?\[([^\]]+)\]', dynamic):
        require('/' not in name, 'Unsafe runtime library name')
        path = next((p for p in ('/lib/' + name, '/usr/lib/' + name)
                     if (root / p.lstrip('/')).is_file() or (root / p.lstrip('/')).is_symlink()), None)
        require(path, 'Initramfs library missing: ' + name)
        copy_runtime(root, target, path, visited)


def probe(target, arch):
    # Execute by descriptor inside the staged root; no host binfmt registration
    # or host loader/library fallback is needed.
    child = '''import os, shutil, sys
fd = os.open(shutil.which(sys.argv[2]), os.O_RDONLY)
os.chroot(sys.argv[1]); os.chdir('/')
os.execve(fd, [sys.argv[2], *sys.argv[3:]], {'PATH': '/bin:/usr/sbin'})
'''
    qemu = qemu_for_arch(arch)
    command = [sys.executable, '-c', child, str(target), qemu]
    # OpenWrt disables BusyBox's --list installer, so probe applets directly.
    for applet in ('mount', 'switch_root'):
        result = subprocess.run(command + ['/bin/busybox', applet, '--help'],
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        require('Usage: ' + applet in result.stdout, 'Initramfs BusyBox lacks ' + applet)
    subprocess.run(command + ['/bin/busybox', 'sleep', '0'], check=True)
    subprocess.run(command + ['/bin/busybox', 'sh', '-n', '/init'], check=True)
    require('blkid' in subprocess.check_output(command + ['/usr/sbin/blkid', '-V'], text=True),
            'Initramfs blkid runtime failed')


def build(root, boot, arch, release):
    with tempfile.TemporaryDirectory(prefix='one-kvm-initramfs-') as directory:
        target = Path(directory)
        for name in ('dev', 'proc', 'sys', 'newroot', 'etc'):
            (target / name).mkdir()
        visited = set()
        for name in ('/bin/busybox', '/usr/sbin/blkid'):
            copy_runtime(root, target, name, visited)
        (target / 'bin/sh').symlink_to('busybox')
        os.mknod(target / 'dev/console', stat.S_IFCHR | 0o600, os.makedev(5, 1))
        os.mknod(target / 'dev/null', stat.S_IFCHR | 0o666, os.makedev(1, 3))
        shutil.copyfile(Path(__file__).with_name('root-init'), target / 'init')
        (target / 'init').chmod(0o755)
        (target / 'etc/one-kvm-initramfs').write_text('uuid-root-v1\n')
        probe(target, arch)
        paths = ['.'] + [str(p.relative_to(target)) for p in sorted(target.rglob('*'))]
        archive = subprocess.run(['cpio', '--null', '-o', '-H', 'newc', '--owner=0:0', '--reproducible'],
                                 input=('\0'.join(paths) + '\0').encode(), cwd=target,
                                 check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE).stdout
        ramdisk = boot / ('initrd.img-' + release)
        ramdisk.write_bytes(gzip.compress(archive, mtime=0))
        subprocess.run(['mkimage', '-A', arch, '-O', 'linux', '-T', 'ramdisk', '-C', 'none',
                        '-n', 'One-KVM UUID root', '-d', str(ramdisk), str(boot / 'uInitrd')], check=True)
        shutil.copyfile(boot / 'uInitrd', boot / ('uInitrd-' + release))
        sys.path.insert(0, str(ROOT / 'make-openwrt/openwrt-files/common-files/usr/lib'))
        from one_kvm_boot import validate_initramfs
        validate_initramfs(boot / 'uInitrd', {'arm': 'arm', 'arm64': 'aarch64'}[arch])
        return {'format': 'uuid-root-v1', 'sha256': hashlib.sha256((boot / 'uInitrd').read_bytes()).hexdigest(),
                'uncompressed_bytes': len(archive), 'runtime_files': paths}


