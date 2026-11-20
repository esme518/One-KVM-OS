"""Version-provider boundaries for native musl ELF validation."""
import importlib.util
from pathlib import Path
import unittest

spec = importlib.util.spec_from_file_location(
    'validate_prebuilt', Path(__file__).resolve().parents[1] / 'validate-prebuilt.py')
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class VersionProviders(unittest.TestCase):
    def test_musl_libgcc_legacy_and_cxx_versions_are_accepted(self):
        module.validate_glibc_versions('''
Version needs section '.gnu.version_r' contains 2 entries:
  000000: Version: 1 File: libgcc_s.so.1 Cnt: 2
  0x0010: Name: GLIBC_2.0 Flags: none Version: 5
  0x0020: Name: GCC_3.0 Flags: none Version: 6
  0x0030: Version: 1 File: libstdc++.so.6 Cnt: 1
  0x0040: Name: GLIBCXX_3.4.21 Flags: none Version: 7
''')

    def test_same_legacy_tag_from_glibc_is_rejected(self):
        with self.assertRaisesRegex(ValueError, 'glibc symbol versions'):
            module.validate_glibc_versions(
                'Version: 1 File: libc.so.6 Cnt: 1\nName: GLIBC_2.0 Flags: none')

    def test_other_glibc_tag_from_libgcc_is_rejected(self):
        with self.assertRaises(ValueError):
            module.validate_glibc_versions(
                'Version: 1 File: libgcc_s.so.1 Cnt: 1\nName: GLIBC_2.34 Flags: none')

    def test_allowed_libgcc_does_not_mask_a_libc_import(self):
        with self.assertRaises(ValueError):
            module.validate_glibc_versions('''
Version: 1 File: libgcc_s.so.1 Cnt: 1
Name: GLIBC_2.0 Flags: none
Version: 1 File: libc.so.6 Cnt: 1
Name: GLIBC_2.0 Flags: none
''')

    def test_unrecognized_version_output_is_rejected(self):
        with self.assertRaises(ValueError):
            module.validate_glibc_versions('  014: 5 (GLIBC_2.0)')


if __name__ == '__main__':
    unittest.main()
