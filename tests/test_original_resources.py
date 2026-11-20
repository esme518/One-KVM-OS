"""Original inputs survive relocation and reject changed archives and caches."""
import importlib.util
import json
import os
from pathlib import Path
import shutil
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'make-openwrt/scripts'))
import original_resources as resources


class OriginalResourcesTests(unittest.TestCase):
    def test_relocated_project_needs_no_original_images_or_source_checkouts(self):
        with tempfile.TemporaryDirectory() as temporary:
            relocated = Path(temporary)/'moved-project'
            script = relocated/'make-openwrt/scripts/original_resources.py'
            script.parent.mkdir(parents=True)
            shutil.copyfile(ROOT/'make-openwrt/scripts/original_resources.py', script)
            shutil.copytree(ROOT/'resources', relocated/'resources')
            (relocated/'config').mkdir()
            shutil.copyfile(ROOT/'config/upstreams.lock.json', relocated/'config/upstreams.lock.json')
            spec = importlib.util.spec_from_file_location('relocated_original_resources', script)
            moved = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(moved)
            empty_workspace = relocated/'empty-workspace'
            cache = relocated/'work/original-resources'
            with patch.dict(os.environ, {'ONE_KVM_RESOURCE_CACHE': str(cache)}):
                for key in moved.COVERED_SOURCES:
                    moved.validate_source(key)
                original = moved.source_file(empty_workspace, 'uboot/u-boot/amlogic/overload/u-boot-n1.bin')
                reference = moved.materialize('orangepi-zero-armbian')
            self.assertTrue(original.is_file())
            self.assertTrue(original.is_relative_to(relocated))
            record = json.loads((reference/'reference.json').read_text())
            self.assertEqual((reference/'armbian-loader-prefix.bin').stat().st_size, 4*1024**2)
            self.assertEqual(moved.digest(reference/'armbian-loader-prefix.bin'), record['prefix']['sha256'])
            self.assertNotIn('device', record['partition_table'])
            self.assertFalse(empty_workspace.exists())
            self.assertTrue(reference.is_relative_to(relocated/'work'))

    def test_corrupt_bundle_and_modified_expanded_cache_are_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            original = directory/'input'
            original.mkdir()
            archive = original/'fixture.tar.xz'
            file = original/'payload'
            file.write_bytes(b'original boot bytes')
            with tarfile.open(archive, 'w:xz') as stream:
                stream.add(file, arcname='payload')
            record = {'path': archive.name, 'size': archive.stat().st_size, 'sha256': resources.digest(archive),
                      'files': {'payload': {'size': file.stat().st_size, 'sha256': resources.digest(file)}}}
            (original/'manifest.json').write_text(json.dumps({'bundles': {'fixture': record}}))
            with patch.object(resources, 'RESOURCES', original):
                expanded = resources.materialize('fixture', directory/'cache')
                (expanded/'payload').write_bytes(b'changed')
                with self.assertRaisesRegex(ValueError, 'Expanded original resource checksum'):
                    resources.materialize('fixture', directory/'cache')
                shutil.rmtree(expanded)
                expanded.symlink_to(original, target_is_directory=True)
                with self.assertRaisesRegex(ValueError, 'Unsafe expanded original resource cache'):
                    resources.materialize('fixture', directory/'cache')
                archive.write_bytes(b'corrupt')
                with self.assertRaisesRegex(ValueError, 'Original resource checksum'):
                    resources.materialize('fixture', directory/'new-cache')

    def test_resource_provenance_tracks_the_current_source_lock(self):
        lock = json.loads((ROOT/'config/upstreams.lock.json').read_text())
        lock['sources']['uboot']['commit'] = '0'*40
        with self.assertRaisesRegex(ValueError, 'source lock'):
            resources.validate_source('uboot', lock)
        def strings(value):
            if isinstance(value, str):
                yield value
            elif isinstance(value, dict):
                for key, item in value.items():
                    yield key
                    yield from strings(item)
            elif isinstance(value, list):
                for item in value:
                    yield from strings(item)
        for value in strings(resources.index()):
            self.assertFalse(value.startswith(('/root/', '/mnt/', '/media/', '/tmp/')), value)

    def test_legacy_absolute_kernel_paths_use_colocated_archives(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            local = directory/'boot.tar.gz'
            local.touch()
            self.assertEqual(resources.archive_path(directory, '/old/machine/output/boot.tar.gz'), local)

    def test_bundled_onecloud_burn_parts_match_the_pinned_template(self):
        spec = importlib.util.spec_from_file_location('resource_burn', ROOT/'make-openwrt/scripts/assemble-burn.py')
        burn = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(burn)
        assets = resources.materialize('onecloud-burn')
        lock = json.loads((ROOT/'config/burn/onecloud.json').read_text())
        entries = burn.check_assets(assets, lock)
        burn.check_bootloader(entries['PARTITION:bootloader:normal'], lock)
        self.assertEqual(resources.digest(assets/lock['aml_tool']['filename']), lock['aml_tool']['sha256'])
        self.assertFalse((assets/'6.boot.PARTITION.sparse').exists())
        self.assertFalse((assets/'7.rootfs.PARTITION.sparse').exists())

    def test_official_armbian_series_is_prepared_without_cloning_a_repository(self):
        spec = importlib.util.spec_from_file_location('resource_sunxi', ROOT/'make-openwrt/scripts/prepare-sunxi-kernel.py')
        sunxi = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(sunxi)
        lock = resources.sunxi_kernel_lock()
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            tarball = directory/'kernel.tar.xz'
            tarball.write_bytes(b'invalid tarball')
            with self.assertRaisesRegex(ValueError, 'tarball checksum differs'):
                sunxi.prepare(directory/'cache', tarball)
            def fixture_digest(path):
                return lock['kernel_tarball_sha256'] if path == tarball else resources.digest(path)
            with patch.object(sunxi, 'digest', side_effect=fixture_digest), \
                    patch.dict(os.environ, {'ONE_KVM_RESOURCE_CACHE': str(directory/'resources')}):
                patches = sunxi.prepare(directory/'cache', tarball)
                self.assertEqual(sunxi.prepare(directory/'cache', tarball), patches)
            provenance = json.loads((patches/'armbian-source.json').read_text())
            self.assertEqual(len(provenance['patches']), 459)
            self.assertEqual(provenance['lock'], lock)
            self.assertEqual(provenance['source_configuration_sha256'], lock['configuration_sha256'])
