"""Real mkfs fixtures for the legacy OneCloud FAT root-directory regression."""
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from verify_image import onecloud_boot_geometry


@unittest.skipUnless(shutil.which('mkfs.vfat'), 'requires dosfstools')
class OneCloudBootFilesystemTests(unittest.TestCase):
    def test_legacy_fat16_geometry_is_accepted(self):
        with tempfile.TemporaryDirectory() as directory:
            image = Path(directory) / 'boot.img'
            with image.open('wb') as stream:
                stream.truncate(256 * 1024 * 1024)
            subprocess.run(['mkfs.vfat', '-F', '16', '-s', '8', str(image)],
                           check=True, stdout=subprocess.DEVNULL)
            geometry = onecloud_boot_geometry(image, 0)
            self.assertEqual(geometry['root_entries'], 512)
            self.assertGreater(geometry['data_clusters'], 60000)

    def test_fat32_is_rejected_even_with_four_kib_clusters(self):
        with tempfile.TemporaryDirectory() as directory:
            image = Path(directory) / 'boot.img'
            with image.open('wb') as stream:
                stream.truncate(512 * 1024 * 1024)
            subprocess.run(['mkfs.vfat', '-F', '32', '-s', '8', str(image)],
                           check=True, stdout=subprocess.DEVNULL)
            with self.assertRaisesRegex(ValueError, 'fixed FAT16 root'):
                onecloud_boot_geometry(image, 0)

    def test_previous_fat32_small_clusters_are_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            image = Path(directory) / 'boot.img'
            with image.open('wb') as stream:
                stream.truncate(256 * 1024 * 1024)
            subprocess.run(['mkfs.vfat', '-F', '32', '-s', '1', str(image)],
                           check=True, stdout=subprocess.DEVNULL)
            with self.assertRaisesRegex(ValueError, '4 KiB clusters'):
                onecloud_boot_geometry(image, 0)
