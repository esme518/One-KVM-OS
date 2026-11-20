"""Reject incomplete archives and stale binaries after a successful make."""
import hashlib
import io
import json
from pathlib import Path
import tarfile
import tempfile
import unittest

from test_build import SCRIPTS
from rootfs_checks import verify


class RootfsArchiveTests(unittest.TestCase):
    def test_archive_contents_and_current_build_must_both_match(self):
        binary = b'compiled application'
        manifest = {'version': '0.2.9', 'sha256': hashlib.sha256(binary).hexdigest()}
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            expected = root / 'manifest.json'
            expected.write_text(json.dumps(manifest))
            for fault in (None, 'missing-ttyd', 'not-executable', 'missing-package', 'changed-binary', 'stale-build'):
                with self.subTest(fault=fault):
                    files = {'usr/bin/one-kvm': binary, 'usr/bin/ttyd': b'\x7fELFttyd',
                             'usr/share/one-kvm/manifest.json': json.dumps(manifest).encode(),
                             'lib/apk/db/installed': b'P:one-kvm\n\nP:ttyd\n'}
                    if fault == 'missing-ttyd':
                        del files['usr/bin/ttyd']
                    if fault == 'missing-package':
                        files['lib/apk/db/installed'] = b'P:one-kvm\n'
                    if fault == 'changed-binary':
                        files['usr/bin/one-kvm'] = b'other binary'
                    expected.write_text(json.dumps({**manifest, 'sha256': '0'*64} if fault == 'stale-build' else manifest))
                    archive_path = root / 'rootfs.tar.gz'
                    with tarfile.open(archive_path, 'w:gz') as archive:
                        for name, data in files.items():
                            entry = tarfile.TarInfo('./' + name)
                            entry.mode = 0o755 if name.startswith('usr/bin/') else 0o644
                            if fault == 'not-executable' and name == 'usr/bin/ttyd':
                                entry.mode = 0o644
                            entry.size = len(data)
                            archive.addfile(entry, io.BytesIO(data))
                    if fault is None:
                        self.assertEqual(verify(archive_path, expected)['application_version'], '0.2.9')
                    else:
                        with self.assertRaises(ValueError):
                            verify(archive_path, expected)
