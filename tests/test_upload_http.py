"""Exercise the CGI entry through the pinned ARM uhttpd, without device writes."""
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import tempfile
import time
import unittest
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
OVERLAY = ROOT / 'make-openwrt/openwrt-files/common-files'


class UploadHTTPTests(unittest.TestCase):
    def test_arm_uhttpd_passes_binary_body_and_authorization_to_cgi(self):
        sysroot = Path(os.environ.get('ONE_KVM_UHTTPD_ROOT', ROOT /
            'work/onecloud-20261018/build/openwrt/staging_dir/target-arm_cortex-a5+neon-vfpv4_musl_eabi/root-armsr'))
        binary = sysroot / 'usr/sbin/uhttpd'
        qemu = shutil.which('qemu-arm-static')
        if not qemu or not binary.is_file():
            self.skipTest('Prepared ARM uhttpd and qemu-arm-static are required')
        with tempfile.TemporaryDirectory(prefix='one-kvm-http-') as directory:
            base = Path(directory)
            helper = base / 'receiver'
            # Only device probing, ACL service and checker execution are mocked.
            # Actual uhttpd, CGI wrapper, request headers, locks and file I/O run.
            helper.write_text('''#!/usr/bin/python3
import importlib.machinery, importlib.util, json, sys
from pathlib import Path
loader = importlib.machinery.SourceFileLoader('receiver', %r)
spec = importlib.util.spec_from_loader(loader.name, loader)
u = importlib.util.module_from_spec(spec)
loader.exec_module(u)
u.INBOX = Path(%r) / 'shared/upload.img'
u.STATE = u.INBOX.with_name('status.json')
u.JOBS = u.INBOX.parent / 'jobs'
u.LOCK = Path(%r) / 'upgrade.lock'
u.MIB = 4096
u.device = lambda: {'slot_size': 1024 * u.MIB}
u.cmd = lambda *args: '{"access":true}'
u.begin_check = lambda lock: {'phase':'checking'}
try:
    print(json.dumps(u.main(sys.argv[1:])))
except Exception as e:
    print(json.dumps({'error': str(e)}))
''' % (str(OVERLAY / 'usr/libexec/one-kvm-upgrade'), str(base), str(base)))
            helper.chmod(0o755)
            cgi = base / 'www/cgi-bin/one-kvm-upload'
            cgi.parent.mkdir(parents=True)
            cgi.write_text((OVERLAY / 'www/cgi-bin/one-kvm-upload').read_text()
                           .replace('/usr/libexec/one-kvm-upgrade', str(helper)))
            cgi.chmod(0o755)
            with socket.socket() as sock:
                sock.bind(('127.0.0.1', 0))
                port = sock.getsockname()[1]
            with tempfile.TemporaryFile() as errors:
                process = subprocess.Popen([qemu, '-L', str(sysroot), str(binary), '-f',
                    '-h', str(base / 'www'), '-x', '/cgi-bin', '-p', '127.0.0.1:' + str(port)],
                    stdout=subprocess.DEVNULL, stderr=errors)
                try:
                    for _ in range(50):
                        if process.poll() is not None:
                            errors.seek(0)
                            self.fail(errors.read().decode(errors='replace'))
                        try:
                            with socket.create_connection(('127.0.0.1', port), timeout=.1):
                                break
                        except OSError:
                            time.sleep(.1)
                    url = 'http://127.0.0.1:%d/cgi-bin/one-kvm-upload' % port
                    for content_type, size in (('application/x-xz', 2100000),
                                               ('application/octet-stream', (260 + 1024) * 4096)):
                        payload = b'R' * size
                        request = Request(url, data=payload, headers={'Content-Type': content_type,
                                          'Authorization': 'Bearer ' + 'a' * 32})
                        with urlopen(request, timeout=30) as response:
                            self.assertEqual(json.load(response), {'phase': 'checking'})
                        self.assertEqual((base / 'shared/upload.img').read_bytes(), payload)
                    request = Request(url, data=b'no session', headers={'Content-Type': 'application/x-xz'})
                    with urlopen(request, timeout=10) as response:
                        self.assertIn('请先登录', json.load(response)['error'])
                finally:
                    process.terminate()
                    try:
                        process.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait()


if __name__ == '__main__':
    unittest.main()
