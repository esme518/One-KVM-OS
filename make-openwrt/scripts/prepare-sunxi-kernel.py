#!/usr/bin/env python3
"""Stage the bundled Allwinner ARMv7 patch series in application order."""
import argparse
import fcntl
import json
from pathlib import Path
import shutil
from original_resources import SUNXI_KERNEL_INPUTS, digest, materialize, sunxi_kernel_lock


def series(directory):
    result = []
    for line in (directory / 'series.conf').read_text().splitlines():
        line = line.strip()
        if not line or line.startswith(('#', '-')):
            continue
        path = directory / line
        if not path.is_file() or not path.resolve().is_relative_to(directory.resolve()):
            raise ValueError('Invalid Armbian series entry: ' + line)
        result.append(path)
    return result


def prepare(cache, tarball):
    lock = sunxi_kernel_lock()
    if digest(tarball) != lock['kernel_tarball_sha256']:
        raise ValueError('Armbian kernel source tarball checksum differs')
    cache.mkdir(parents=True, exist_ok=True)
    inputs = materialize(SUNXI_KERNEL_INPUTS)
    if digest(inputs / lock['configuration']) != lock['configuration_sha256']:
        raise ValueError('Armbian source configuration checksum differs')
    records = []
    patches = cache / ('patches-' + inputs.name)
    patches.mkdir(exist_ok=True)
    with (patches / '.lock').open('a') as guard:
        fcntl.flock(guard, fcntl.LOCK_EX)
        expected = set()
        for index, source in enumerate(series(inputs / lock['patchset'])):
            target = patches / f'{index:04d}-{source.name}'
            expected.add(target)
            checksum = digest(source)
            if not target.is_file() or digest(target) != checksum:
                shutil.copyfile(source, target)
            records.append({'source': str(source.relative_to(inputs)), 'sha256': checksum})
        for target in patches.iterdir():
            if target.suffix in ('.patch', '.diff') and target not in expected:
                target.unlink()
        provenance = {'lock': lock, 'patches': records,
                      'source_configuration_sha256': lock['configuration_sha256']}
        record = patches / 'armbian-source.json'
        pending = record.with_suffix('.tmp')
        pending.write_text(json.dumps(provenance, indent=2) + '\n')
        pending.replace(record)
    return patches.resolve()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cache', type=Path, required=True)
    parser.add_argument('--tarball', type=Path, required=True)
    args = parser.parse_args()
    print(prepare(args.cache, args.tarball))
