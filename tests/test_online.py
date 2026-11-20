"""Real HTTP/catalog/download tests, without physical-disk writes."""
import copy
import importlib.machinery
import importlib.util
import json
import lzma
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import urlopen

HERE = Path(__file__).resolve().parent
OVERLAY = HERE.parent / 'make-openwrt/openwrt-files/common-files'
sys.path.insert(0, str(OVERLAY / 'usr/lib'))
import one_kvm_ota as ota


def load(name, path):
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(name, loader)
    result = importlib.util.module_from_spec(spec)
    loader.exec_module(result)
    return result


server = load('release_preview', HERE.parent / 'upgrade-server/preview.py')
publisher = load('release_publisher', HERE.parent / 'upgrade-server/publish.py')
client = load('online_client', OVERLAY / 'usr/libexec/one-kvm-upgrade')
static_catalog = load('static_catalog', HERE.parent / 'upgrade-server/static_catalog.py')


class OnlineTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temporary = tempfile.TemporaryDirectory()
        cls.base = Path(cls.temporary.name)

    @classmethod
    def tearDownClass(cls):
        cls.temporary.cleanup()

    def setUp(self):
        self.testdir = tempfile.TemporaryDirectory(dir=self.base)
        self.path = Path(self.testdir.name)
        self.root = self.path / 'releases-root'
        artifact = self.path / 'fixture.img.xz'
        artifact.write_bytes(lzma.compress(b'fixture: NOT A FLASHABLE IMAGE'))
        args = publisher.parser().parse_args([str(artifact), '--root', str(self.root), '--board', str(HERE.parent / 'config/boards/n1.json'), '--version', 'test-1', '--kernel', '6.12.111-ipkvm-release'])
        self.published = publisher.publish(args)
        self.args = args
        self.http = server.serve(self.root, port=0)
        self.thread = threading.Thread(target=self.http.serve_forever, daemon=True)
        self.thread.start()
        self.url = 'http://127.0.0.1:' + str(self.http.server_port)
        self.identity = self.path / 'identity.json'
        self.identity.write_text(json.dumps(dict(board='n1', arch='aarch64', platform='amlogic', layout_version=3,
            layout=ota.ADAPTERS['one-kvm-ophub-amlogic-v1']['layout'], kernel=args.kernel, version='test-0')))
        self.source = self.path / 'source.json'
        self.source.write_text(json.dumps(dict(schema_version=2, server_url=self.url, channel='stable')))
        self.patches = [patch.object(client, 'SOURCE', self.source),
                        patch.object(client, 'IDENTITY', self.identity)]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        self.http.shutdown()
        self.http.server_close()
        self.thread.join()
        self.testdir.cleanup()

    def test_website_and_filtered_catalog(self):
        with urlopen(self.url + '/') as response:
            self.assertIn('固件发布中心', response.read().decode())
        self.assertEqual(len(client.release_list()['releases']), 1)
        with urlopen(self.url + '/api/v1/releases?device=wrong') as response:
            self.assertEqual(json.load(response)['releases'], [])

    def test_publish_is_immutable_and_private_files_are_not_served(self):
        target = (self.root / self.published['manifest'].lstrip('/')).parent
        self.assertEqual(target.stat().st_mode & 0o777, 0o755)
        self.assertTrue(all(path.stat().st_mode & 0o444 == 0o444 for path in target.iterdir()))
        with self.assertRaisesRegex(ValueError, 'already exists'):
            publisher.publish(self.args)
        self.assertFalse(any(path.name == 'private.pem' for path in self.root.rglob('*')))
        for path in ('/.publish.lock', '/releases/n1/stable/test-1/public.pem', '/releases/../private.pem'):
            with self.assertRaises(HTTPError) as error:
                urlopen(self.url + path)
            self.assertEqual(error.exception.code, 404)

    def test_verified_manifest_and_artifact(self):
        origin, release = client.verified_release(self.published['manifest'])
        target = self.path / 'download.img.xz'
        count = ota.fetch(origin + release['artifact']['path'], target, release['artifact']['size_bytes'])
        self.assertEqual(count, release['artifact']['size_bytes'])
        self.assertEqual(ota.digest(target), release['artifact']['sha256'])

    def test_board_publish_filter_and_validate_online(self):
        self.assertEqual(publisher.ota.ADAPTERS, ota.ADAPTERS)
        for board in ('onecloud', 'onecloud-pro', 'orangepi-zero'):
            with self.subTest(board=board):
                args = copy.copy(self.args)
                args.board = HERE.parent / 'config/boards' / (board + '.json')
                published = publisher.publish(args)
                config = json.loads(args.board.read_text())
                info = dict(board=board, arch=config['architecture'], platform=config['platform'],
                            layout_version=config['layout_version'], layout=config['upgrade_layout'],
                            upgrade_engine=config['upgrade_engine'], kernel=args.kernel, version='test-0')
                self.identity.write_text(json.dumps(info))
                releases = client.release_list()['releases']
                self.assertEqual(len(releases), 1)
                self.assertEqual(releases[0]['device'], board)
                _, release = client.verified_release(published['manifest'])
                self.assertEqual(release['adapter'], config['upgrade_engine'])
                other = dict(info, board='n1')
                with self.assertRaisesRegex(ValueError, 'does not match'):
                    ota.validate(release, other)

    def test_manifest_identity_mismatch_rejected_before_image_download(self):
        path = self.root / self.published['manifest'].lstrip('/')
        path.write_bytes(path.read_bytes().replace(b'test-1', b'test-9'))
        with self.assertRaisesRegex(ValueError, 'path'):
            client.verified_release(self.published['manifest'])

    def test_wrong_channel_rejected(self):
        config = json.loads(self.source.read_text())
        config['channel'] = 'testing'
        self.source.write_text(json.dumps(config))
        with self.assertRaisesRegex(ValueError, 'channel'):
            client.verified_release(self.published['manifest'])

    def test_foreign_device_and_unsupported_adapter_rejected(self):
        _, manifest = client.verified_release(self.published['manifest'])
        info = json.loads(self.identity.read_text())
        for key, value in [('board', 'rk3588'), ('arch', 'armhf'), ('layout_version', 2)]:
            with self.assertRaisesRegex(ValueError, 'does not match'):
                ota.validate(manifest, dict(info, **{key: value}))
        changed = copy.deepcopy(manifest)
        changed['adapter'] = 'untested'
        with self.assertRaisesRegex(ValueError, 'No tested'):
            ota.validate(changed, dict(info, upgrade_engine='untested'))

    def test_download_bound_and_cleanup(self):
        target = self.path / 'bounded'
        with self.assertRaises(ValueError):
            ota.fetch(self.url + self.published['manifest'], target, 8)
        self.assertFalse(target.exists())

    def test_empty_repository_returns_an_empty_catalog(self):
        with patch.object(server, 'releases', return_value=[]):
            self.assertEqual(client.release_list()['releases'], [])

    def test_static_catalog_matches_query_filters_without_a_running_service(self):
        args = copy.copy(self.args)
        args.board = HERE.parent / 'config/boards/onecloud.json'
        publisher.publish(args)
        nginx_map = self.path / 'firmware.maps.conf'
        result = static_catalog.generate(self.root, nginx_map)
        self.assertEqual(result['releases'], 2)
        import hashlib
        for query in ({}, {'device': 'n1'}, {'device': 'onecloud', 'channel': 'stable'},
                      {'device': 'onecloud', 'arch': 'aarch64'}, {'channel': 'testing'},
                      {'device': 'unknown'}, {'platform': 'amlogic', 'layout_version': '3'}):
            with self.subTest(query=query):
                key = '|'.join(query.get(field, '') for field in static_catalog.FILTERS)
                filename = hashlib.sha256(key.encode()).hexdigest() + '.json'
                path = self.root / 'firmware-catalog' / filename
                if not path.exists():
                    path = path.with_name('empty.json')
                self.assertEqual(json.loads(path.read_bytes())['releases'], server.releases(self.root, query))
        self.assertIn('$arg_device|$arg_arch', nginx_map.read_text())

    def test_raw_image_metadata_allows_large_images_and_xz_stays_bounded(self):
        _, manifest = client.verified_release(self.published['manifest'])
        for validator in (ota.validate, publisher.ota.validate):
            raw = copy.deepcopy(manifest)
            raw['artifact'].update(format='img', size_bytes=(260 + 2048) * 1024**2,
                                   path='/releases/n1/stable/test-1/one-kvm-os_n1.img')
            validator(raw)
            raw['artifact']['size_bytes'] = (260 + 8192) * 1024**2 + 1
            with self.assertRaisesRegex(ValueError, 'size'):
                validator(raw)
            compressed = copy.deepcopy(manifest)
            compressed['artifact']['size_bytes'] = 1536 * 1024**2 + 1
            with self.assertRaisesRegex(ValueError, 'size'):
                validator(compressed)

    def test_missing_online_artifact_reports_http_error_and_cleans_partial_file(self):
        metadata = self.root / self.published['manifest'].lstrip('/')
        manifest = json.loads(metadata.read_bytes())
        manifest['artifact']['size_bytes'] = 1024**2
        metadata.write_text(json.dumps(manifest))
        artifact = self.root / 'releases/n1/stable/test-1/one-kvm-os_n1.img.xz'
        artifact.unlink()
        inbox = self.path / 'shared/firmware/upload.img'
        inbox.parent.mkdir(parents=True)
        calls = []
        with patch.object(client, 'INBOX', inbox), patch.object(client, 'device', return_value={'slot_size': 1024**3}), \
                patch.object(client, 'report', side_effect=lambda phase, **kw: calls.append((phase, kw))), \
                patch.object(client, 'check_upload') as checked, \
                patch.object(client.shutil, 'disk_usage') as usage:
            usage.return_value.free = 4 * 1024**3
            client.download_release(self.published['manifest'])
        self.assertEqual(calls[-1][0], 'failed')
        self.assertIn('404', calls[-1][1]['error'])
        self.assertFalse(inbox.exists())
        self.assertFalse(inbox.with_suffix('.part').exists())
        checked.assert_not_called()

    def test_online_worker_validates_then_stops_at_confirmation(self):
        inbox = self.path / 'shared/firmware/upload.img'
        inbox.parent.mkdir(parents=True)
        calls = []
        with patch.object(client, 'INBOX', inbox), patch.object(client, 'device', return_value={'slot_size':1024*1024*1024}), \
                patch.object(client, 'report', side_effect=lambda phase, **kw: calls.append(phase)), \
                patch.object(client, 'check_upload', return_value={'phase': 'ready'}) as checked, \
                patch.object(client.shutil, 'disk_usage', return_value=type('Usage', (), {'free': 4 * 1024**3})()), \
                patch.object(client, 'write_slot') as write:
            client.download_release(self.published['manifest'])
            checked.assert_called_once()
            self.assertEqual(checked.call_args.args[0]['version'], 'test-1')
            self.assertTrue(inbox.exists())
            self.assertIn('checking', calls)
            write.assert_not_called()

    def test_corrupted_artifact_rejected_and_removed(self):
        artifact = self.root / 'releases/n1/stable/test-1/one-kvm-os_n1.img.xz'
        data = bytearray(artifact.read_bytes()); data[-1] ^= 1; artifact.write_bytes(data)
        inbox = self.path / 'shared/firmware/upload.img'; inbox.parent.mkdir(parents=True)
        calls = []
        with patch.object(client, 'INBOX', inbox), patch.object(client, 'device', return_value={'slot_size':1024*1024*1024}), \
                patch.object(client, 'report', side_effect=lambda phase, **kw: calls.append((phase, kw))), \
                patch.object(client, 'check_upload') as checked, \
                patch.object(client.shutil, 'disk_usage', return_value=type('Usage', (), {'free': 4 * 1024**3})()):
            client.download_release(self.published['manifest'])
            self.assertEqual(calls[-1][0], 'failed')
            self.assertIn('SHA256', calls[-1][1]['error'])
            checked.assert_not_called()
            self.assertFalse(inbox.exists())

    def test_lan_http_explicit_only_and_paths(self):
        for url, allow in [('http://example.com', True), (self.url, False), ('https://host@evil.com', False), ('https://example.com/../bad', False)]:
            with self.assertRaises(ValueError):
                ota.base_url(url, allow)
        self.assertEqual(ota.base_url(self.url, True), self.url)
        for path in ('//evil/path', '/releases/n1/../x', '/releases/n1/%2e%2e/x'):
            with self.assertRaises(ValueError):
                ota.release_path(path)

    def test_github_catalog_and_metadata_use_configured_repo(self):
        config = json.loads(self.source.read_text())
        config['server_url'] = 'https://github.com/project/firmware'
        self.source.write_text(json.dumps(config))
        github = [dict(tag_name='stable-test-1', draft=False, body='test notes', assets=[dict(name='one-kvm-os_n1.json'), dict(name='one-kvm-os_n1.img.xz')]),
                  dict(tag_name='stable-other', draft=False, assets=[dict(name='one-kvm-os_other.json')]),
                  dict(tag_name='testing-test-1', draft=False, assets=[])]
        with patch.object(client, 'metadata', return_value=json.dumps(github).encode()):
            catalog = client.release_list()
        self.assertEqual(len(catalog['releases']), 1)
        path = catalog['releases'][0]['manifest']
        manifest = json.loads((self.root / self.published['manifest'].lstrip('/')).read_text())
        manifest['version'] = 'stable-test-1'
        manifest['artifact']['path'] = '/releases/n1/stable/stable-test-1/one-kvm-os_n1.img.xz'
        with patch.object(client, 'metadata', return_value=json.dumps(manifest).encode()):
            self.assertEqual(client.verified_release(path)[1]['version'], 'stable-test-1')
            with self.assertRaisesRegex(ValueError, 'outside configured'):
                client.verified_release(path.replace('/project/', '/attacker/'))

    def test_multi_model_catalog_does_not_imply_writer_support(self):
        board = json.loads(self.args.board.read_text())
        board.update(id='future-rk', platform='rockchip', upgrade_engine='future-rk-ab-v1', upgrade_layout='future-rk-layout')
        path = self.path / 'future-board.json'; path.write_text(json.dumps(board))
        args = copy.copy(self.args); args.board = path
        publisher.publish(args)
        with urlopen(self.url + '/api/v1/releases') as response:
            self.assertEqual({r['device'] for r in json.load(response)['releases']}, {'n1', 'future-rk'})
        self.assertEqual(len(client.release_list()['releases']), 1)


if __name__ == '__main__':
    unittest.main()
