"""Exercise the actual S805 board patch against the pinned ophub shell script."""
import hashlib
import importlib.util
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'make-openwrt/scripts'))
from original_resources import source_file
SOURCE = Path(os.environ.get('ONE_KVM_OPHUB_SOURCES', str(ROOT / 'work/onecloud-pack-test/sources')))
relative = 'luci_amlogic/luci-app-amlogic/root/usr/sbin/openwrt-install-amlogic'
UPSTREAM = SOURCE/relative if os.environ.get('ONE_KVM_OPHUB_SOURCES') else source_file(SOURCE.parent, relative)
spec = importlib.util.spec_from_file_location('ophub_storage_test', ROOT / 'make-openwrt/scripts/prepare-ophub-storage.py')
STORAGE = importlib.util.module_from_spec(spec)
spec.loader.exec_module(STORAGE)


@unittest.skipUnless(UPSTREAM.is_file(), 'requires the bundled original ophub installer')
class OneCloudInstallerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        raw = UPSTREAM.read_bytes()
        assert hashlib.sha256(raw).hexdigest() == STORAGE.INPUTS['openwrt-install-amlogic'][1]
        cls.adapted = STORAGE.adapt_emmc(raw.decode(), 'onecloud')

    def test_layout_uses_the_s805_branch(self):
        code = self.adapted[self.adapted.index('ROOT1="1024"'):self.adapted.index('DST_TOTAL_MB=')]
        result = subprocess.check_output(['bash', '-c',
            'uuidgen() { echo 12345678-1234-1234-1234-123456789abc; }; '
            'blkid() { echo 87654321-02; }; AMLOGIC_SOC=s805; boxtype=805; root_devname=mmcblk0p2;\n'
            + code + '\nprintf "%s %s %s %s %s %s %s" "$BLANK1" "$BOOT" "$BLANK2" "$ROOT1" "$ROOT2" "$BOOT_PARTITION_TYPE" "$DISK_ID_COMMANDS"'], text=True)
        self.assertTrue(result.startswith('16 256 0 1024 1024 e '), result)
        self.assertIn('0x12345678', result)

    def test_preparation_records_upstream_and_patch_hashes(self):
        with tempfile.TemporaryDirectory() as directory:
            result = STORAGE.prepare(SOURCE.parent, Path(directory), 'onecloud')
            record = result['openwrt-install-amlogic']
            self.assertEqual(record['source_sha256'], STORAGE.INPUTS['openwrt-install-amlogic'][1])
            self.assertEqual(record['board_patch_sha256'], hashlib.sha256(STORAGE.S805_PATCH.read_bytes()).hexdigest())
            self.assertEqual((Path(directory) / 'usr/sbin/openwrt-install-amlogic').read_text(), self.adapted)
            subprocess.run(['bash', '-n'], input=self.adapted, text=True, check=True)
