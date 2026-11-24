import importlib.util
import hashlib
import json
import subprocess
import tempfile
import sys
import unittest
from pathlib import Path
from unittest.mock import patch
import os
import shutil

SCRIPTS = Path(__file__).resolve().parents[1] / "make-openwrt/scripts"
sys.path.insert(0, str(SCRIPTS))
SPEC = importlib.util.spec_from_file_location("build_cli", SCRIPTS / "one-kvm-os.py")
CLI = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(CLI)


class WorkspaceTests(unittest.TestCase):
    def setUp(self):
        self.board = CLI.read_json(CLI.ROOT / "config/boards/n1.json")
        self.lock = CLI.read_json(CLI.ROOT / "config/upstreams.lock.json")

    def test_existing_workspace_is_preserved(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(CLI.subprocess, "run") as run:
            workspace = Path(directory)
            sentinel = workspace / "user-file"
            sentinel.write_text("keep")
            with self.assertRaises(FileExistsError):
                CLI.prepare(workspace, self.board, self.lock)
            self.assertEqual(sentinel.read_text(), "keep")
            run.assert_not_called()

    def test_configure_rejects_wrong_workspace_identity(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(CLI.subprocess, "run") as run:
            workspace = Path(directory)
            (workspace / "prepare.json").write_text(json.dumps({"workspace": "/different", "board": "n1"}))
            with self.assertRaisesRegex(ValueError, "workspace identity"):
                CLI.configure(workspace, self.board, self.lock)
            run.assert_not_called()

    def test_config_feeds_match_locked_revisions(self):
        content = (CLI.ROOT / "config/openwrt_main/feeds.conf.default").read_text()
        for name, spec in self.lock["feeds"].items():
            self.assertIn(f"src-git {name} {spec['url']}^{spec['commit']}\n", content)

    def test_build_uses_the_locked_application_without_a_local_source(self):
        with patch.object(sys, 'argv', ['remake', 'build']), patch.object(CLI, 'prepare'), \
                patch.object(CLI, 'prepared_source', return_value=(SCRIPTS, {})), \
                patch.object(CLI, 'configure'), patch.object(CLI, 'ensure_kernel'), \
                patch.object(CLI.subprocess, 'run') as run:
            run.return_value.returncode = 0
            with patch.dict(os.environ, {'ONE_KVM_SOURCE_URL': 'ambient-remote'}):
                self.assertEqual(CLI.main(), 0)
            self.assertEqual(len(run.call_args.args[0]), 2)
            self.assertNotIn('ONE_KVM_SOURCE_URL', run.call_args.kwargs['env'])

    def test_build_forwards_remote_url_and_ref(self):
        argv = ['remake', 'build', '--application-url', 'https://example.invalid/One-KVM.git',
                '--application-ref', 'release', '--jobs', '3']
        with patch.object(sys, 'argv', argv), patch.object(CLI, 'prepare'), \
                patch.object(CLI, 'prepared_source', return_value=(SCRIPTS, {})), \
                patch.object(CLI, 'configure'), patch.object(CLI, 'ensure_kernel'), \
                patch.object(CLI.subprocess, 'run') as run:
            run.return_value.returncode = 0
            self.assertEqual(CLI.main(), 0)
            environment = run.call_args.kwargs['env']
            self.assertEqual(environment['ONE_KVM_SOURCE_URL'], argv[3])
            self.assertEqual(environment['ONE_KVM_SOURCE_REF'], 'release')
            self.assertEqual(environment['JOBS'], '3')

    def test_local_source_cannot_select_remote_ref(self):
        argv = ['remake', 'build', '--application-source', '/local/One-KVM', '--application-ref', 'release']
        with patch.object(sys, 'argv', argv), patch.object(CLI.subprocess, 'run') as run:
            with self.assertRaises(SystemExit):
                CLI.main()
            run.assert_not_called()

    def test_pack_forwards_disk_image_options(self):
        argv = ['remake', 'pack', '--rootfs', '/base/rootfs.tar.gz', '--filename', 'test.img',
                '--disable-luci', '--no-compress']
        with patch.object(sys, 'argv', argv), patch.object(CLI.subprocess, 'run') as run:
            run.return_value.returncode = 0
            self.assertEqual(CLI.main(), 0)
            self.assertEqual(run.call_args.args[0][-4:], argv[-4:])

    def test_build_prepares_configures_and_reuses_the_kernel_export(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            workspace = root / 'workspace'
            source = workspace / 'build/openwrt'
            kernel_dir = root / 'output/kernel/n1'
            steps = []
            (root / 'config').mkdir()
            (root / 'config/upstreams.lock.json').write_text(json.dumps(self.lock))

            def prepare(path, board, lock, source_cache):
                steps.append('prepare')
                source.mkdir(parents=True)
                (path / 'prepare.json').write_text(json.dumps({
                    'workspace': str(path), 'board': board['id'], 'sources': lock['sources'],
                    'feeds': lock['feeds'], 'build_directory': str(source),
                }))

            def configure(path, board, _lock):
                steps.append('configure')
                (source / '.config').touch()
                (source / 'one-kvm-os.config').write_text(CLI.config_seed(board))
                (path / 'configuration-check.json').write_text('{}')

            def run(command, *, env, check=False):
                if Path(command[0]).name == 'build-kernel.sh':
                    steps.append('kernel')
                    self.assertTrue(check)
                    export = Path(command[command.index('--export-dir') + 1])
                    export.mkdir()
                    (export / 'export.json').write_text(json.dumps({
                        'board': 'n1', 'kernel_name': self.board['kernel_version'] + self.board['kernel_localversion'],
                    }))
                else:
                    steps.append('build and pack')
                    self.assertEqual(env['KERNEL_EXPORT_DIR'], str(kernel_dir))
                    self.assertEqual(env['IMAGE_OUTPUT_DIR'], str(root / 'image'))
                    self.assertEqual(env['ONE_KVM_OS_VERSION'], 'test-1')
                return subprocess.CompletedProcess(command, 0)

            argv = ['remake', 'build', '--workspace', str(workspace), '--output', str(root / 'image'),
                    '--os-version', 'test-1']
            with patch.object(sys, 'argv', argv), patch.dict(os.environ, {'ROOTFS_ONLY': '0', 'KERNEL_EXPORT_DIR': ''}), \
                    patch.object(CLI, 'ROOT', root), \
                    patch.object(CLI, 'prepare', side_effect=prepare), \
                    patch.object(CLI, 'configure', side_effect=configure), patch.object(CLI.subprocess, 'run', side_effect=run):
                self.assertEqual(CLI.main(), 0)
                self.assertEqual(CLI.main(), 0)
            self.assertEqual(steps, ['prepare', 'configure', 'kernel', 'build and pack', 'build and pack'])


class LoopOwnershipTests(unittest.TestCase):
    def test_detach_refuses_changed_backing_file(self):
        import loop_devices
        with patch('loop_devices.subprocess.check_output', return_value='/srv/another-task/image.img\n'), \
                patch('loop_devices.subprocess.run') as run:
            with self.assertRaises(ValueError):
                loop_devices.detach('/dev/loop50', Path('/srv/owned-task/image.img'))
            run.assert_not_called()


class NativeInputTests(unittest.TestCase):
    def test_libyuv_metadata_is_staged_and_invalidates_the_native_fingerprint(self):
        import native_dependencies as native
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            project = base / 'project'
            shutil.copytree(CLI.ROOT / 'package', project / 'package',
                            ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
            (project / 'config').mkdir()
            shutil.copyfile(CLI.ROOT / 'config/upstreams.lock.json', project / 'config/upstreams.lock.json')
            workspace = base / 'workspace'
            openwrt = workspace / 'build/openwrt'
            openwrt.mkdir(parents=True)
            (openwrt / 'rules.mk').touch()
            template = project / 'package/libyuv/files/libyuv.pc'
            installed = openwrt / 'package/one-kvm-os/libyuv/files/libyuv.pc'
            with patch.object(native, 'ROOT', project):
                first = native.stage(workspace)
                self.assertEqual(installed.read_bytes(), template.read_bytes())
                self.assertIn('package/libyuv/files/libyuv.pc', first['recipes_sha256'])
                template.write_text(template.read_text().replace('-lyuv', '-lyuv -lm'))
                second = native.stage(workspace)
                self.assertNotEqual(first['fingerprint'], second['fingerprint'])
                self.assertEqual(installed.read_bytes(), template.read_bytes())

    def test_shared_media_build_scripts_are_verified(self):
        from native_dependencies import validate_application
        with tempfile.TemporaryDirectory() as directory:
            application = Path(directory)
            inputs = []
            for name in ('Dockerfile.arm64', 'ffmpeg.patch', 'build-native.sh', 'versions.env'):
                path = application / name
                path.write_text(name)
                inputs.append({'path': name, 'sha256': hashlib.sha256(path.read_bytes()).hexdigest()})
            lock = {'upstream_build': inputs[0], 'upstream_ffmpeg_patch': inputs[1],
                    'upstream_build_inputs': inputs[2:]}
            validate_application(application, lock)
            (application / 'versions.env').write_text('changed media version')
            with self.assertRaisesRegex(ValueError, 'dependency input changed: versions.env'):
                validate_application(application, lock)

    def test_application_revision_can_change_without_changing_media_inputs(self):
        content = b'locked media build input\n'
        lock = {key: {'path': name, 'sha256': hashlib.sha256(content).hexdigest()}
                for key, name in (('upstream_build', 'build/cross/Dockerfile.arm64'),
                                  ('upstream_ffmpeg_patch', 'build/cross/patches/ffmpeg.patch'))}
        with tempfile.TemporaryDirectory() as directory:
            application = Path(directory)
            for key in ('upstream_build', 'upstream_ffmpeg_patch'):
                item = lock[key]
                destination = application / item['path']
                destination.parent.mkdir(parents=True, exist_ok=True)
                destination.write_bytes(content)
            (application / '.one-kvm-os-source.json').write_text(json.dumps({'source_commit': '1' * 40}))
            from native_dependencies import validate_application
            validate_application(application, lock)
            (application / lock['upstream_build']['path']).write_text('changed dependency inputs')
            with self.assertRaisesRegex(ValueError, 'dependency input changed'):
                validate_application(application, lock)


if __name__ == "__main__":
    unittest.main()
