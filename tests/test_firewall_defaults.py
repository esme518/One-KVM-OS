"""Factory firewall default policy for traffic not matched by any zone."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'make-openwrt/openwrt-files/common-files/etc/uci-defaults/88-one-kvm-firewall'


class FirewallDefaultsTest(unittest.TestCase):
    """Exercise the default policy change without touching UCI."""

    def run_script(self, configured, firewall_present=True):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            log = root / 'calls'
            mock = root / 'uci'
            mock.write_text(f'''#!/bin/sh
printf '%s\\n' "$*" >> "$UCI_TEST_LOG"
while [ "$1" = -q ] || [ "$1" = -X ]; do shift; done
if [ "$1" = get ]; then
  case "$2" in
    one-kvm-os.main.firewall_defaults_configured) echo "$UCI_TEST_FIREWALL_CONFIGURED" ;;
    firewall.@defaults\\[[0-9]\\]) [ "{int(firewall_present)}" = 1 ] && echo defaults ;;
    *) exit 1 ;;
  esac
fi
''')
            mock.chmod(0o755)
            env = dict(os.environ, PATH=f"{root}:{os.environ['PATH']}",
                       UCI_TEST_LOG=str(log), UCI_TEST_FIREWALL_CONFIGURED=configured)
            result = subprocess.run(['sh', str(SCRIPT)], env=env,
                                    capture_output=True, text=True)
            return result, log.read_text().splitlines()

    def test_factory_accepts_inbound_and_outbound(self):
        result, calls = self.run_script('')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(calls, [
            '-q get one-kvm-os.main.firewall_defaults_configured',
            '-q get firewall.@defaults[0]',
            'set firewall.@defaults[0].input=ACCEPT',
            'set firewall.@defaults[0].output=ACCEPT',
            'commit firewall',
            'set one-kvm-os.main.firewall_defaults_configured=1',
            'commit one-kvm-os',
        ])

    def test_restored_configuration_is_not_reapplied(self):
        result, calls = self.run_script('1')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(calls, ['-q get one-kvm-os.main.firewall_defaults_configured'])

    def test_missing_firewall_waits_for_next_boot(self):
        result, calls = self.run_script('', firewall_present=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(calls, ['-q get one-kvm-os.main.firewall_defaults_configured',
                                 '-q get firewall.@defaults[0]'])


if __name__ == '__main__':
    unittest.main()
