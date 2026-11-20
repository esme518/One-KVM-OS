#!/usr/bin/env python3
"""Stage the application's Ventoy boot resources, decompressed for runtime use."""
import argparse
from pathlib import Path
import subprocess


def stage(source: Path, output: Path):
    sizes = {'boot.img': 512, 'core.img': 2047 * 512,
             'ventoy.disk.img': 32 * 1024 * 1024}
    resources = {}
    for name, size in sizes.items():
        path = source / name
        if path.is_file():
            data = path.read_bytes()
        else:
            data = subprocess.check_output(['xz', '--decompress', '--stdout',
                                            str(source / (name + '.xz'))])
        if len(data) != size:
            raise ValueError(f'Invalid Ventoy resource {name}: {len(data)} bytes, expected {size}')
        resources[name] = data
    output.mkdir(parents=True, exist_ok=True)
    for name, data in resources.items():
        (output / name).write_bytes(data)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    stage(args.source, args.output)
