#!/usr/bin/env python3
"""Prepare VM-specific image contents before OpenWrt builds the disk images."""
import argparse
import json
import os
from pathlib import Path
import subprocess
from remote_access import install
from board_profiles import load_board
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'openwrt-files/common-files/usr/lib'))
import one_kvm_vm as vm


def prepare(workspace):
    root = workspace / 'build/openwrt/files'
    install(root, load_board('vm'))
    # The image builder merges this overlay with the default rootfs.
    shadow = root / 'etc/shadow'
    password = subprocess.check_output(['openssl', 'passwd', '-6', '-stdin'], input=b'1234\n').decode().strip()
    default_shadow = workspace / 'build/openwrt/package/base-files/files/etc/shadow'
    entries = default_shadow.read_text().splitlines()
    for index, entry in enumerate(entries):
        if entry.startswith('root:'):
            fields = entry.split(':')
            fields[1] = password
            entries[index] = ':'.join(fields)
    shadow.write_text('\n'.join(entries) + '\n')
    shadow.chmod(0o600)
    release = {'board': 'vm', 'arch': 'x86_64', 'platform': 'x86',
               'version': os.environ.get('ONE_KVM_OS_VERSION', 'testing-vm'),
               'upgrade_engine': vm.ENGINE, 'layout_version': 1, 'layout': vm.LAYOUT,
               'ota_enabled': True, 'remote_ota_capable': True,
               'remote_ota_enabled': True, 'upload_upgrade': True}
    (root / 'etc/one-kvm-os-release').write_text(json.dumps(release, indent=2) + '\n')
    for path in (root / 'etc/uci-defaults/99-one-kvm-vm', root / 'usr/libexec/one-kvm-shared-prepare'):
        path.chmod(0o755)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--workspace', type=Path, required=True)
    prepare(parser.parse_args().workspace.resolve())
