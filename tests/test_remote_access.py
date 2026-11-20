"""Remote client archive selection, checksums and architecture rejection."""
import hashlib
import io
import json
from pathlib import Path
import struct
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'make-openwrt/scripts'))
from remote_access import check_static_elf, download, install, read_binary


class RemoteAccessTests(unittest.TestCase):
    def test_install_does_not_add_runtime_manifests(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / 'root'
            lock = Path(directory) / 'lock.json'
            lock.write_text(json.dumps({'tools': {'easyfrp': {
                'version': 'v1', 'assets': {'arm': {'sha256': 'archive-hash', 'url': 'https://example.invalid/client'}},
                'binaries': ['easyfrpc'],
            }}}))
            with patch('remote_access.LOCK', lock), \
                    patch('remote_access.download', return_value=Path(directory) / 'archive'), \
                    patch('remote_access.read_binary', return_value=b'client'), \
                    patch('remote_access.check_static_elf'):
                installed = install(root, {'architecture': 'arm'})
            self.assertEqual(installed['easyfrpc']['sha256'], hashlib.sha256(b'client').hexdigest())
            self.assertEqual(installed['easyfrpc']['version'], 'v1')
            self.assertEqual((root / 'usr/bin/easyfrpc').read_bytes(), b'client')
            self.assertTrue((root / 'usr/bin/easyfrpc').stat().st_mode & 0o111)
            self.assertFalse((root / 'usr/share/one-kvm/remote-access.json').exists())
            self.assertFalse((root / 'usr/share/one-kvm/remote-access.lock.json').exists())

    def test_invalid_cached_download_is_rejected_without_network(self):
        with tempfile.TemporaryDirectory() as directory:
            cache = Path(directory)
            (cache / 'client.tar.gz').write_bytes(b'partial download')
            asset = {'archive': 'client.tar.gz', 'sha256': hashlib.sha256(b'correct').hexdigest()}
            with patch('remote_access.urllib.request.urlopen') as fetch:
                with self.assertRaisesRegex(ValueError, 'checksum differs'):
                    download(asset, cache)
                fetch.assert_not_called()

    def test_extracts_only_the_requested_client(self):
        with tempfile.TemporaryDirectory() as directory:
            archive = Path(directory) / 'frp.tar.gz'
            with tarfile.open(archive, 'w:gz') as source:
                for name, value in [('frp/frpc', b'client'), ('frp/frps', b'server')]:
                    item = tarfile.TarInfo(name)
                    item.size = len(value)
                    source.addfile(item, io.BytesIO(value))
            self.assertEqual(read_binary(archive, 'frpc'), b'client')
            self.assertEqual(list(Path(directory).iterdir()), [archive])

    def test_duplicate_executable_in_zip_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            archive = Path(directory) / 'client.zip'
            with zipfile.ZipFile(archive, 'w') as source:
                source.writestr('one/easytier-core', b'one')
                source.writestr('two/easytier-core', b'two')
            with self.assertRaisesRegex(ValueError, 'expected one'):
                read_binary(archive, 'easytier-core')

    def test_wrong_architecture_and_dynamic_binaries_are_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            binary = Path(directory) / 'client'
            header = bytearray(20)
            header[:6] = b'\x7fELF\x02\x01'
            struct.pack_into('<H', header, 18, 183)
            binary.write_bytes(header)
            with self.assertRaisesRegex(ValueError, 'architecture differs'):
                check_static_elf(binary, 'arm')
            with patch('remote_access.subprocess.check_output', return_value='INTERP /lib/ld-linux.so'):
                with self.assertRaisesRegex(ValueError, 'must be static'):
                    check_static_elf(binary, 'aarch64')


if __name__ == '__main__':
    unittest.main()
