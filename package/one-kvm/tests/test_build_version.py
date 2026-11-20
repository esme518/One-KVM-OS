"""Build provenance must use the selected application's real Cargo version."""
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[3]


@unittest.skipUnless(shutil.which('readelf'), 'requires readelf')
class BuildVersionTests(unittest.TestCase):
    def test_manifest_and_openwrt_config_follow_selected_source(self):
        script = (ROOT / 'package/one-kvm/build-openwrt.sh').read_text()
        code = re.search(r'python3 - "\$binary"[^\n]* <<\'PY\'\n(.*?)\nPY', script, re.S).group(1)
        for version in ('0.2.8', '0.2.9'):
            with self.subTest(version=version), tempfile.TemporaryDirectory() as directory:
                work = Path(directory)
                app = work / 'app'; app.mkdir()
                (app / 'Cargo.toml').write_text(f'[package]\nname = "one-kvm"\nversion = "{version}"\n')
                (app / '.one-kvm-os-source.json').write_text(json.dumps({
                    'source_commit': 'a'*40, 'source_manifest_sha256': 'b'*64, 'source_sha256': 'c'*64}))
                native = work / 'native.json'; native.write_text('{}')
                (work / '.config').write_text('CONFIG_ONE_KVM_APPLICATION_VERSION="old"\n')
                manifest = work / 'manifest.json'
                subprocess.run([sys.executable, '-c', code, '/bin/true', str(manifest), 'readelf',
                                str(app), '+libc', str(native), 'desktop', 'x86_64', ''], cwd=work, check=True)
                self.assertEqual(json.loads(manifest.read_text())['version'], version)
                self.assertIn(f'CONFIG_ONE_KVM_APPLICATION_VERSION="{version}"', (work / '.config').read_text())
                self.assertNotIn('="old"', (work / '.config').read_text())
