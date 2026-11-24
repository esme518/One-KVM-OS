#!/usr/bin/env python3
"""Snapshot local One-KVM edits or fetch a remote revision, without application patches."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

METADATA = '.one-kvm-os-source.json'
SOURCE_LOCK = Path(__file__).with_name('source.lock.json')


def run(*args, cwd=None):
    command = ['git']
    if cwd is not None:
        command += ['-c', f'safe.directory={Path(cwd).resolve()}']
    return subprocess.check_output(command + list(args), cwd=cwd).decode().strip()


def canonical_hash(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def file_record(path):
    if path.is_symlink():
        return {'symlink': os.readlink(path)}
    if not path.is_file():
        raise ValueError(f'unsupported source entry (including submodules): {path}')
    return {'sha256': hashlib.sha256(path.read_bytes()).hexdigest(),
            'mode': 0o755 if path.stat().st_mode & 0o111 else 0o644}


def validate_snapshot(source):
    metadata = json.loads((source / METADATA).read_text())
    expected = metadata.pop('source_manifest_sha256')
    if metadata.get('schema_version') != 2 or metadata.get('application') != 'one-kvm':
        raise ValueError('unsupported application source metadata; prepare source again')
    if canonical_hash(metadata) != expected or canonical_hash(metadata['files']) != metadata['source_sha256']:
        raise ValueError('application source metadata checksum mismatch')
    for name, record in metadata['files'].items():
        path = Path(name)
        if path.is_absolute() or '..' in path.parts or name == METADATA:
            raise ValueError(f'unsafe source filename: {name}')
        entry = source / path
        if not entry.parent.resolve().is_relative_to(source.resolve()) or file_record(entry) != record:
            raise ValueError(f'application source changed after preparation: {name}')
    metadata['source_manifest_sha256'] = expected
    return metadata


def prepare(source_repo, output, *, source_url=None, ref=None, refresh=False):
    output = output.absolute()
    if source_repo is not None:
        if source_url:
            raise ValueError('choose source-repo or source-url')
        if ref:
            raise ValueError('ref is only supported for a remote source; local copies use the current working tree')
        source_repo = source_repo.resolve()
        if not source_repo.is_dir():
            raise ValueError(f'local One-KVM source missing: {source_repo}; provide source-url to fetch remotely')
        if output.resolve().is_relative_to(source_repo) or source_repo.is_relative_to(output.resolve()):
            raise ValueError('source and output directories must not overlap')
    elif not source_url:
        lock = json.loads(SOURCE_LOCK.read_text())
        source_url = lock['url']
        ref = ref or lock['commit']
    if output.exists() or output.is_symlink():
        if not refresh or output.is_symlink():
            raise ValueError('output already exists; refusing to replace it')
        # Only refresh a directory owned by this preparation tool.
        marker = output / METADATA
        if not marker.is_file():
            raise ValueError('output is not a managed application snapshot')
        previous = json.loads(marker.read_text())
        if previous.get('schema_version') != 2 or previous.get('application') != 'one-kvm':
            raise ValueError('output is not a managed application snapshot')
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='.one-kvm-source-', dir=output.parent) as temporary:
        temporary = Path(temporary)
        if source_url:
            source_repo = temporary / 'remote'
            source_repo.mkdir()
            run('init', '-q', cwd=source_repo)
            run('remote', 'add', 'origin', source_url, cwd=source_repo)
            run('fetch', '--depth=1', 'origin', ref or 'HEAD', cwd=source_repo)
            run('checkout', '--quiet', '--detach', 'FETCH_HEAD', cwd=source_repo)
        commit = run('rev-parse', 'HEAD', cwd=source_repo)
        tree = run('rev-parse', 'HEAD^{tree}', cwd=source_repo)
        filenames = subprocess.check_output(
            ['git', '-c', f'safe.directory={source_repo}', 'ls-files', '-z',
             '--cached', '--others', '--exclude-standard'], cwd=source_repo)
        checkout = temporary / 'checkout'
        checkout.mkdir()
        files = {}
        for name in sorted(set(os.fsdecode(item) for item in filenames.split(b'\0') if item)):
            if name == METADATA:
                continue
            path = source_repo / name
            if not path.exists() and not path.is_symlink():
                continue  # Preserve locally deleted tracked files.
            if not path.parent.resolve().is_relative_to(source_repo):
                raise ValueError(f'source entry traverses a symlink outside the repository: {name}')
            record = file_record(path)
            if path.is_symlink() and (Path(record['symlink']).is_absolute()
                                      or not path.resolve().is_relative_to(source_repo)):
                raise ValueError(f'source symlink must be relative and stay inside the repository: {name}')
            destination = checkout / name
            destination.parent.mkdir(parents=True, exist_ok=True)
            if path.is_symlink():
                destination.symlink_to(os.readlink(path))
            else:
                shutil.copyfile(path, destination)
                destination.chmod(record['mode'])
            if file_record(destination) != record:
                raise ValueError(f'source changed while copying: {name}; retry preparation')
            files[name] = record
        metadata = {'schema_version': 2, 'application': 'one-kvm',
                    'source_mode': 'remote' if source_url else 'local',
                    'source_location': source_url or str(source_repo),
                    'source_ref': (ref or 'HEAD') if source_url else None,
                    'source_commit': commit, 'source_tree': tree,
                    'source_dirty': bool(run('status', '--porcelain', cwd=source_repo)),
                    'source_sha256': canonical_hash(files), 'files': files}
        metadata['source_manifest_sha256'] = canonical_hash(metadata)
        (checkout / METADATA).write_text(json.dumps(metadata, indent=2) + '\n')
        if output.exists():
            # Keep generated assets/caches when the source is unchanged and intact.
            if previous == metadata:
                validate_snapshot(output)
                return output
            retired = temporary / 'previous'
            output.rename(retired)
            try:
                checkout.rename(output)
            except OSError:
                retired.rename(output)
                raise
            # Generated web directories are excluded from source provenance.
            # The build's web input hash decides whether they remain usable.
            for name in ('web/node_modules', 'web/dist'):
                artifact = retired / name
                destination = output / name
                if artifact.is_dir() and not artifact.is_symlink() and not destination.exists():
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    artifact.rename(destination)
        else:
            checkout.rename(output)
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sources = parser.add_mutually_exclusive_group()
    sources.add_argument('--source-repo', type=Path, help='local working tree, including uncommitted source edits')
    sources.add_argument('--source-url', help='Git remote URL (default: source.lock.json)')
    parser.add_argument('--ref', help='remote branch, tag, or commit (default: locked commit, or HEAD with --source-url)')
    parser.add_argument('--output', required=True, type=Path)
    parser.add_argument('--refresh', action='store_true', help='refresh only a snapshot previously created by this tool')
    parser.add_argument('--verify', action='store_true', help='verify an existing source snapshot without copying or fetching')
    args = parser.parse_args()
    if args.verify:
        validate_snapshot(args.output)
        print(f'Verified One-KVM source: {args.output}')
    else:
        prepared = prepare(args.source_repo, args.output, source_url=args.source_url,
                           ref=args.ref, refresh=args.refresh)
        print(f'Prepared One-KVM application source: {prepared}')


if __name__ == '__main__':
    try:
        main()
    except (ValueError, KeyError, TypeError, OSError, subprocess.CalledProcessError) as error:
        print(f'Cannot prepare One-KVM source: {error}', file=sys.stderr)
        sys.exit(1)
