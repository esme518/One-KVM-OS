#!/usr/bin/env python3
"""Apply the hash-bound Wi-Fi ACK fix to a package payload or image root."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parents[2]


def prepare(root):
    record = json.loads((ROOT / 'config/source-adaptations/wifi-scripts.json').read_text())
    path = root / record['upstream_file']
    current = hashlib.sha256(path.read_bytes()).hexdigest()
    patch = ROOT / record['patch']
    if hashlib.sha256(patch.read_bytes()).hexdigest() != record['patch_sha256']:
        raise ValueError('Wi-Fi patch digest differs')
    if current == record['source_sha256']:
        subprocess.run(['patch', '-d', str(root), '-p1', '--batch', '--forward',
                        '-i', str(patch)], check=True)
    elif current != record['adapted_sha256']:
        raise ValueError('Wi-Fi common.uc differs from locked source and adaptation')
    if hashlib.sha256(path.read_bytes()).hexdigest() != record['adapted_sha256']:
        raise ValueError('Wi-Fi adaptation output differs')
    target = root / 'usr/share/one-kvm/wifi-runtime.json'
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(record, indent=2) + '\n')
    return record


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, required=True)
    print(json.dumps(prepare(parser.parse_args().root.resolve()), indent=2))
