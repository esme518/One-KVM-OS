#!/usr/bin/env python3
"""Install the pinned iStoreOS Argon package and product LuCI menu overlay."""
import argparse
import json
from pathlib import Path
import shutil
import subprocess
from stage_files import stage

ROOT = Path(__file__).resolve().parents[2]


def menu(root, upgrade_enabled=True):
    path = root / 'usr/share/luci/menu.d/luci-mod-system.json'
    data = json.loads(path.read_text())
    if not upgrade_enabled:
        data.pop('admin/system/flash', None)
        path.write_text(json.dumps(data, indent=2) + '\n')
        return
    data['admin/system/flash'] = {
        'title': 'Firmware Upgrade', 'order': 70,
        'action': {'type': 'view', 'path': 'one-kvm/upgrade'},
        'depends': {'acl': ['one-kvm-upgrade']},
    }
    path.write_text(json.dumps(data, indent=2) + '\n')


def prepare(workspace):
    spec = json.loads((ROOT / 'config/upstreams.lock.json').read_text())['sources']['luci_argon']
    source = workspace / 'sources/luci_argon'
    if not source.exists():
        source.mkdir(parents=True)
        for arguments in (['init', '--quiet', str(source)],
                          ['-C', str(source), 'remote', 'add', 'origin', spec['url']],
                          ['-C', str(source), 'fetch', '--depth=1', 'origin', spec['commit']],
                          ['-C', str(source), 'checkout', '--quiet', '--detach', 'FETCH_HEAD']):
            subprocess.run(['git', *arguments], check=True)
    actual = subprocess.check_output(['git', '-C', str(source), 'rev-parse', 'HEAD'], text=True).strip()
    dirty = subprocess.check_output(['git', '-C', str(source), 'status', '--porcelain'], text=True).strip()
    if actual != spec['commit'] or dirty:
        raise ValueError('Argon source must match the pinned clean checkout')
    build = workspace / 'build/openwrt'
    dest = build / 'package/one-kvm-os/luci-theme-argon'
    shutil.rmtree(dest, ignore_errors=True)
    shutil.copytree(source, dest, ignore=shutil.ignore_patterns('.git', 'Screenshots'))
    board = json.loads((workspace / 'prepare.json').read_text())['board']
    stage(build / 'files', json.loads((ROOT / 'config/boards' / (board + '.json')).read_text()))
    license_dir = build / 'files/usr/share/licenses/luci-theme-argon'
    license_dir.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source / 'LICENSE', license_dir / 'LICENSE')
    original = build / 'feeds/luci/modules/luci-mod-system/root/usr/share/luci/menu.d/luci-mod-system.json'
    overlay = build / 'files/usr/share/luci/menu.d/luci-mod-system.json'
    overlay.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(original, overlay)
    upgrade_enabled = json.loads((ROOT / 'config/boards' / (board + '.json')).read_text())['ota_enabled']
    menu(build / 'files', upgrade_enabled)
    return {'interface': 'LuCI', 'theme': 'Argon', 'source': spec,
            'firmware_upload': 'one-kvm-upgrade' if upgrade_enabled else None, 'entry': 'independent',
            'one_kvm_defaults': [8080, 8443], 'luci_defaults': [8081, 8444]}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--workspace', type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(prepare(args.workspace.resolve()), indent=2))
