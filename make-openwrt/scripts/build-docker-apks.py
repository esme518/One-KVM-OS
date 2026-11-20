#!/usr/bin/env python3
"""Build optional, signed Docker APKs using a prepared One-KVM OS workspace."""
import argparse
import contextlib
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

from docker_profile import configure

ROOT = Path(__file__).resolve().parents[2]


def sha(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


@contextlib.contextmanager
def restore_files(paths):
    originals = {path: path.read_bytes() if path.exists() else None for path in paths}
    try:
        yield
    finally:
        for path, content in originals.items():
            if content is None:
                path.unlink(missing_ok=True)
            else:
                path.write_bytes(content)


def check_workspace(workspace):
    build = workspace / 'build/openwrt'
    record = json.loads((workspace / 'prepare.json').read_text())
    lock = json.loads((ROOT / 'config/upstreams.lock.json').read_text())
    if (record.get('workspace') != str(workspace) or record.get('board') not in ('n1', 'onecloud', 'onecloud-pro')
            or record.get('build_directory') != str(build)
            or record.get('sources') != lock['sources'] or record.get('feeds') != lock['feeds']
            or build.is_symlink()):
        raise ValueError('Expected a configured board workspace matching config/upstreams.lock.json')
    for path, commit in [(build, lock['sources']['openwrt']['commit'])] + [
            (build / 'feeds' / name, item['commit']) for name, item in lock['feeds'].items()]:
        actual = subprocess.check_output(['git', '-C', str(path), 'rev-parse', 'HEAD'], text=True).strip()
        if actual != commit:
            raise ValueError('Source differs from locked commit: ' + str(path))
    if not (build / '.config').is_file():
        raise ValueError('Run ./remake configure before building Docker packages')
    return build, lock


def adapt_recipes(build):
    """Apply packaging changes only; restore the pinned feed after the build."""
    containerd = build / 'feeds/packages/utils/containerd/Makefile'
    text = containerd.read_text()
    old = '{ctr,containerd,containerd-stress,containerd-shim-runc-v2}'
    if text.count(old) != 1:
        raise ValueError('Unexpected pinned containerd install rule')
    containerd.write_text(text.replace(old, '{containerd,containerd-shim-runc-v2}')
                          .replace('PKG_RELEASE:=1\n', 'PKG_RELEASE:=2\n', 1))
    dockerd = build / 'feeds/packages/utils/dockerd/Makefile'
    dockerd.write_text(dockerd.read_text().replace('PKG_RELEASE:=1\n', 'PKG_RELEASE:=2\n', 1))
    init = build / 'feeds/packages/utils/dockerd/files/dockerd.init'
    text = init.read_text()
    marker = 'start_service() {\n'
    if text.count(marker) != 1:
        raise ValueError('Unexpected pinned dockerd init service')
    init.write_text(text.replace(marker, marker +
                    '\t/usr/libexec/one-kvm-shared-ready || { logger -t dockerd "SHARED is not mounted writable"; return 1; }\n', 1))


def export_packages(build, output, requested, lock, run, board_id='n1'):
    board = json.loads((ROOT / 'config/boards' / (board_id + '.json')).read_text())
    apk = build / 'staging_dir/host/bin/apk'
    public_key, private_key = (build / name for name in ('public-key.pem', 'private-key.pem'))
    if not public_key.is_file() or not private_key.is_file():
        raise ValueError('Build signing keys are missing')
    candidates = sorted((build / 'bin').rglob('*.apk'))
    by_filename = {}
    for path in candidates:
        previous = by_filename.get(path.name)
        if previous and sha(previous) != sha(path):
            raise ValueError('Ambiguous APK artifact: ' + path.name)
        by_filename[path.name] = path
    with tempfile.TemporaryDirectory(prefix='docker-export-', dir=build / 'tmp') as temporary:
        temp = Path(temporary)
        keys = temp / 'keys'
        keys.mkdir()
        shutil.copyfile(public_key, keys / 'build.pem')
        index = temp / 'all.adb'
        run([apk, 'mkndx', '--keys-dir', keys, '--sign-key', private_key,
             '--output', index, *by_filename.values()])
        root = temp / 'root'
        for name in ('lib/apk/db/installed', 'etc/apk/world'):
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch()
        result = run([apk, 'query', '--root', root, '--arch', board['openwrt_package_arch'],
                      '--no-network', '--repositories-file', '/dev/null', '--keys-dir', keys,
                      '--repository', index, '--from', 'none', '--recursive',
                      '--format', 'json', '--fields', 'name,version,arch', *requested], capture=True)
        packages = json.loads(result)
        if not set(requested).issubset({item['name'] for item in packages}):
            raise ValueError('Docker dependency resolution failed; inspect the build log')
        kernels = [item for item in packages if item['name'] == 'kernel' or item['name'].startswith('kmod-')]
        userspace = [item for item in packages if item not in kernels]
        for item in userspace:
            filename = item['name'] + '-' + item['version'] + '.apk'
            source = by_filename.get(filename)
            if source is None:
                raise ValueError('Dependency APK missing: ' + filename)
            shutil.copyfile(source, output / filename)
            item.update(file=filename, sha256=sha(source))
        # Kernel APKs from the generic OpenWrt build are intentionally excluded:
        # N1 uses the matching kernel support retained by the base firmware.
        run([apk, 'mkndx', '--keys-dir', keys, '--sign-key', private_key,
             '--output', output / 'packages.adb', *sorted(output.glob('*.apk'))])
    shutil.copyfile(public_key, output / 'build-public-key.pem')
    manifest = {'schema_version': 1, 'board': board_id, 'arch': board['openwrt_package_arch'],
                'kernel_release': board['kernel_version'] + board['kernel_localversion'],
                'requested': requested, 'packages': userspace, 'required_base_kernel_packages': kernels,
                'upstream_lock': lock, 'build_config_sha256': sha(build / '.config'),
                'public_key_sha256': sha(public_key), 'index_sha256': sha(output / 'packages.adb'),
                'excluded_tools': ['ctr', 'containerd-stress']}
    (output / 'manifest.json').write_text(json.dumps(manifest, indent=2) + '\n')
    shutil.copyfile(ROOT / 'package/docker/install.py', output / 'install.py')
    (output / 'README.txt').write_text(
        'Optional Docker packages for the matching One-KVM OS N1 base firmware.\n'
        'Copy this complete directory to the device and run: python3 install.py\n'
        'The installer verifies the base kernel package versions and uses only this signed local repository.\n'
        'The firmware must already trust this build key; build-public-key.pem is supplied for inspection.\n'
        'No kernel APKs, ctr or containerd-stress are distributed. Container data stays under /mnt/shared/docker.\n'
        'Reinstall these optional packages after upgrading to a base firmware without Docker.\n')
    (output / 'sha256sums').write_text(''.join(sha(path) + '  ' + path.name + '\n'
        for path in sorted(output.iterdir()) if path.is_file() and path.name != 'sha256sums'))
    return manifest


def build_packages(workspace, output, jobs, *, compose=False, dockerman=False):
    build, lock = check_workspace(workspace)
    if output.exists():
        raise FileExistsError('Use a new output directory: ' + str(output))
    # A package export must not enter the source/cache tree or overwrite source.
    if output == build or build in output.parents or output == workspace or output in workspace.parents:
        raise ValueError('Package output overlaps the build workspace')
    logs = workspace / 'logs'
    logs.mkdir(exist_ok=True)
    print('Docker APK build log: ' + str(logs / 'docker-apks-build.log'), flush=True)
    requested = ['docker', 'dockerd']
    if compose or dockerman:
        requested.append('docker-compose')
    if dockerman:
        requested += ['luci-app-dockerman', 'luci-i18n-dockerman-zh-cn']
    makefiles = build / 'feeds/packages/utils'
    changed = [build / '.config', build / '.config.old',
               makefiles / 'containerd/Makefile', makefiles / 'dockerd/Makefile',
               makefiles / 'dockerd/files/dockerd.init']
    with (workspace / '.application-build.lock').open('w') as guard:
        fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with (logs / 'docker-apks-build.log').open('w') as log, restore_files(changed):
            def run(arguments, capture=False):
                result = subprocess.run([str(arg) for arg in arguments], cwd=build,
                    env={**os.environ, 'FORCE_UNSAFE_CONFIGURE': '1'}, check=True,
                    stdout=subprocess.PIPE if capture else log, stderr=log, text=True)
                return result.stdout
            run(['./scripts/feeds', 'install', *requested])
            adapt_recipes(build)
            configure(build / '.config', packages=True, compose=compose, dockerman=dockerman)
            run(['make', 'defconfig'])
            options = set((build / '.config').read_text().splitlines())
            if any('CONFIG_PACKAGE_' + name + '=m' not in options for name in requested):
                raise ValueError('Requested Docker packages were dropped by defconfig')
            run(['make', '-j' + str(jobs), 'toolchain/install', 'V=s'])
            targets = ['package/feeds/packages/docker/compile', 'package/feeds/packages/dockerd/compile']
            if compose or dockerman:
                targets += ['package/feeds/packages/docker-compose/compile']
            if dockerman:
                # LuCI translations are built by their application's source
                # target; they do not have a separate package directory.
                targets += ['package/feeds/luci/luci-app-dockerman/compile']
            run(['make', '-j' + str(jobs), 'V=s', *targets])
            output.parent.mkdir(parents=True, exist_ok=True)
            # Publish a complete export, and keep a failed export temporary.
            with tempfile.TemporaryDirectory(prefix='.docker-apks-', dir=output.parent) as temporary:
                staged = Path(temporary) / 'packages'
                staged.mkdir()
                board_id = json.loads((workspace / 'prepare.json').read_text())['board']
                manifest = export_packages(build, staged, requested, lock, run, board_id)
                staged.rename(output)
    return manifest


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--workspace', type=Path, required=True)
    parser.add_argument('--output', type=Path, default=ROOT / 'output/docker-apks')
    parser.add_argument('--jobs', type=int, default=4)
    parser.add_argument('--with-compose', action='store_true')
    parser.add_argument('--with-dockerman', action='store_true', help='also includes Compose and Chinese UI')
    args = parser.parse_args()
    if args.jobs < 1:
        parser.error('--jobs must be positive')
    result = build_packages(args.workspace.resolve(), args.output.resolve(), args.jobs,
                            compose=args.with_compose, dockerman=args.with_dockerman)
    print(f'Built {len(result["packages"])} signed userland APKs under {args.output}')
