"""HDMI boot output, saved web settings and staged console provenance."""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import pty
import select
import shlex
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest


ROOT = Path(__file__).resolve().parents[1]
FILES = ROOT / 'make-openwrt/openwrt-files'
BANNER = FILES / 'common-files/usr/libexec/one-kvm-hdmi-login'
ENDPOINT = FILES / 'common-files/usr/libexec/one-kvm-web-endpoint'
sys.path.insert(0, str(ROOT / 'make-openwrt/scripts'))
from stage_files import stage


class SavedEndpointTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='one-kvm-endpoint-')
        self.addCleanup(temporary.cleanup)
        # Exercise SQLite URI escaping as well as ordinary filesystem paths.
        self.data = Path(temporary.name) / 'data #?% with spaces'
        self.data.mkdir()
        self.database = self.data / 'one-kvm.db'

    def config(self, value):
        with sqlite3.connect(self.database) as connection:
            connection.execute('CREATE TABLE IF NOT EXISTS config (key TEXT PRIMARY KEY, value TEXT)')
            connection.execute('INSERT OR REPLACE INTO config VALUES (?, ?)',
                               ('app_config', json.dumps(value)))

    def endpoint(self):
        return subprocess.run([sys.executable, str(ENDPOINT), str(self.data)],
                              capture_output=True, text=True, timeout=3)

    def test_saved_https_port_without_startup_logs(self):
        self.config({'web': {'https_enabled': True, 'https_port': 9443, 'http_port': 9000}})
        before = self.database.read_bytes()
        result = self.endpoint()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, 'https://0.0.0.0:9443\n')
        self.assertEqual(self.database.read_bytes(), before)

    def test_absent_fields_follow_application_defaults(self):
        self.config({'web': {}})
        self.assertEqual(self.endpoint().stdout, 'http://0.0.0.0:8080\n')

    def test_missing_database_is_not_created_and_has_no_guessed_url(self):
        result = self.endpoint()
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout, '')
        self.assertFalse(self.database.exists())

    def test_invalid_configuration_has_no_guessed_url(self):
        for web in ({'http_port': 0}, {'http_port': 65536}, {'http_port': True},
                    {'https_enabled': 'false'}, None):
            with self.subTest(web=web):
                self.config({'web': web})
                result = self.endpoint()
                self.assertEqual(result.returncode, 1)
                self.assertEqual(result.stdout, '')

    def test_reader_observes_latest_committed_wal_settings(self):
        self.config({'web': {'http_port': 9000}})
        with sqlite3.connect(self.database) as writer:
            writer.execute('PRAGMA journal_mode=WAL')
            writer.execute('UPDATE config SET value = ?',
                           (json.dumps({'web': {'https_enabled': True, 'https_port': 9443}}),))
            writer.commit()
            self.assertEqual(self.endpoint().stdout, 'https://0.0.0.0:9443\n')


class HdmiBannerTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='one-kvm-hdmi-')
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.data = self.directory / 'data'
        self.data.mkdir()
        with sqlite3.connect(self.data / 'one-kvm.db') as connection:
            connection.execute('CREATE TABLE config (key TEXT PRIMARY KEY, value TEXT)')
            connection.execute('INSERT INTO config VALUES (?, ?)',
                               ('app_config', json.dumps({'web': {'https_enabled': True, 'https_port': 9443}})))
        self.mock('uci', '''case "$3" in
one-kvm.main.data_dir) printf '%s\n' "$TEST_DATA_DIR" ;;
network.lan.device|one-kvm-os.main.uplink) printf 'eth0\n' ;;
*) exit 1 ;;
esac
''')
        self.mock('ip', '''case "$*" in
'-4 route show default') [ -z "$TEST_ROUTE" ] || printf '%s\n' "$TEST_ROUTE" ;;
'-o -4 address show scope global') [ -z "$TEST_ADDRESSES" ] || printf '%s\n' "$TEST_ADDRESSES" ;;
*) exit 1 ;;
esac
''')
        self.mock('one-kvm', "printf 'one-kvm 0.2.8\\n'\n")
        self.mock('hostname', "printf 'one-kvm-review\\n'\n")
        self.mock('sleep', 'exit 0\n')
        self.mock('askfirst', "printf 'ASKFIRST_REACHED\\n'\n")
        self.login = self.mock('login', "printf 'LOGIN_REACHED\\n'\n")
        helper = self.mock('endpoint', 'exec {} {} "$@"\n'.format(
            shlex.quote(sys.executable), shlex.quote(str(ENDPOINT))))
        release = self.directory / 'openwrt_release'
        release.write_text("DISTRIB_DESCRIPTION='OpenWrt fixture'\n")
        self.script = self.directory / 'banner'
        self.script.write_text(BANNER.read_text()
                               .replace('/usr/libexec/one-kvm-web-endpoint', str(helper))
                               .replace('/etc/openwrt_release', str(release))
                               .replace('/sbin/askfirst', str(self.directory / 'askfirst'))
                               .replace('/usr/libexec/login.sh', str(self.login)))
        self.env = {**os.environ, 'PATH': str(self.directory) + ':' + os.environ['PATH'],
                    'TEST_DATA_DIR': str(self.data), 'TEST_ROUTE': 'default dev eth0 scope link',
                    'TEST_ADDRESSES': '2: docker0 inet 172.17.0.1/16 scope global docker0\n'
                                      '3: eth0 inet 192.168.1.12/24 scope global eth0'}

    def mock(self, name, body):
        path = self.directory / name
        path.write_text('#!/bin/sh\n' + body)
        path.chmod(0o755)
        return path

    def render(self, **env):
        return subprocess.run(['/bin/sh', str(self.script)], env={**self.env, **env},
                              capture_output=True, text=True, check=True, timeout=3).stdout

    def test_complete_banner_prefers_direct_route_over_docker(self):
        output = self.render()
        for text in ('One-KVM version:  0.2.8', 'OS version:       OpenWrt fixture',
                     'Hostname:         one-kvm-review', 'IPv4 for eth0:',
                     'One-KVM Web UI:   https://192.168.1.12:9443',
                     'For more information, help or support, visit:', 'https://docs.one-kvm.cn/'):
            self.assertIn(text, output)
        self.assertNotIn('LOGIN_REACHED', output)

    def test_uplink_is_used_when_no_default_route_exists(self):
        self.assertIn('One-KVM Web UI:   https://192.168.1.12:9443', self.render(TEST_ROUTE=''))

    def test_no_network_and_no_configuration_have_honest_waiting_messages(self):
        output = self.render(TEST_ADDRESSES='')
        self.assertIn('IPv4:             not assigned', output)
        self.assertIn('waiting for a network address (port 9443)', output)
        (self.data / 'one-kvm.db').unlink()
        output = self.render()
        self.assertIn('waiting for service configuration', output)
        self.assertNotIn('http://192.168.1.12:8080', output)

    def test_banner_precedes_enter_and_login_with_real_openwrt_askfirst(self):
        sources = list((ROOT / 'work/onecloud-pack-test/build/openwrt/build_dir').glob(
            'target-*/procd-default/procd-*/utils/askfirst.c'))
        if not sources or not shutil.which('cc'):
            self.skipTest('requires prepared OpenWrt procd sources and a native C compiler')
        subprocess.run(['cc', str(sources[0]), '-o', str(self.directory / 'askfirst')],
                       check=True, capture_output=True)
        master, slave = pty.openpty()
        process = subprocess.Popen(['/bin/sh', str(self.script)], env=self.env,
                                   stdin=slave, stdout=slave, stderr=slave)
        os.close(slave)

        def read_until(marker):
            output = b''
            deadline = time.monotonic() + 3
            while marker not in output and time.monotonic() < deadline:
                if select.select([master], [], [], 0.1)[0]:
                    try:
                        output += os.read(master, 4096)
                    except OSError:
                        break
            self.assertIn(marker, output)
            return output

        try:
            before = read_until(b'Please press Enter to activate this console.')
            self.assertIn(b'https://192.168.1.12:9443', before)
            self.assertIn(b'https://docs.one-kvm.cn/', before)
            self.assertNotIn(b'LOGIN_REACHED', before)
            os.write(master, b'\n')
            read_until(b'LOGIN_REACHED')
            process.wait(timeout=3)
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
            os.close(master)


class ConsoleStagingTests(unittest.TestCase):
    def test_all_boards_stage_hdmi_only_and_hash_the_installed_inittab(self):
        spec = importlib.util.spec_from_file_location('assembly_console', ROOT / 'make-openwrt/scripts/assemble-n1.py')
        assembly = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(assembly)
        for board in ('n1', 'onecloud', 'onecloud-pro'):
            with self.subTest(board=board), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                stage(root, json.loads((ROOT / 'config/boards' / (board + '.json')).read_text()))
                inittab = root / 'etc/inittab'
                lines = inittab.read_text().splitlines()
                self.assertIn('tty0::respawnlate:/usr/libexec/one-kvm-hdmi-login', lines)
                self.assertIn('ttyAML0::askfirst:/usr/libexec/login.sh', lines)
                self.assertEqual(sum('one-kvm-hdmi-login' in line for line in lines), 1)
                askfirst = root / 'sbin/askfirst'
                askfirst.parent.mkdir()
                askfirst.write_text('#!/bin/sh\n')
                askfirst.chmod(0o755)
                with self.assertRaisesRegex(ValueError, 'python3-sqlite3'):
                    assembly.check_hdmi_console(root)
                # OpenWrt installs bytecode rather than stdlib .py source files.
                sqlite_module = root / 'usr/lib/python3.13/lib-dynload/_sqlite3.test.so'
                sqlite_module.parent.mkdir(parents=True)
                sqlite_module.touch()
                sqlite_package = root / 'usr/lib/python3.13/sqlite3/__init__.pyc'
                sqlite_package.parent.mkdir()
                sqlite_package.touch()
                self.assertEqual(assembly.check_hdmi_console(root),
                                 hashlib.sha256(inittab.read_bytes()).hexdigest())


if __name__ == '__main__':
    unittest.main()
