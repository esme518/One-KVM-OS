"""Verify local working-tree snapshots and remote Git source preparation."""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

PACKAGE = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('prepare_source', PACKAGE / 'prepare-source.py')
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def git(repo, *args):
    return subprocess.check_output(['git', *args], cwd=repo, text=True).strip()


class SourcePreparation(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.repo = self.root / 'upstream'
        self.repo.mkdir()
        git(self.repo, 'init', '-q')
        (self.repo / 'source.rs').write_text('base source\n')
        (self.repo / 'deleted.rs').write_text('deleted locally\n')
        (self.repo / '.gitignore').write_text('target/\n.env\n')
        git(self.repo, 'add', '.')
        git(self.repo, '-c', 'user.name=Test', '-c', 'user.email=test@example.invalid', 'commit', '-qm', 'base')
        self.commit = git(self.repo, 'rev-parse', 'HEAD')
        (self.repo / 'source.rs').write_text('local edit\n')
        (self.repo / 'deleted.rs').unlink()
        (self.repo / 'new.rs').write_text('new application module\n')
        (self.repo / '.env').write_text('local secret\n')
        (self.repo / 'target').mkdir()
        (self.repo / 'target/generated').write_text('build output\n')
        self.output = self.root / 'prepared'

    def test_local_copy_keeps_edits_new_files_and_deletions(self):
        module.prepare(self.repo, self.output)
        self.assertEqual((self.output / 'source.rs').read_text(), 'local edit\n')
        self.assertTrue((self.output / 'new.rs').exists())
        self.assertFalse((self.output / 'deleted.rs').exists())
        self.assertFalse((self.output / 'target').exists())
        self.assertFalse((self.output / '.env').exists())
        self.assertFalse((self.output / '.git').exists())
        metadata = module.validate_snapshot(self.output)
        self.assertEqual(metadata['source_commit'], self.commit)
        self.assertEqual(metadata['source_mode'], 'local')
        self.assertTrue(metadata['source_dirty'])
        self.assertNotIn('patches', metadata)
        (self.output / 'source.rs').write_text('build copy edit\n')
        self.assertEqual((self.repo / 'source.rs').read_text(), 'local edit\n')

    def test_remote_copy_fetches_committed_source_and_records_ref(self):
        git(self.repo, 'tag', 'release')
        module.prepare(None, self.output, source_url=self.repo.as_uri(), ref='release')
        self.assertEqual((self.output / 'source.rs').read_text(), 'base source\n')
        self.assertTrue((self.output / 'deleted.rs').exists())
        self.assertFalse((self.output / 'new.rs').exists())
        metadata = module.validate_snapshot(self.output)
        self.assertEqual(metadata['source_commit'], self.commit)
        self.assertEqual(metadata['source_ref'], 'release')
        self.assertEqual(metadata['source_mode'], 'remote')
        self.assertFalse(metadata['source_dirty'])

    def test_remote_default_head_and_exact_commit(self):
        for ref in (None, self.commit):
            output = self.root / ('remote-' + str(ref))
            module.prepare(None, output, source_url=self.repo.as_uri(), ref=ref)
            self.assertEqual(module.validate_snapshot(output)['source_commit'], self.commit)

    def test_snapshot_detects_content_and_metadata_tampering(self):
        module.prepare(self.repo, self.output)
        (self.output / 'new.rs').write_text('changed\n')
        with self.assertRaisesRegex(ValueError, 'changed after preparation'):
            module.validate_snapshot(self.output)
        (self.output / 'new.rs').write_text('new application module\n')
        marker = self.output / module.METADATA
        metadata = json.loads(marker.read_text())
        metadata['source_commit'] = '0' * 40
        marker.write_text(json.dumps(metadata))
        with self.assertRaisesRegex(ValueError, 'checksum mismatch'):
            module.validate_snapshot(self.output)

    def test_refresh_updates_source_and_preserves_unchanged_build_cache(self):
        module.prepare(self.repo, self.output)
        (self.output / 'target').mkdir()
        cached = self.output / 'target/cache'
        cached.write_text('built\n')
        module.prepare(self.repo, self.output, refresh=True)
        self.assertTrue(cached.exists())
        previous_hash = module.validate_snapshot(self.output)['source_sha256']
        (self.repo / 'new.rs').write_text('updated source\n')
        module.prepare(self.repo, self.output, refresh=True)
        self.assertEqual((self.output / 'new.rs').read_text(), 'updated source\n')
        self.assertNotEqual(module.validate_snapshot(self.output)['source_sha256'], previous_hash)
        self.assertFalse(cached.exists())

    def test_existing_unmanaged_output_is_preserved(self):
        self.output.mkdir()
        sentinel = self.output / 'keep'
        sentinel.write_text('user file')
        for refresh in (False, True):
            with self.assertRaises(ValueError):
                module.prepare(self.repo, self.output, refresh=refresh)
        self.assertEqual(sentinel.read_text(), 'user file')

    def test_failed_fetch_preserves_previous_snapshot(self):
        module.prepare(self.repo, self.output)
        with self.assertRaises(subprocess.CalledProcessError):
            module.prepare(None, self.output, source_url=self.repo.as_uri(), ref='missing-ref', refresh=True)
        self.assertEqual((self.output / 'source.rs').read_text(), 'local edit\n')
        module.validate_snapshot(self.output)

    def test_symlinks_and_executable_files_are_preserved(self):
        (self.repo / 'link.rs').symlink_to('new.rs')
        script = self.repo / 'run.sh'
        script.write_text('#!/bin/sh\nexit 0\n')
        script.chmod(0o755)
        module.prepare(self.repo, self.output)
        self.assertTrue((self.output / 'link.rs').is_symlink())
        self.assertEqual(os.readlink(self.output / 'link.rs'), 'new.rs')
        self.assertTrue((self.output / 'run.sh').stat().st_mode & 0o111)
        module.validate_snapshot(self.output)

    def test_external_symlink_and_overlapping_output_are_rejected(self):
        with self.assertRaisesRegex(ValueError, 'overlap'):
            module.prepare(self.repo, self.repo / 'build-copy')
        (self.repo / 'external').symlink_to(self.root / 'outside')
        with self.assertRaisesRegex(ValueError, 'inside the repository'):
            module.prepare(self.repo, self.output)
        self.assertFalse(self.output.exists())

    def test_invalid_source_selection_is_rejected(self):
        with self.assertRaisesRegex(ValueError, 'choose'):
            module.prepare(self.repo, self.output, source_url=self.repo.as_uri())
        with self.assertRaisesRegex(ValueError, 'ref is only'):
            module.prepare(self.repo, self.output, ref=self.commit)


if __name__ == '__main__':
    unittest.main()
