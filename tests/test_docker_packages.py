import importlib.util
from pathlib import Path
import tempfile
import unittest

from test_build import SCRIPTS
from docker_profile import DOCKER_PACKAGES, KERNEL_PACKAGES, configure, verify_base


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


builder = load('docker_builder', SCRIPTS / 'build-docker-apks.py')
installer = load('docker_installer', SCRIPTS.parents[1] / 'package/docker/install.py')


class DockerProfiles(unittest.TestCase):
    def test_reused_full_image_config_becomes_base_with_kernel_support(self):
        with tempfile.TemporaryDirectory() as temporary:
            config = Path(temporary) / '.config'
            config.write_text('\n'.join('CONFIG_PACKAGE_' + name + '=y' for name in DOCKER_PACKAGES)
                              + '\nCONFIG_PACKAGE_one-kvm=y\nCONFIG_KERNEL_CGROUPS=y\n')
            configure(config)
            verify_base(config)
            self.assertIn('CONFIG_PACKAGE_one-kvm=y\n', config.read_text())
            self.assertIn('CONFIG_KERNEL_CGROUPS=y\n', config.read_text())
            config.write_text(config.read_text() + 'CONFIG_PACKAGE_dockerd=y\n')
            with self.assertRaises(ValueError):
                verify_base(config)

    def test_optional_dockerman_builds_packages_without_preinstalling_them(self):
        with tempfile.TemporaryDirectory() as temporary:
            config = Path(temporary) / '.config'
            config.touch()
            configure(config, packages=True, dockerman=True)
            lines = config.read_text().splitlines()
            for name in DOCKER_PACKAGES:
                self.assertIn('CONFIG_PACKAGE_' + name + '=m', lines)
            for name in KERNEL_PACKAGES:
                self.assertIn('CONFIG_PACKAGE_' + name + '=y', lines)

    def test_failed_build_restores_configuration_and_feed_recipes(self):
        with tempfile.TemporaryDirectory() as temporary:
            existing, absent = (Path(temporary) / name for name in ('config', 'config.old'))
            existing.write_bytes(b'original\n')
            with self.assertRaisesRegex(RuntimeError, 'build failed'):
                with builder.restore_files([existing, absent]):
                    existing.write_bytes(b'changed\n')
                    absent.write_bytes(b'generated\n')
                    raise RuntimeError('build failed')
            self.assertEqual(existing.read_bytes(), b'original\n')
            self.assertFalse(absent.exists())

    def test_n1_kernel_retains_container_features(self):
        config = (SCRIPTS.parents[1] / 'config/kernel/configs/config-6.12.95-ophub').read_text()
        values = dict(line.split('=', 1) for line in config.splitlines() if line.startswith('CONFIG_') and '=' in line)
        for option in ('CGROUPS', 'CGROUP_PIDS', 'NAMESPACES', 'NET_NS', 'SECCOMP',
                       'SECCOMP_FILTER', 'BRIDGE', 'BRIDGE_NETFILTER', 'VETH',
                       'OVERLAY_FS', 'NF_CONNTRACK', 'NF_NAT', 'IP_NF_IPTABLES', 'IP_NF_NAT'):
            self.assertIn(values.get('CONFIG_' + option), ('y', 'm'), option)

    def test_installer_rejects_unmatched_kernel_packages_and_tampered_apks(self):
        import hashlib
        import json
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            database = directory / 'installed'
            database.write_text('P:kernel\nV:matching-abi\n\nP:kmod-veth\nV:matching-abi\n\n')
            package = directory / 'docker-1-r1.apk'
            package.write_bytes(b'test package')
            index = directory / 'packages.adb'
            index.write_bytes(b'test signed index')
            manifest = dict(board='n1', kernel_release='6.12.n1',
                required_base_kernel_packages=[dict(name='kernel', version='matching-abi'),
                                               dict(name='kmod-veth', version='matching-abi')],
                packages=[dict(file=package.name, sha256=hashlib.sha256(package.read_bytes()).hexdigest())],
                index_sha256=hashlib.sha256(index.read_bytes()).hexdigest())
            (directory / 'manifest.json').write_text(json.dumps(manifest))
            installer.validate(directory, database=database, release='6.12.n1')
            with self.assertRaisesRegex(ValueError, 'running N1 kernel'):
                installer.validate(directory, database=database, release='other-kernel')
            database.write_text(database.read_text().replace('V:matching-abi', 'V:other-abi'))
            with self.assertRaisesRegex(ValueError, 'kernel package differs'):
                installer.validate(directory, database=database, release='6.12.n1')
            database.write_text('P:kernel\nV:matching-abi\n\nP:kmod-veth\nV:matching-abi\n\n')
            package.write_bytes(b'changed')
            with self.assertRaisesRegex(ValueError, 'checksum differs'):
                installer.validate(directory, database=database, release='6.12.n1')


if __name__ == '__main__':
    unittest.main()
