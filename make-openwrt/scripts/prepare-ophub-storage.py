#!/usr/bin/env python3
"""Adapt locked ophub storage scripts without altering their source checkouts."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
from original_resources import source_file

ROOT = Path(__file__).resolve().parents[2]
S805_PATCH = ROOT / 'make-openwrt/patches/storage/0001-openwrt-install-amlogic-add-s805-onecloud.patch'

INPUTS = {
    'openwrt-tf': ('ophub_openwrt/make-openwrt/openwrt-files/common-files/usr/sbin/openwrt-tf',
                   '467385aa19a8336bb29a42fd02898bfbc70a1d5c6ce1ff65c648a4257f026e11'),
    'openwrt-install-amlogic': ('luci_amlogic/luci-app-amlogic/root/usr/sbin/openwrt-install-amlogic',
                               '7a4e71d3f6a82f2905d6ad7a274e670c44a88b8c0b1fda2b725af0a9b98ad632'),
    'openwrt-backup': ('luci_amlogic/luci-app-amlogic/root/usr/sbin/openwrt-backup',
                       'fba91292c63f836cbf20764588c4464b91c48813c66be36ed56673a7beb28446'),
}


def replace_one(text, old, new):
    if text.count(old) != 1:
        raise ValueError('expected source branch missing or ambiguous: ' + old[:70])
    return text.replace(old, new, 1)


def adapt_usb(text, rootfs_size_mib=1024, partition_table='dos'):
    # Keep ophub's disk detection and entry point, but make provisioning resumable.
    start = text.index('    # Check whether partition is required\n')
    end = text.index('\n}\n', start)
    text = text[:start] + text[end:]
    start = text.index('create_new_partition() {\n')
    end = text.index('\n# Show welcome message\n', start)
    provision = (Path(__file__).with_name('ophub-tf-provision.sh')).read_text()
    provision = replace_one(provision, 'ROOTFS_MB=1024', f'ROOTFS_MB={rootfs_size_mib}')
    if partition_table == 'gpt':
        provision = replace_one(provision, '== dos ]] || error_msg "Expected a DOS partition table"',
                                '== gpt ]] || error_msg "Expected a GPT partition table"\n'
                                '    parted --script --fix "/dev/${DISK_NAME}" print >/dev/null || error_msg "GPT geometry repair failed"')
        begin = provision.index('    # libparted may replace the DOS disk ID;')
        id_end = provision.index('    if [[ ! -b "${rootfs}" ]]; then', begin)
        provision = provision[:begin] + '    restore_disk_id() { :; }\n\n' + provision[id_end:]
    elif partition_table != 'dos':
        raise ValueError('Unsupported partition table')
    return text[:start] + provision + '\n' + text[end:]


def adapt_emmc(text, board_id="n1", rootfs_size_mib=1024):
    if type(rootfs_size_mib) is not int or not 1024 <= rootfs_size_mib <= 8192 or rootfs_size_mib % 256:
        raise ValueError("invalid rootfs capacity")
    if board_id == 'onecloud':
        # Apply the S805 board branch to the pinned upstream shell script;
        # partitioning, formatting, copying and snapshots remain ophub's flow.
        with tempfile.TemporaryDirectory(prefix='ophub-s805-') as directory:
            path = Path(directory) / 'openwrt-install-amlogic'
            path.write_text(text)
            subprocess.run(['patch', '--batch', '--forward', '--silent', '-p1', '-i', str(S805_PATCH)],
                           cwd=directory, check=True)
            text = path.read_text()
    text = replace_one(text, 'ROOT1="1280"\nROOT2="1280"', f'ROOT1="{rootfs_size_mib}"\nROOT2="{rootfs_size_mib}"')
    # N1's stock bootloader can overwrite bytes near 796 MiB. Preserve 800 MiB.
    old = ('elif [[ "${AMLOGIC_SOC}" == "s912" || "${AMLOGIC_SOC}" == "s905d" ]]; then\n'
           '    BOOT="512"\n    BLANK1="68"\n    BLANK2="220"')
    new = ('elif [[ "${AMLOGIC_SOC}" == "s912" || "${AMLOGIC_SOC}" == "s905d" ]]; then\n'
           '    BOOT="256"\n    BLANK1="68"\n    BLANK2="476"')
    if board_id == "n1":
        # Keep the upstream S912 branch unchanged for Pro model selection.
        new = new.replace('"${AMLOGIC_SOC}" == "s912" || ', "") + "\n" + old
        text = replace_one(text, old, new)
    text = replace_one(text, 'SHARED_FSTYPE="${4}"', 'SHARED_FSTYPE="ext4" # One-KVM profile: same filesystem on USB and eMMC')
    begin = text.index('# When there is no input parameter, select manually\n', text.index('echo "Create a shared file system."'))
    end = text.index('mkdir -p /mnt/${EMMC_NAME}p4/docker', begin)
    text = text[:begin] + ('mkfs.ext4 -F -m 0 -L EMMC_SHARED /dev/${EMMC_NAME}p4 || error_msg "SHARED formatting failed"\n'
                          'mount -t ext4 -o noatime /dev/${EMMC_NAME}p4 /mnt/${EMMC_NAME}p4 || error_msg "SHARED mount failed"\n') + text[end:]
    # Retain the product Docker settings; do not inject upstream registry mirrors.
    begin = text.index('        cat >etc/docker/daemon.json <<EOF\n')
    end = text.index('        # change data_root value', begin)
    text = text[:begin] + '        # Docker configuration is supplied by the One-KVM profile.\n\n' + text[end:]
    # The raw image boots by filesystem UUID and this installer assigns a new
    # Btrfs UUID while formatting ROOTFS1, so point the boot configuration at it.
    old = 's|UUID=[^ ]*|UUID=${ROOTFS1_UUID}|'
    if text.count(old) != 2:
        raise ValueError('expected two boot configuration root UUID rewrites')
    text = text.replace(old, 's#root=(PARTUUID|UUID)=[^ ]*#root=UUID=${ROOTFS1_UUID}#')
    text = replace_one(text, '        echo "Edit uEnv.txt ..."',
        '        ROOTFS1_UUID="$(blkid -s UUID -o value /dev/${EMMC_NAME}p2)"\n'
        '        [[ -n "${ROOTFS1_UUID}" ]] || error_msg "ROOTFS1 UUID missing"\n'
        '        echo "Edit uEnv.txt ..."')
    return text


def prepare(workspace, destination, board_id="n1", rootfs_size_mib=1024):
    record = {}
    scripts = destination / 'usr/sbin'
    scripts.mkdir(parents=True, exist_ok=True)
    for name, (relative, expected) in INPUTS.items():
        if board_id in ('oec-turbo', 'orangepi-zero', 'seeve-rk3399') and name != 'openwrt-tf':
            continue
        raw = source_file(workspace, relative).read_bytes()
        if hashlib.sha256(raw).hexdigest() != expected:
            raise ValueError('locked storage source digest differs: ' + name)
        text = raw.decode()
        if name == 'openwrt-tf':
            text = adapt_usb(text, rootfs_size_mib, 'gpt' if board_id == 'oec-turbo' else 'dos')
            if board_id == 'seeve-rk3399':
                text = replace_one(text, 'mkfs.btrfs -f -U', 'mkfs.btrfs -f -O ^block-group-tree -U')
        elif name == 'openwrt-install-amlogic':
            text = adapt_emmc(text, board_id, rootfs_size_mib)
        (scripts / name).write_text(text)
        subprocess.run(['bash', '-n', str(scripts / name)], check=True)
        (scripts / name).chmod(0o755)
        record[name] = {'source_sha256': expected, 'adapted_sha256': hashlib.sha256(text.encode()).hexdigest()}
        if board_id == 'onecloud' and name == 'openwrt-install-amlogic':
            record[name]['board_patch_sha256'] = hashlib.sha256(S805_PATCH.read_bytes()).hexdigest()
    provenance = destination / 'usr/share/one-kvm/ophub-storage.json'
    provenance.parent.mkdir(parents=True, exist_ok=True)
    provenance.write_text(json.dumps(record, indent=2) + '\n')
    return record


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--workspace', type=Path, required=True)
    parser.add_argument('--destination', type=Path, required=True)
    parser.add_argument('--board', default='n1', choices=[path.stem for path in (ROOT / 'config/boards').glob('*.json')])
    args = parser.parse_args()
    print(json.dumps(prepare(args.workspace.resolve(), args.destination.resolve(), args.board), indent=2))
