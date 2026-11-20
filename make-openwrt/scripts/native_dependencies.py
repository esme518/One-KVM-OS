"""Stage native packages following the pinned One-KVM ARM64 source inputs."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import shutil

ROOT = Path(__file__).resolve().parents[2]
LOCK = ROOT / 'config/native-dependencies.lock.json'


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def validate_application(application, lock):
    # Application revisions may change independently of these media inputs.
    # Lock their actual contents rather than requiring an old application HEAD.
    inputs = [lock[key] for key in ('upstream_build', 'upstream_ffmpeg_patch')]
    inputs.extend(lock.get('upstream_build_inputs', []))
    for item in inputs:
        if digest(application / item['path']) != item['sha256']:
            raise ValueError('One-KVM dependency input changed: ' + item['path'])


def dependency_record(openwrt):
    """Describe current inputs without changing the build workspace."""
    lock = json.loads(LOCK.read_text())
    recipes = {}
    for name in lock['sources']:
        recipe = ROOT / 'package' / name
        for path in sorted(recipe.rglob('*')):
            if path.is_file() and path.suffix != '.pyc' and '__pycache__' not in path.parts:
                recipes[str(path.relative_to(ROOT))] = digest(path)
    yuv = lock['unchanged_sources']['libyuv']
    if 'PKG_SOURCE_VERSION:=' + yuv['commit'] not in (ROOT / yuv['recipe']).read_text():
        raise ValueError('libyuv source differs from One-KVM')
    for path in sorted((ROOT / yuv['recipe']).parent.rglob('*')):
        if path.is_file() and path.suffix != '.pyc' and '__pycache__' not in path.parts:
            recipes[str(path.relative_to(ROOT))] = digest(path)
    opus = lock['unchanged_sources']['opus']
    opus_recipe = openwrt / opus['recipe']
    if opus_recipe.exists() and 'PKG_VERSION:=' + opus['version'] + '\n' not in opus_recipe.read_text():
        raise ValueError('OpenWrt Opus source differs from One-KVM')
    if opus_recipe.exists():
        recipes[opus['recipe']] = digest(opus_recipe)
    patch = ROOT / 'package/ffmpeg/patches' / Path(lock['upstream_ffmpeg_patch']['path']).name
    if digest(patch) != lock['upstream_ffmpeg_patch']['sha256']:
        raise ValueError('FFmpeg patch differs from the upstream One-KVM patch')
    record = {'lock_sha256': digest(LOCK), 'sources': lock['sources'],
              'unchanged_sources': lock['unchanged_sources'],
              'platform_libraries': lock['platform_libraries'], 'linkage': lock['linkage'],
              'openwrt_lock_sha256': digest(ROOT / 'config/upstreams.lock.json'),
              'recipes_sha256': recipes, 'reference_application_commit': lock['reference_application_commit']}
    record['fingerprint'] = hashlib.sha256(json.dumps(record, sort_keys=True).encode()).hexdigest()
    return record


def stage(workspace, application=None):
    lock = json.loads(LOCK.read_text())
    if application is not None:
        validate_application(application, lock)
    openwrt = workspace / 'build/openwrt'
    if not (openwrt / 'rules.mk').is_file():
        raise ValueError('Expected a prepared OpenWrt build workspace: ' + str(openwrt))
    record = dependency_record(openwrt)
    installed_feeds = [openwrt / 'package/feeds/packages' / name for name in lock['sources']]
    for installed in installed_feeds:
        if installed.exists() and not installed.is_symlink():
            raise ValueError('Cannot replace a non-feed package directory: ' + str(installed))
    destination = openwrt / 'package/one-kvm-os'
    destination.mkdir(parents=True, exist_ok=True)
    variables = ['# Generated from config/native-dependencies.lock.json.']
    for name, source in lock['sources'].items():
        key = 'ONE_KVM_' + name.upper().replace('-', '_')
        for suffix, field in (('VERSION', 'version'), ('ARCHIVE', 'archive'),
                              ('URL', 'archive_url'), ('HASH', 'archive_sha256'),
                              ('COMMIT', 'commit'), ('DIRECTORY', 'source_directory')):
            variables.append(key + '_' + suffix + ':=' + source[field])
        shutil.copytree(ROOT / 'package' / name, destination / name, dirs_exist_ok=True,
                        ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
    (destination / 'native-dependencies.mk').write_text('\n'.join(variables) + '\n')
    shutil.copytree((ROOT / lock['unchanged_sources']['libyuv']['recipe']).parent,
                    destination / 'libyuv', dirs_exist_ok=True,
                    ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
    for installed in installed_feeds:
        if installed.is_symlink():
            installed.unlink()
    previous = workspace / 'native-dependencies.json'
    changed = not previous.exists() or json.loads(previous.read_text()).get('fingerprint') != record['fingerprint']
    if changed:
        # APK indexes can otherwise choose an older build with a higher version,
        # e.g. stock FFmpeg 9 over the One-KVM FFmpeg 6.1 fork.
        retired = workspace / 'retired-native-packages' / record['fingerprint'][:16]
        names = set(lock['sources']) | {'libffmpeg', 'libjpeg-turbo-utils'}
        for package in sorted((openwrt / 'bin').rglob('*.apk')):
            if any(re.match(re.escape(name) + r'(?:[0-9.]+)?-', package.name) for name in names):
                target = retired / package.relative_to(openwrt / 'bin')
                target.parent.mkdir(parents=True, exist_ok=True)
                # A retry can find a package already retired under this input.
                if target.exists():
                    target = target.with_name(target.stem + '-' + digest(package) + target.suffix)
                if target.exists():
                    if digest(target) != digest(package):
                        raise ValueError('Retired dependency package hash collision: ' + str(target))
                    package.unlink()
                    continue
                shutil.move(str(package), str(target))
    previous.write_text(json.dumps(record, indent=2) + '\n')
    return record


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--workspace', type=Path, required=True)
    parser.add_argument('--application-source', type=Path)
    args = parser.parse_args()
    print(json.dumps(stage(args.workspace.resolve(), args.application_source.resolve()
                           if args.application_source else None), indent=2))
