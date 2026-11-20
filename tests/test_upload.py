"""Pure validation and preservation tests; no device writes."""
import importlib.machinery
import importlib.util
import json
import hashlib
import lzma
import errno
import io
import os
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch
from initramfs_fixture import write_initramfs

SCRIPT = Path(__file__).resolve().parents[1] / 'make-openwrt/openwrt-files/common-files/usr/libexec/one-kvm-upgrade'
loader = importlib.machinery.SourceFileLoader('upload_upgrade', str(SCRIPT))
spec = importlib.util.spec_from_loader(loader.name, loader)
upgrade = importlib.util.module_from_spec(spec)
loader.exec_module(upgrade)


class UploadTests(unittest.TestCase):
    def test_raw_and_xz_uploads_reach_confirmation_with_original_hash(self):
        unit, data, packed = self.xz_fixture()
        for content, name in ((data, 'image.img'), (packed, 'upload.img.xz')):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as directory:
                base = Path(directory)
                inbox, jobs = base / 'upload.img', base / 'jobs'
                inbox.write_bytes(content)
                inode = inbox.stat().st_ino
                dev = dict(slot_size=1024 * unit, identity={}, slot=2, target='/fixture')
                with patch.object(upgrade, 'MIB', unit), patch.object(upgrade, 'INBOX', inbox), \
                        patch.object(upgrade, 'JOBS', jobs), patch.object(upgrade, 'device', return_value=dev), \
                        patch.object(upgrade, 'report', side_effect=lambda phase, **kw: dict(phase=phase, **kw)), \
                        patch.object(upgrade, 'image_mounts') as mounts, \
                        patch.object(upgrade, 'validate_payload', return_value={'boot_payload': {}}), \
                        patch.object(upgrade.os, 'sync'):
                    mounts.return_value.__enter__.return_value = (base, base)
                    result = upgrade.check_upload()
                job = jobs / result['job_id']
                self.assertEqual(result['phase'], 'ready')
                self.assertEqual(result['sha256'], hashlib.sha256(content).hexdigest())
                self.assertEqual(result['raw_sha256'], hashlib.sha256(data).hexdigest())
                self.assertEqual((job / name).stat().st_ino, inode)
                self.assertEqual((job / 'image.img').read_bytes(), data)
                self.assertFalse(inbox.exists())

    def test_prepare_checks_shared_capacity_before_upload(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            with patch.object(upgrade, 'INBOX', base / 'shared/upload.img'), \
                    patch.object(upgrade, 'STATE', base / 'shared/status.json'), \
                    patch.object(upgrade, 'LOCK', base / 'lock'), \
                    patch.object(upgrade, 'device', return_value={'slot_size': 1024 * upgrade.MIB}), \
                    patch.object(upgrade, 'clean_unconfirmed'), patch.object(upgrade, 'report'), \
                    patch.object(upgrade.shutil, 'disk_usage') as usage:
                usage.return_value.free = 4 * 1024 * upgrade.MIB
                result = upgrade.main(['prepare', str(upgrade.MIB), 'img.xz'])
                self.assertEqual(result['path'], str(base / 'shared/upload.img'))
                usage.assert_called_with(base / 'shared')
                usage.return_value.free = 16 * upgrade.MIB
                with self.assertRaisesRegex(ValueError, '共享分区空间不足'):
                    upgrade.main(['prepare', str(upgrade.MIB), 'img.xz'])

    def xz_fixture(self):
        # Scale the image units while retaining real sector geometry and XZ I/O.
        unit = 4096
        data = bytearray((260 + 1024) * unit)
        data[510:512] = b'\x55\xaa'
        struct.pack_into('<II', data, 470, 260 * unit // 512, 1024 * unit // 512)
        data[-8192:] = bytes(range(256)) * 32
        packed = lzma.compress(data, filters=[dict(id=lzma.FILTER_LZMA2, dict_size=65536)])
        return unit, data, packed

    def test_xz_reports_output_progress_and_hashes_original_bytes(self):
        unit, data, packed = self.xz_fixture()
        with tempfile.TemporaryDirectory() as directory:
            source, target = Path(directory) / 'upload.xz', Path(directory) / 'image'
            source.write_bytes(packed)
            updates = []
            with patch.object(upgrade, 'MIB', unit):
                digests = upgrade.decompress_xz(source, target, 1024 * unit,
                                               lambda done, total: updates.append((done, total)))
            self.assertEqual(target.read_bytes(), data)
            self.assertLess(target.stat().st_blocks * 512, len(data) // 4,
                            'Zero-filled image regions should not consume disk blocks')
            self.assertEqual(digests, (hashlib.sha256(packed).hexdigest(), hashlib.sha256(data).hexdigest()))
            self.assertGreater(len(updates), 2)
            self.assertEqual(updates[-1], (len(data), len(data)))
            self.assertTrue(all(done < total for done, total in updates[:-1]))
            self.assertEqual(updates, sorted(updates))

    def test_sparse_xz_preserves_trailing_zeros_and_logical_length(self):
        unit, data, _ = self.xz_fixture()
        data[-8192:] = bytes(8192)
        packed = lzma.compress(data, filters=[dict(id=lzma.FILTER_LZMA2, dict_size=65536)])
        with tempfile.TemporaryDirectory() as directory:
            source, target = Path(directory) / 'upload.xz', Path(directory) / 'image'
            source.write_bytes(packed)
            with patch.object(upgrade, 'MIB', unit):
                digests = upgrade.decompress_xz(source, target, 1024 * unit)
            self.assertEqual(target.stat().st_size, len(data))
            self.assertEqual(target.read_bytes(), data)
            self.assertEqual(digests[1], hashlib.sha256(data).hexdigest())

    def test_bad_xz_never_reports_complete_and_removes_partial_image(self):
        unit, data, packed = self.xz_fixture()
        corrupt = bytearray(packed)
        corrupt[-16] ^= 1
        for content in (packed[:-8], bytes(corrupt), packed + b'trailing', packed + packed):
            with self.subTest(length=len(content)), tempfile.TemporaryDirectory() as directory:
                source, target = Path(directory) / 'upload.xz', Path(directory) / 'image'
                source.write_bytes(content)
                updates = []
                with patch.object(upgrade, 'MIB', unit), self.assertRaises((ValueError, lzma.LZMAError)):
                    upgrade.decompress_xz(source, target, 1024 * unit,
                                          lambda done, total: updates.append((done, total)))
                self.assertFalse(target.exists())
                self.assertTrue(all(done < total for done, total in updates))

    def test_progress_is_throttled_without_global_sync_and_terminal_state_is_durable(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(upgrade, 'STATE', Path(directory) / 'status.json'):
            with patch.object(upgrade.os, 'sync') as sync, patch.object(upgrade.os, 'fsync') as fsync:
                with patch.object(upgrade.time, 'monotonic', side_effect=[0, .2, 1.2, 1.3]):
                    progress = upgrade.progress_reporter('unpacking', job_id='fixture')
                    progress(10, 100)
                    self.assertEqual(json.loads(upgrade.STATE.read_text())['completed_bytes'], 0)
                    progress(50, 100)
                    self.assertEqual(json.loads(upgrade.STATE.read_text())['completed_bytes'], 50)
                    progress(100, 100)
                self.assertEqual(json.loads(upgrade.STATE.read_text())['completed_bytes'], 100)
                sync.assert_not_called()
                fsync.assert_not_called()
                for phase in ('backing_up', 'writing_rootfs', 'starting'):
                    upgrade.report(phase)
                sync.assert_not_called()
                fsync.assert_not_called()
                upgrade.report('ready')
                sync.assert_called_once()
                fsync.assert_called_once()

    def test_custom_capacity_bounds_and_slot_fit(self):
        for size in (1024, 1536, 2048, 8192):
            self.assertTrue(upgrade.valid_root_size(size * upgrade.MIB))
            self.assertTrue(upgrade.valid_image_size((260 + size) * upgrade.MIB))
        for size in (512, 1025, 8448):
            self.assertFalse(upgrade.valid_root_size(size * upgrade.MIB))
        with patch.object(upgrade, 'table', return_value=[{}, {'size': 1536 * upgrade.MIB}]):
            upgrade.image_fits_slot(Path('/fixture.img'), {'slot_size': 2048 * upgrade.MIB})
            with self.assertRaisesRegex(ValueError, 'exceeds the installed slot'):
                upgrade.image_fits_slot(Path('/fixture.img'), {'slot_size': 1024 * upgrade.MIB})

    def test_payload_without_docker_is_accepted_but_application_is_required(self):
        with tempfile.TemporaryDirectory() as directory:
            root, boot = (Path(directory) / name for name in ('root', 'boot'))
            for name in ('etc/config', 'etc/dropbear', 'root', 'www', 'usr/bin', 'usr/libexec', 'lib/modules/6.12.n1'):
                (root / name).mkdir(parents=True, exist_ok=True)
            payload = {}
            for name in ('zImage', 'uInitrd', 'dtb/amlogic/meson-gxl-s905d-phicomm-n1.dtb'):
                path = boot / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b'boot payload')
                if name == 'uInitrd':
                    write_initramfs(path)
                payload[name] = upgrade.sha(path)
            info = dict(board='n1', arch='aarch64', layout_version=3, layout=upgrade.LAYOUT,
                        upload_upgrade=True, kernel='6.12.n1', boot_payload=payload)
            (root / 'etc/one-kvm-os-release').write_text(json.dumps(info))
            for name in ('etc/fstab', 'etc/shadow', 'usr/bin/one-kvm', 'usr/libexec/one-kvm-upgrade', 'www/index.html'):
                (root / name).touch()
            upgrade.validate_payload(boot, root)
            (root / 'usr/bin/one-kvm').unlink()
            with self.assertRaisesRegex(ValueError, 'Required runtime payload missing'):
                upgrade.validate_payload(boot, root)
            # A valid checksum on an empty exported initramfs is still unbootable.
            write_initramfs(boot / 'uInitrd', empty=True)
            info['boot_payload']['uInitrd'] = upgrade.sha(boot / 'uInitrd')
            (root / 'etc/one-kvm-os-release').write_text(json.dumps(info))
            with self.assertRaisesRegex(ValueError, 'Invalid UUID initramfs'):
                upgrade.validate_payload(boot, root)

    def test_upgrade_service_stop_handles_optional_docker(self):
        with tempfile.TemporaryDirectory() as directory:
            init = Path(directory)
            (init / 'one-kvm').touch()
            stopped = []
            with patch.object(upgrade.subprocess, 'run') as run, patch.object(upgrade, 'cmd') as cmd:
                run.return_value.returncode = 0
                upgrade.stop_application_services(stopped, init)
                self.assertEqual(stopped, ['one-kvm'])
                cmd.assert_called_once_with(init / 'one-kvm', 'stop')
            (init / 'dockerd').touch()
            stopped = []
            with patch.object(upgrade.subprocess, 'run') as run, patch.object(upgrade, 'cmd') as cmd:
                run.return_value.returncode = 0
                upgrade.stop_application_services(stopped, init)
                self.assertEqual(stopped, ['one-kvm', 'dockerd'])
                self.assertEqual(cmd.call_count, 2)

    def test_boot_cleanup_keeps_current_previous_and_unowned_paths(self):
        with tempfile.TemporaryDirectory() as directory:
            boot = Path(directory)
            payloads = boot / 'one-kvm-upgrades'
            payloads.mkdir()
            for name in ('a' * 24, 'b' * 24, 'c' * 24, 'user-files'):
                (payloads / name).mkdir()
            upgrade.prune_boot_payloads(boot, '/one-kvm-upgrades/' + 'a' * 24 + '/zImage',
                                       '/one-kvm-upgrades/' + 'b' * 24 + '/zImage')
            self.assertEqual({p.name for p in payloads.iterdir()}, {'a' * 24, 'b' * 24, 'user-files'})

    def test_lock_excludes_second_task_and_worker_requires_same_inode(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(upgrade, 'LOCK', Path(directory) / 'upgrade.lock'):
                with upgrade.locked() as owner:
                    upgrade.inherited_lock(owner.fileno())
                    with self.assertRaises(BlockingIOError):
                        with upgrade.locked():
                            self.fail('Concurrent task acquired the lock')
                    with (Path(directory) / 'other').open('w') as other:
                        with self.assertRaises(ValueError):
                            upgrade.inherited_lock(other.fileno())

    def test_foreign_board_and_layout_rejected(self):
        base = dict(board='n1', arch='aarch64', layout_version=3, layout=upgrade.LAYOUT)
        upgrade.check_identity(base)
        for key, value in [('board', 'rk3588'), ('arch', 'x86_64'), ('layout_version', 2), ('layout', 'unknown')]:
            with self.assertRaises(ValueError):
                upgrade.check_identity(dict(base, **{key: value}))

    def test_preserves_password_keys_and_allowlisted_uci_only(self):
        with tempfile.TemporaryDirectory() as directory:
            source, target = (Path(directory) / name for name in ('source', 'target'))
            (source / 'etc/config').mkdir(parents=True)
            (source / 'etc/dropbear').mkdir()
            (source / 'etc/shadow').write_text('root:changed-user-hash\n')
            (source / 'etc/dropbear/dropbear_ed25519_host_key').write_bytes(b'user-host-key')
            (source / 'etc/config/network').write_text('user network')
            (source / 'etc/config/amlogic').write_text('untrusted old upgrade source')
            upgrade.restore_settings(source, target, True)
            self.assertEqual((target / 'etc/shadow').read_text(), 'root:changed-user-hash\n')
            self.assertEqual((target / 'etc/config/network').read_text(), 'user network')
            self.assertFalse((target / 'etc/config/amlogic').exists())
            clean = Path(directory) / 'clean'
            upgrade.restore_settings(source, clean, False)
            self.assertTrue((clean / 'etc/shadow').exists())
            self.assertFalse((clean / 'etc/config/network').exists())

    def test_configuration_symlink_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            source, target = (Path(directory) / name for name in ('source', 'target'))
            source.symlink_to('/etc/passwd')
            with self.assertRaises(ValueError):
                upgrade.regular_copy(source, target)

    def test_partition_table_parser_and_bad_magic(self):
        with tempfile.TemporaryDirectory() as directory:
            image = Path(directory) / 'image'
            data = bytearray(512)
            data[510:] = b'\x55\xaa'
            data[450] = 0xc
            struct.pack_into('<II', data, 454, 8192, 524288)
            image.write_bytes(data)
            self.assertEqual(upgrade.table(image)[0], dict(start=4 * upgrade.MIB, size=256 * upgrade.MIB, type=0xc))
            image.write_bytes(b'bad image')
            with self.assertRaises(ValueError):
                upgrade.table(image)


class StreamingUploadTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)
        self.inbox = self.base / 'shared/upload.img'
        self.records = []
        patches = [patch.object(upgrade, 'INBOX', self.inbox),
                   patch.object(upgrade, 'STATE', self.inbox.with_name('status.json')),
                   patch.object(upgrade, 'JOBS', self.inbox.parent / 'jobs'),
                   patch.object(upgrade, 'LOCK', self.base / 'upgrade.lock'),
                   patch.object(upgrade, 'device', return_value={'slot_size': 1024 * upgrade.MIB}),
                   patch.object(upgrade, 'cmd', return_value='{"access":true}'),
                   patch.object(upgrade, 'report', side_effect=self.record),
                   patch.object(upgrade, 'begin_check', side_effect=self.begin_check)]
        self.mocks = [self.enterContext(p) for p in patches]

    def record(self, phase, **fields):
        record = dict(phase=phase, **fields)
        self.records.append(record)
        return record

    def begin_check(self, lock):
        self.assertGreaterEqual(os.fstat(lock.fileno()).st_size, 0)
        with self.assertRaises(BlockingIOError), upgrade.locked():
            self.fail('Upload lock was released before starting validation')
        self.assertTrue(self.inbox.is_file())
        return {'phase': 'checking'}

    def environment(self, size):
        return dict(REQUEST_METHOD='POST', HTTP_AUTHORIZATION='Bearer ' + 'a' * 32,
                    CONTENT_TYPE='application/x-xz', CONTENT_LENGTH=str(size))

    def test_upload_streams_in_bounded_chunks_directly_to_shared(self):
        payload = bytes(range(256)) * 9000
        requests = []

        class Stream(io.BytesIO):
            def read(self, size=-1):
                requests.append(size)
                return super().read(min(size, 65536))

        result = upgrade.receive_upload(Stream(payload), self.environment(len(payload)))
        self.assertEqual(result, {'phase': 'checking'})
        self.assertEqual(self.inbox.read_bytes(), payload)
        self.assertTrue(all(0 < size <= upgrade.MIB for size in requests))
        self.assertGreater(len(requests), 2)
        self.assertEqual(self.inbox.stat().st_mode & 0o777, 0o600)
        self.assertFalse(self.inbox.with_suffix('.part').exists())
        self.assertEqual(self.records[-1]['completed_bytes'], len(payload))
        access_calls = [json.loads(call.args[-1]) for call in self.mocks[5].call_args_list]
        self.assertEqual([(call['scope'], call['object'], call['function']) for call in access_calls],
                         [('cgi-io', 'upload', 'write'), ('file', str(self.inbox), 'write')])

    def test_bad_session_or_readonly_acl_is_rejected_before_reading_or_disk_access(self):
        env = self.environment(10)
        for change in ({'HTTP_AUTHORIZATION': ''}, {'REQUEST_METHOD': 'GET'}, {}):
            with self.subTest(change=change):
                self.mocks[5].return_value = '{"access":false}'
                stream = io.BytesIO(b'not read')
                with self.assertRaises(ValueError):
                    upgrade.receive_upload(stream, dict(env, **change))
                self.assertEqual(stream.tell(), 0)
                self.assertFalse(self.inbox.parent.exists())
        self.mocks[4].assert_not_called()
        self.mocks[7].assert_not_called()

    def test_interrupted_upload_cleans_partial_file_and_does_not_validate(self):
        with self.assertRaisesRegex(ValueError, '上传中断'):
            upgrade.receive_upload(io.BytesIO(b'partial'), self.environment(100))
        self.assertFalse(self.inbox.exists())
        self.assertFalse(self.inbox.with_suffix('.part').exists())
        self.assertEqual(self.records[-1]['phase'], 'failed')
        self.mocks[7].assert_not_called()

    def test_disk_write_failure_cleans_partial_file(self):
        with patch.object(upgrade.os, 'fsync', side_effect=OSError(errno.ENOSPC, 'disk full')):
            with self.assertRaises(OSError):
                upgrade.receive_upload(io.BytesIO(b'complete'), self.environment(8))
        self.assertFalse(self.inbox.exists())
        self.assertFalse(self.inbox.with_suffix('.part').exists())
        self.mocks[7].assert_not_called()

    def test_invalid_size_format_and_shared_capacity_are_rejected_before_reading(self):
        for change in ({'CONTENT_LENGTH': '-1'}, {'CONTENT_LENGTH': str(1536 * upgrade.MIB + 1)},
                       {'CONTENT_LENGTH': str(2**31), 'CONTENT_TYPE': 'application/octet-stream'},
                       {'CONTENT_TYPE': 'application/zip'}, {'CONTENT_TYPE': 'application/octet-stream'}):
            with self.subTest(change=change):
                stream = io.BytesIO(b'not read')
                with self.assertRaises(ValueError):
                    upgrade.receive_upload(stream, dict(self.environment(10), **change))
                self.assertEqual(stream.tell(), 0)
        with patch.object(upgrade.shutil, 'disk_usage') as usage:
            usage.return_value.free = 0
            stream = io.BytesIO(b'not read')
            with self.assertRaisesRegex(ValueError, '共享分区空间不足'):
                upgrade.receive_upload(stream, self.environment(10))
            self.assertEqual(stream.tell(), 0)
        self.mocks[7].assert_not_called()


if __name__ == '__main__':
    unittest.main()
