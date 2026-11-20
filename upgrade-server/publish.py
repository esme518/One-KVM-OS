#!/usr/bin/env python3
"""Publish an image and SHA256 metadata into a release directory."""
import argparse
import datetime
import fcntl
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
import release_metadata as ota


def publish(args):
    board = json.loads(args.board.read_text())
    for value in (board['id'], args.channel, args.version):
        ota.identifier(value)
    ota.require(args.artifact.name.endswith(('.img', '.img.xz')), 'Artifact must be .img or .img.xz')
    artifact_format = 'img.xz' if args.artifact.name.endswith('.img.xz') else 'img'
    with args.artifact.open('rb') as stream:
        header = stream.read(6 if artifact_format == 'img.xz' else 512)
        ota.require(header.startswith(b'\xfd7zXZ\x00') if artifact_format == 'img.xz'
                    else len(header) == 512 and header[510:] == b'\x55\xaa',
                    'Artifact content does not match its filename')
    args.root.mkdir(parents=True, exist_ok=True)
    prefix = '/releases/' + '/'.join((board['id'], args.channel, args.version))
    manifest = dict(schema_version=2, device=board['id'], arch=board['architecture'], platform=board['platform'],
        layout_version=board['layout_version'], layout=board['upgrade_layout'], adapter=board['upgrade_engine'],
        channel=args.channel, version=args.version, kernel=args.kernel, published_at=datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'),
        notes=args.notes.read_text() if args.notes else '',
        artifact=dict(path=prefix + '/one-kvm-os_' + board['id'] + '.' + artifact_format,
                      format=artifact_format, sha256=ota.digest(args.artifact),
                      size_bytes=args.artifact.stat().st_size))
    ota.validate(manifest)
    raw = (json.dumps(manifest, ensure_ascii=False, indent=2) + '\n').encode()
    with (args.root / '.publish.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        target = args.root / prefix.lstrip('/')
        ota.require(not target.exists(), 'Release version already exists; use a new version')
        with tempfile.TemporaryDirectory(prefix='.publish-', dir=args.root) as directory:
            staging = Path(directory)
            (staging / 'manifest.json').write_bytes(raw)
            artifact_name = 'one-kvm-os_' + board['id'] + '.' + artifact_format
            shutil.copyfile(args.artifact, staging / artifact_name)
            ota.require(ota.digest(staging / artifact_name) == manifest['artifact']['sha256'], 'Artifact changed while publishing')
            (staging / 'sha256sums').write_text(manifest['artifact']['sha256'] + '  ' + artifact_name + '\n')
            # These two files can also be uploaded directly to a GitHub Release.
            shutil.copyfile(staging / 'manifest.json', staging / ('one-kvm-os_' + board['id'] + '.json'))
            staging.chmod(0o755)
            for path in staging.iterdir():
                path.chmod(0o644)
            target.parent.mkdir(parents=True, exist_ok=True)
            os.rename(staging, target)
    return {'manifest': prefix + '/manifest.json', 'sha256': manifest['artifact']['sha256'], 'version': args.version}


def parser():
    result = argparse.ArgumentParser(description=__doc__)
    result.add_argument('artifact', type=Path)
    for name in ('root', 'board'):
        result.add_argument('--' + name, required=True, type=Path)
    for name in ('version', 'kernel'):
        result.add_argument('--' + name, required=True)
    result.add_argument('--channel', default='stable')
    result.add_argument('--notes', type=Path)
    return result


if __name__ == '__main__':
    try:
        print(json.dumps(publish(parser().parse_args()), ensure_ascii=False))
    except (ValueError, OSError, KeyError) as error:
        sys.exit('Publish rejected: ' + str(error))
