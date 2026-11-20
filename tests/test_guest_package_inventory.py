"""Read the actual guest package inventory across pinned OpenWrt APK layouts."""
import subprocess
import unittest
from unittest.mock import patch
import verify_image


class GuestPackageInventoryTests(unittest.TestCase):
    def test_both_executable_locations_and_snapshot_query_options(self):
        for executable in ('/usr/bin/apk', '/sbin/apk'):
            for option in ('--installed', '--from'):
                with self.subTest(executable=executable, option=option):
                    def guest(root, qemu, command, *args):
                        if command != executable or option not in args:
                            raise subprocess.CalledProcessError(1, command)
                        return '[{"name":"one-kvm"},{"name":"libc"}]'
                    with patch.object(verify_image, 'guest_run', side_effect=guest):
                        self.assertEqual(verify_image.installed_packages('/guest', 'qemu'), {'one-kvm', 'libc'})

    def test_empty_inventory_does_not_pass_for_an_empty_software_selection(self):
        with patch.object(verify_image, 'guest_run', return_value='[]'):
            with self.assertRaisesRegex(ValueError, 'inventory'):
                verify_image.installed_packages('/guest', 'qemu')
