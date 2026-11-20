"""Stage rootfs files in ophub order: common, platform/rootfs, board/rootfs."""
import argparse
import hashlib
import json
from pathlib import Path
import shutil

ROOT = Path(__file__).resolve().parents[2]
FILES = ROOT / 'make-openwrt/openwrt-files'


def configure_luci(root, enabled):
    """Keep recovery over SSH available when the administrator UI is disabled."""
    defaults = root / 'etc/uci-defaults/99-one-kvm-luci'
    marker = root / 'etc/one-kvm-luci-disabled'
    if enabled:
        marker.unlink(missing_ok=True)
        defaults.unlink(missing_ok=True)
        return
    for link in (root / 'etc/rc.d').glob('S*uhttpd'):
        link.unlink()
    defaults.parent.mkdir(parents=True, exist_ok=True)
    defaults.write_text('#!/bin/sh\n/etc/init.d/uhttpd disable\n/etc/init.d/uhttpd stop\nexit 0\n')
    defaults.chmod(0o755)
    marker.write_text('LuCI disabled. Restore over SSH: /etc/init.d/uhttpd enable; /etc/init.d/uhttpd start\n')


def stage_apk_repositories(destination, board):
    """Generate feeds after board overlay cleanup, including reused rootfs."""
    base = 'https://downloads.openwrt.org/snapshots'
    lines = ['# Generated for the selected One-KVM OS board package ABI.']
    if board.get('openwrt_cpu'):
        lines.append('# The armsr target feed uses a different CPU ABI and kernel.')
    else:
        lines.append(f'{base}/targets/{board["openwrt_target"]}/packages/packages.adb')
    lines.extend(f'{base}/packages/{board["openwrt_package_arch"]}/{name}/packages.adb'
                 for name in ('base', 'luci', 'packages', 'routing', 'telephony', 'video'))
    path = destination / 'etc/apk/repositories.d/distfeeds.list'
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('\n'.join(lines) + '\n')


def stage(destination, board):
    destination = Path(destination)
    # A compatible architecture rootfs can be reused for another board.
    # Remove overlays belonging solely to its old board before staging.
    selected = FILES / 'different-files' / board['id'] / 'rootfs'
    for overlay in (FILES / 'different-files').glob('*/rootfs'):
        if overlay == selected:
            continue
        for path in overlay.rglob('*'):
            relative = path.relative_to(overlay)
            if path.is_file() and not (selected / relative).exists():
                target = destination / relative
                if target.is_file() or target.is_symlink():
                    target.unlink()
    for source in (FILES / 'common-files',
                   FILES / 'platform-files' / board['platform'] / 'rootfs',
                   FILES / 'different-files' / board['id'] / 'rootfs'):
        if source.is_dir():
            shutil.copytree(source, destination, dirs_exist_ok=True,
                            ignore=shutil.ignore_patterns('README.md', '__pycache__', '*.pyc', 'test_*.py'))
    stage_apk_repositories(destination, board)
    record = json.loads((ROOT / 'config/wireless-regdb.json').read_text())
    for name, expected in record['files'].items():
        path = destination / 'lib/firmware' / name
        if hashlib.sha256(path.read_bytes()).hexdigest() != expected:
            raise ValueError('Signed regulatory database digest differs: ' + name)
    return record


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--board', default='n1', choices=[p.stem for p in (ROOT / 'config/boards').glob('*.json')])
    args = parser.parse_args()
    stage(args.root, json.loads((ROOT / 'config/boards' / (args.board + '.json')).read_text()))
