"""Standalone v2 release metadata validation (GPL-2.0).

Wire format matches the firmware's one_kvm_ota module. This project has no
imports from the firmware repository; client interoperability is covered by
the parent project's online upgrade tests.
"""
import hashlib
import json
import re
from pathlib import Path

MAX_METADATA = 1024 * 1024


MAX_ARTIFACT = {'img.xz': 1536 * 1024 * 1024, 'img': (260 + 8192) * 1024 * 1024}


ADAPTERS = {'one-kvm-x86-grub-v1': {'device': 'vm', 'platform': 'x86',
    'arch': 'x86_64', 'layout_version': 1,
    'layout': 'vm-gpt-boot-rootfs1-rootfs2-shared-ext4-v1'},
    'one-kvm-ophub-amlogic-v1': {'device': 'n1', 'platform': 'amlogic',
    'arch': 'aarch64', 'layout_version': 3,
    'layout': 'n1-ophub-boot-rootfs1-rootfs2-shared-ext4-v1'},
    'one-kvm-ophub-onecloud-v1': {'device': 'onecloud', 'platform': 'amlogic',
    'arch': 'arm', 'layout_version': 3,
    'layout': 'onecloud-ophub-boot-rootfs1-rootfs2-shared-ext4-v1'},
    'one-kvm-ophub-onecloud-pro-v1': {'device': 'onecloud-pro', 'platform': 'amlogic',
    'arch': 'aarch64', 'layout_version': 3,
    'layout': 'onecloud-pro-ophub-boot-rootfs1-rootfs2-shared-ext4-v1'},
    'one-kvm-ophub-oec-turbo-v1': {'device': 'oec-turbo', 'platform': 'rockchip',
    'arch': 'aarch64', 'layout_version': 3,
    'layout': 'oec-turbo-gpt-boot-rootfs1-rootfs2-shared-ext4-v1'},
    'one-kvm-armbian-orangepi-zero-v1': {'device': 'orangepi-zero', 'platform': 'allwinner',
    'arch': 'arm', 'layout_version': 1,
    'layout': 'orangepi-zero-sd-boot-rootfs1-rootfs2-shared-ext4-v1'}}


def require(ok, message):
    if not ok:
        raise ValueError(message)


def identifier(value):
    require(isinstance(value, str) and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._+-]{0,95}', value), 'Invalid identifier')
    return value


def pairs(items):
    result = {}
    for key, value in items:
        require(key not in result, 'Duplicate JSON field: ' + key)
        result[key] = value
    return result


def loads(raw):
    require(len(raw) <= MAX_METADATA, 'Metadata is too large')
    return json.loads(raw, object_pairs_hook=pairs)


def release_path(value):
    require(isinstance(value, str) and re.fullmatch(r'/releases/[A-Za-z0-9_./+-]+', value)
            and all(part not in ('', '.', '..') for part in value[1:].split('/')), 'Invalid release path')
    return value


def validate(manifest, installed=None):
    fields = {'schema_version', 'device', 'arch', 'platform', 'layout_version', 'layout',
              'adapter', 'channel', 'version', 'kernel', 'published_at', 'notes', 'artifact'}
    require(isinstance(manifest, dict) and set(manifest) == fields, 'Invalid release manifest fields')
    require(type(manifest['schema_version']) is int and manifest['schema_version'] == 2, 'Unsupported release schema')
    for name in ('device', 'arch', 'platform', 'layout', 'adapter', 'channel', 'version', 'kernel'):
        identifier(manifest[name])
    require(type(manifest['layout_version']) is int and manifest['layout_version'] > 0, 'Invalid layout version')
    require(isinstance(manifest['published_at'], str) and re.fullmatch(r'\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ', manifest['published_at']), 'Invalid publication time')
    require(isinstance(manifest['notes'], str) and len(manifest['notes']) <= 16000, 'Invalid release notes')
    artifact = manifest['artifact']
    require(isinstance(artifact, dict) and set(artifact) == {'path', 'format', 'sha256', 'size_bytes'}, 'Invalid artifact fields')
    release_path(artifact['path'])
    require(artifact['format'] in ('img', 'img.xz') and artifact['path'].endswith('.' + artifact['format']),
            'Unsupported image format')
    require(isinstance(artifact['sha256'], str) and re.fullmatch(r'[0-9a-f]{64}', artifact['sha256']), 'Invalid artifact digest')
    require(type(artifact['size_bytes']) is int and 0 < artifact['size_bytes'] <= MAX_ARTIFACT[artifact['format']], 'Invalid artifact size')
    if installed is not None:
        expected = dict(device=installed['board'], arch=installed['arch'], platform=installed.get('platform', 'amlogic'),
                        layout_version=installed['layout_version'], layout=installed['layout'],
                        adapter=installed.get('upgrade_engine', 'one-kvm-ophub-amlogic-v1'))
        for key, value in expected.items():
            require(manifest[key] == value, 'Release does not match installed ' + key)
        adapter = ADAPTERS.get(expected['adapter'])
        require(adapter is not None and all(expected[k] == v for k, v in adapter.items()), 'No tested upgrade adapter for this model/layout')
    return manifest


def digest(path):
    value = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            value.update(block)
    return value.hexdigest()
