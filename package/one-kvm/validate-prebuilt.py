#!/usr/bin/env python3
"""Validate supplied ELF metadata without executing foreign code."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys


def validate_glibc_versions(output):
    # GCC exports historical GLIBC_2.0 frame-registration versions even when
    # built for musl. Scope this exception to libgcc; libc imports still fail.
    provider = None
    approved = set()
    for line in output.splitlines():
        library = re.search(r'\bFile:\s*(\S+)', line)
        if library:
            provider = library.group(1)
        version = re.search(r'\bName:\s*(GLIBC_\S+)', line)
        if version:
            name = version.group(1)
            if provider != 'libgcc_s.so.1' or name != 'GLIBC_2.0':
                raise ValueError('ELF references glibc symbol versions')
            approved.add(name)
    if set(re.findall(r'\bGLIBC_[A-Za-z0-9_.]+\b', output)) - approved:
        raise ValueError('ELF references unrecognized glibc symbol versions')


def validate(args):
    binary = Path(args.binary)
    manifest_path = Path(args.manifest)
    if not binary.is_absolute() or not binary.is_file():
        raise ValueError('binary must be an existing absolute file path')
    if not manifest_path.is_absolute() or not manifest_path.is_file():
        raise ValueError('manifest must be an existing absolute file path')
    manifest = json.loads(manifest_path.read_text())
    for field in ('version', 'sha256', 'openwrt_arch', 'libc', 'elf_machine', 'interpreter', 'needed', 'runtime_packages', 'source_commit'):
        if field not in manifest:
            raise ValueError(f'manifest missing {field}')
    if manifest['version'] != args.version:
        raise ValueError('binary version differs from package version')
    if manifest['openwrt_arch'] != args.target:
        raise ValueError('manifest architecture differs from SDK ARCH')
    if manifest['libc'] != 'musl':
        raise ValueError('only explicitly attested musl inputs are accepted')
    if not re.fullmatch(r'[0-9a-f]{40}|[0-9a-f]{64}', manifest['source_commit']):
        raise ValueError('source_commit must be a full commit hash')
    if hashlib.sha256(binary.read_bytes()).hexdigest() != manifest['sha256']:
        raise ValueError('binary SHA256 mismatch')
    if binary.read_bytes()[:4] != b'\x7fELF':
        raise ValueError('input is not ELF')

    def readelf(*flags):
        return subprocess.check_output([args.readelf, *flags, str(binary)], text=True, env={**__import__('os').environ, 'LC_ALL': 'C'})

    header = readelf('-h')
    machine = re.search(r'^\s*Machine:\s*(.+)$', header, re.M)
    if not machine or machine.group(1).strip() != manifest['elf_machine']:
        raise ValueError('ELF machine differs from manifest')
    # ELF e_machine is checked independently of user metadata for supported initial targets.
    expected = {'aarch64': 'AArch64', 'arm': 'ARM', 'x86_64': 'Advanced Micro Devices X86-64'}
    if args.target not in expected:
        raise ValueError('architecture needs an explicit validator mapping before enablement')
    if machine.group(1).strip() != expected[args.target]:
        raise ValueError('ELF machine differs from target architecture')
    program = readelf('-lW')
    match = re.search(r'Requesting program interpreter:\s*([^\]]+)', program)
    interpreter = match.group(1).strip() if match else None
    if interpreter != manifest['interpreter']:
        raise ValueError('ELF interpreter differs from manifest')
    if interpreter and not re.fullmatch(r'/lib/ld-musl-[A-Za-z0-9_-]+\.so\.1', interpreter):
        raise ValueError('dynamic input must use a musl loader')
    dynamic = readelf('-dW')
    needed = sorted(re.findall(r'\(NEEDED\).*?\[([^\]]+)\]', dynamic))
    if needed != sorted(manifest['needed']):
        raise ValueError('ELF NEEDED list differs from manifest')
    validate_glibc_versions(readelf('-VW'))
    packages = args.package_depends.split()
    if any(not re.fullmatch(r'\+[A-Za-z0-9][A-Za-z0-9_.+-]*', item) for item in packages):
        raise ValueError('runtime dependencies must be explicit +package names')
    if sorted(packages) != sorted(manifest['runtime_packages']):
        raise ValueError('runtime packages differ from configured dependencies')
    if needed and not packages:
        raise ValueError('dynamic binary requires an explicit runtime dependency declaration')
    print(f'Validated {args.target} ELF and SHA256; runtime library closure still requires SDK/image checks')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--binary', required=True)
    parser.add_argument('--manifest', required=True)
    parser.add_argument('--target', required=True)
    parser.add_argument('--readelf', default='readelf')
    parser.add_argument('--package-depends', default='')
    parser.add_argument('--version', required=True)
    try:
        validate(parser.parse_args())
    except (ValueError, TypeError, KeyError, OSError, subprocess.CalledProcessError) as error:
        print(f'Invalid One-KVM prebuilt input: {error}', file=sys.stderr)
        sys.exit(1)
