"""LuCI upgrade page behavior plus factory and web uci-defaults profiles."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
OVERLAY = ROOT / 'make-openwrt/openwrt-files/common-files'
FACTORY_SCRIPT = OVERLAY / 'etc/uci-defaults/90-one-kvm-os'


class LuCIProfile(unittest.TestCase):
    def test_upload_sends_raw_file_body_and_checks_shared_capacity(self):
        script = OVERLAY / 'www/luci-static/resources/view/one-kvm/upgrade.js'
        code = r'''
const assert = require('assert');
const source = require('fs').readFileSync(process.argv[1], 'utf8');
const calls = [], notifications = [];
let uploadReply = {phase: 'checking'}, prepareFails = false, expectedFile;
const ui = {showModal() {}, hideModal() {}, addNotification(_, node) { notifications.push(node.text); }};
const fs = {exec: async (_, args) => {
  calls.push(args);
  if (prepareFails) return {code: 1, stdout: JSON.stringify({error: '共享分区空间不足'})};
  return {code: 0, stdout: JSON.stringify(args[0] === 'prepare'
    ? {path: '/mnt/shared/firmware/upload.img'} : {phase: 'checking'})};
}};
const request = {post: async (url, body, options) => {
  calls.push('upload');
  assert.equal(url, '/cgi-bin/one-kvm-upload');
  assert.equal(typeof body, 'function');
  assert.strictEqual(body(), expectedFile);
  assert.equal(options.headers['Content-Type'], expectedFile.name.endsWith('.xz') ? 'application/x-xz' : 'application/octet-stream');
  assert.equal(options.headers['Authorization'], 'Bearer fixture-session');
  options.progress({loaded: 2, total: 4});
  return {json: () => uploadReply};
}};
const page = new Function('view', 'fs', 'ui', 'request', 'rpc', 'L', 'E', source)(
  {extend: x => x}, fs, ui, request, {getSessionID: () => 'fixture-session'},
  {env: {cgi_base: '/cgi-bin'}, bind: (fn, ctx) => fn.bind(ctx)},
  (_, attrs, text) => ({...attrs, text}));
page.state = {phase: 'idle'};
page.showState = state => { page.state = state; };
(async () => {
  await page.uploadFile({name: 'firmware.zip', size: 10});
  assert.deepEqual(calls, []);
  assert.match(notifications.pop(), /请选择/);
  for (const [name, format] of [['firmware.img.xz', 'img.xz'], ['firmware.img', 'img']]) {
    expectedFile = new (require('buffer').File)(['fixture'], name);
    calls.length = 0;
    await page.uploadFile(expectedFile);
    assert.deepEqual(calls, [['prepare', '7', format], 'upload']);
    assert.equal(page.state.phase, 'checking');
    assert.equal(page.uploading, false);
  }
  calls.length = 0;
  uploadReply = {error: 'Upload failed'};
  await page.uploadFile(expectedFile);
  assert.deepEqual(calls, [['prepare', '7', 'img'], 'upload']);
  assert.equal(notifications.pop(), 'Upload failed');
  calls.length = 0;
  prepareFails = true;
  await page.uploadFile(expectedFile);
  assert.deepEqual(calls, [['prepare', '7', 'img']]);
  assert.match(notifications.pop(), /共享分区空间不足/);
  assert.equal(page.uploading, false);
})().catch(e => { console.error(e); process.exit(1); });
'''
        subprocess.run(['node', '-e', code, str(script)], check=True)

    def test_upgrade_progress_tracks_unpacking_and_resets_between_phases(self):
        script = OVERLAY / 'www/luci-static/resources/view/one-kvm/upgrade.js'
        code = r'''
const assert = require('assert');
const source = require('fs').readFileSync(process.argv[1], 'utf8');
const page = new Function('view', 'L', source)({extend: x => x}, {hasViewPermission: () => true});
for (const key of ['status', 'upload', 'download', 'check', 'source', 'details', 'keep', 'versions']) page[key] = {};
page.info = {online_configured: true};
page.progress = {setAttribute(k, v) { this[k] = v; }, removeAttribute(k) { delete this[k]; }};
page.showState({phase: 'unpacking', completed_bytes: 1048576, total_bytes: 2097152, bytes_per_second: 524288});
assert.equal(page.progress.hidden, false);
assert.equal(page.progress.value, 1048576);
assert.equal(page.progress.max, 2097152);
assert.match(page.status.textContent, /50%.*1.0 \/ 2.0 MiB.*0.5 MiB\/s/);
assert.equal(page.upload.disabled, true);
assert.equal(page.keep.disabled, true);
page.showState({phase: 'checking'});
assert.equal(page.progress.hidden, false);
assert.equal('value' in page.progress, false);
assert.ok(!page.status.textContent.includes('%'));
page.showState({phase: 'downloading', downloaded_bytes: 10, total_bytes: 100});
assert.equal(page.progress.value, 10);
assert.match(page.status.textContent, /10%/);
page.showState({phase: 'hashing', completed_bytes: 20, total_bytes: 100});
assert.equal(page.progress.value, 20);
page.showState({phase: 'failed', error: 'bad image'});
assert.equal(page.progress.hidden, true);
assert.equal(page.upload.disabled, false);
assert.ok(!page.status.textContent.includes('NaN'));
'''
        subprocess.run(['node', '-e', code, str(script)], check=True)

    def test_failed_upgrade_status_displays_but_command_errors_reject(self):
        script = OVERLAY / 'www/luci-static/resources/view/one-kvm/upgrade.js'
        code = r'''
const source = require('fs').readFileSync(process.argv[1], 'utf8');
const create = new Function('view', 'fs', 'ui', 'poll', source);
async function load(reply) {
  return create({extend: x => x}, {exec: async () => reply}, {}, {}).load();
}
(async () => {
  const [state] = await load({code: 0, stdout: JSON.stringify({phase: 'failed', error: 'bad image'})});
  if (state.phase !== 'failed' || state.error !== 'bad image') throw new Error('Failed state lost');
  for (const reply of [{code: 1, stdout: JSON.stringify({error: 'device mismatch'})},
                       {code: 0, stdout: JSON.stringify({error: 'command failure'})}]) {
    let rejected = false;
    try { await load(reply); } catch (e) { rejected = true; }
    if (!rejected) throw new Error('Command error was accepted');
  }
})().catch(e => { console.error(e); process.exit(1); });
'''
        subprocess.run(['node', '-e', code, str(script)], check=True)

    def test_web_setup_retains_network_and_sets_luci_route(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            uci = base / 'uci'
            log = base / 'calls'
            uci.write_text('#!/bin/sh\nprintf "%s\\n" "$*" >> "$UCI_TEST_LOG"\nexit 0\n')
            uci.chmod(0o755)
            subprocess.run(['sh', str(OVERLAY / 'etc/uci-defaults/95-one-kvm-web')], check=True,
                           env=dict(os.environ, PATH=str(base) + ':' + os.environ['PATH'], UCI_TEST_LOG=str(log)))
            calls = log.read_text()
            self.assertIn('set uhttpd.main.home=/www', calls)
            self.assertIn('set luci.main.mediaurlbase=/luci-static/argon', calls)
            self.assertIn('set uhttpd.main.script_timeout=600', calls)
            self.assertNotIn('commit network', calls)
            self.assertNotIn('add_list uhttpd.main.listen_http=', calls)
            self.assertNotIn('delete uhttpd.main.listen_http', calls)
            self.assertIn('set uhttpd.main.network_timeout=600', calls)

    def test_upgrade_acl_has_fixed_upload_path(self):
        acl = json.loads((OVERLAY / 'usr/share/rpcd/acl.d/one-kvm-upgrade.json').read_text())['one-kvm-upgrade']
        self.assertEqual(set(acl['write']['file']), {'/usr/libexec/one-kvm-upgrade', '/mnt/shared/firmware/upload.img'})


class FactoryProfileTest(unittest.TestCase):
    """Exercise factory settings and the persisted OTA guard without touching UCI."""

    def run_profile(self, provisioned):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            log = root / "calls"
            mock = root / "uci"
            mock.write_text('''#!/bin/sh
printf '%s\\n' "$*" >> "$UCI_TEST_LOG"
while [ "$1" = -q ] || [ "$1" = -X ]; do shift; done
if [ "$1" = show ] && [ "$2" = network ]; then
  echo "network.cfg0.name='br-lan'"
  echo "network.cfg1.name='eth0'"
fi
if [ "$1" = get ]; then
  case "$2" in
    one-kvm-os.main.network_provisioned) echo "$UCI_TEST_PROVISIONED" ;;
    one-kvm-os.main.uplink) echo lo ;;
    one-kvm-os.main.luci_http_port) echo 8081 ;;
    one-kvm-os.main.luci_https_port) echo 8444 ;;
    network.lan|dhcp.lan|uhttpd.main) echo section ;;
    *) exit 1 ;;
  esac
fi
''')
            mock.chmod(0o755)
            env = dict(os.environ, PATH=f"{root}:{os.environ['PATH']}",
                       UCI_TEST_LOG=str(log), UCI_TEST_PROVISIONED=provisioned)
            result = subprocess.run(["sh", str(FACTORY_SCRIPT)], env=env,
                                    capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            return log.read_text().splitlines()

    def test_factory_sets_static_lan_dhcp_server_and_separate_ui_ports(self):
        calls = self.run_profile("0")
        self.assertIn("set network.lan.proto=static", calls)
        self.assertIn("set network.lan.ipaddr=192.168.114.1", calls)
        self.assertIn("set network.lan.netmask=255.255.255.0", calls)
        self.assertIn("-q delete network.cfg0", calls)
        self.assertNotIn("-q delete network.cfg1", calls)
        self.assertIn("-q delete dhcp.lan.ignore", calls)
        self.assertNotIn("set dhcp.lan.ignore=1", calls)
        self.assertIn("set dhcp.lan.limit=2", calls)
        self.assertIn("set dhcp.lan.leasetime=10m", calls)
        self.assertIn("add_list dhcp.lan.dhcp_option=3", calls)
        self.assertIn("add_list dhcp.lan.dhcp_option=6", calls)
        self.assertIn("set dhcp.@dnsmasq[0].authoritative=0", calls)
        self.assertIn("set dhcp.lan.ra=disabled", calls)
        self.assertIn("set dhcp.lan.dhcpv6=disabled", calls)
        self.assertIn("add_list uhttpd.main.listen_http=0.0.0.0:8081", calls)
        self.assertIn("add_list uhttpd.main.listen_https=0.0.0.0:8444", calls)
        self.assertIn("set uhttpd.main.home=/www", calls)
        self.assertEqual(calls[-1], "commit one-kvm-os")

    def test_restored_configuration_is_not_reprovisioned(self):
        self.assertEqual(self.run_profile("1"),
                         ["-q get one-kvm-os.main.network_provisioned"])


if __name__ == '__main__':
    unittest.main()
