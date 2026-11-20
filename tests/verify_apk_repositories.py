"""Check real APK feeds using a temporary copy of an image's package database."""
import argparse
import datetime
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time


def run(arguments, timeout=300, stdout_only=False):
    environment = dict(os.environ)
    # APK's wget fetcher expects lowercase proxy variables. Keep explicit
    # lowercase settings, and never write the build host proxy into firmware.
    for key in ('HTTP_PROXY', 'HTTPS_PROXY', 'NO_PROXY'):
        if environment.get(key) and not environment.get(key.lower()):
            environment[key.lower()] = environment[key]
    result = subprocess.run([str(item) for item in arguments], env=environment,
                            capture_output=True, text=True, timeout=timeout)
    if result.returncode:
        raise RuntimeError(f'{arguments}\n{result.stdout}{result.stderr}')
    return result.stdout if stdout_only else result.stdout + result.stderr


def verify(manifest_path, apk):
    manifest = json.loads(manifest_path.read_text())
    board = manifest['board_config']
    architecture = board['openwrt_package_arch']
    loop = run(['losetup', '--find', '--show', '--read-only', '--partscan',
                manifest['image']['path']]).strip()
    try:
        with tempfile.TemporaryDirectory(prefix='one-kvm-apk-image-') as directory:
            directory = Path(directory)
            mounted = directory / 'image'
            mounted.mkdir()
            for _ in range(50):
                if Path(loop + 'p2').exists():
                    break
                time.sleep(0.1)
            run(['mount', '-t', 'btrfs', '-o', 'ro,rescue=nologreplay', loop + 'p2', mounted])
            try:
                root = directory / 'apk-root'
                (root / 'etc').mkdir(parents=True)
                (root / 'lib').mkdir()
                shutil.copytree(mounted / 'etc/apk', root / 'etc/apk')
                shutil.copytree(mounted / 'lib/apk', root / 'lib/apk')
                (root / 'var/cache/apk').mkdir(parents=True)
                if (root / 'etc/apk/arch').read_text().strip() != architecture:
                    raise ValueError('Image APK architecture differs from its board profile')
                command = [apk, '--root', root, '--arch', architecture,
                           '--timeout', '20', '--wait', '5']
                update = run(command + ['update'])
                query = json.loads(run(command + [
                    'query', '--from', 'repositories', '--format', 'json',
                    '--fields', 'name,version,arch', 'usbutils'], stdout_only=True))
                if not any(item['name'] == 'usbutils' and item['arch'] == architecture
                           for item in query):
                    raise ValueError(f'USB utilities missing from matching feeds: {query}')
                simulated = run(command + ['--simulate', 'add', 'strace'])
                if 'strace' not in simulated:
                    raise ValueError('No strace installation transaction was resolved')
                downloads = directory / 'download'
                downloads.mkdir()
                fetched = run(command + ['fetch', '--output', downloads, 'strace'])
                files = list(downloads.glob('strace-*.apk'))
                if len(files) != 1:
                    raise ValueError('Expected one downloaded strace package')
                # Official buildbot packages need not carry individual signatures.
                # APK fetch checks payload identity against the trusted, signed
                # repository index (apk-tools src/app_fetch.c fetch_package).
                with files[0].open('rb') as stream:
                    digest = hashlib.file_digest(stream, 'sha256').hexdigest()
                record = {
                    'board': board['id'], 'package_arch': architecture,
                    'image_sha256': manifest['image']['sha256'],
                    'checked_at': datetime.datetime.now(datetime.timezone.utc).isoformat(),
                    'apk_update': update, 'usbutils_repository_query': query,
                    'simulated_strace_install': simulated, 'strace_fetch': fetched,
                    'verified_download': {
                        'file': files[0].name, 'sha256': digest,
                        'verification': 'APK fetch verified payload identity against the trusted signed repository index',
                    },
                    'image_modified': False, 'result': 'passed',
                }
                (manifest_path.parent / 'apk-online-verification.json').write_text(
                    json.dumps(record, indent=2) + '\n')
                return record
            finally:
                run(['umount', mounted])
    finally:
        run(['losetup', '--detach', loop])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--manifest', required=True, type=Path)
    parser.add_argument('--apk', required=True, type=Path,
                        help='Matching host apk-tools 3 executable')
    args = parser.parse_args()
    record = verify(args.manifest.resolve(), args.apk.resolve())
    print(f'{record["board"]}: APK update, usbutils lookup, strace install '
          'simulation and repository-verified download passed')


if __name__ == '__main__':
    main()
