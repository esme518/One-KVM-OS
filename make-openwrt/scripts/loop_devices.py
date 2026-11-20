"""Task-owned loop allocation, including device nodes in a private container /dev."""
import fcntl
import os
from pathlib import Path
import re
import stat
import subprocess
import time


def device_node(name):
    if not re.fullmatch(r'loop[0-9]+(?:p[1-9][0-9]*)?', name):
        raise ValueError('unexpected loop device name')
    numbers = (Path('/sys/class/block') / name / 'dev').read_text().strip().split(':')
    expected = os.makedev(*map(int, numbers))
    path = Path('/dev') / name
    try:
        info = path.stat()
    except FileNotFoundError:
        os.mknod(path, stat.S_IFBLK | 0o600, expected)
        info = path.stat()
    # Partition minors can change when this same loop is detached and reused.
    # Private container /dev retains the old node and has no udev to refresh it.
    # Replace only a real block node, using the current kernel sysfs identity;
    # this changes no loop allocation and never detaches another task's device.
    if stat.S_ISBLK(info.st_mode) and info.st_rdev != expected and not path.is_symlink():
        path.unlink()
        os.mknod(path, stat.S_IFBLK | 0o600, expected)
        info = path.stat()
    if not stat.S_ISBLK(info.st_mode) or info.st_rdev != expected:
        raise ValueError('loop device node does not match kernel sysfs')
    return path


def attach(image, readonly=False, partitions=True):
    image = Path(image).resolve(strict=True)
    for _ in range(10):
        # LOOP_CTL_GET_FREE creates the kernel loop device. Docker's private
        # /dev does not receive host udev nodes, so materialize this exact node.
        with open('/dev/loop-control', 'rb') as control:
            index = fcntl.ioctl(control.fileno(), 0x4C82)
        loop = device_node('loop' + str(index))
        command = ['losetup'] + (['--read-only'] if readonly else []) + (['--partscan'] if partitions else [])
        result = subprocess.run(command + [str(loop), str(image)], capture_output=True)
        if result.returncode == 0:
            try:
                assert_backing(loop, image)
                return str(loop)
            except Exception:
                # Never detach if ownership could not be established.
                raise ValueError('loop allocation ownership could not be established')
        time.sleep(0.05)
    raise ValueError('could not allocate a task-owned loop device')


def partition_nodes(loop, numbers=(1, 2), timeout=30):
    name = Path(loop).name
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if all((Path('/sys/class/block') / (name + 'p' + str(n)) / 'dev').is_file() for n in numbers):
            return [device_node(name + 'p' + str(n)) for n in numbers]
        time.sleep(0.1)
    raise ValueError('task loop partitions did not appear')


def assert_backing(loop, image):
    backing = subprocess.check_output(['losetup', '--noheadings', '--output', 'BACK-FILE', str(loop)], text=True).strip()
    if Path(backing).resolve() != Path(image).resolve():
        raise ValueError('loop backing file mismatch')


def detach(loop, image):
    assert_backing(loop, image)
    subprocess.run(['losetup', '--detach', str(loop)], check=True)
