"""Prevent empty or partial application builds when feature names change."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'make-openwrt/scripts'))
from application_features import FUNCTIONAL_FEATURES, select_features


class ApplicationFeaturesTests(unittest.TestCase):
    def test_all_functional_features_selected_without_rockchip_backend(self):
        manifest = {'features': {name: [] for name in (*FUNCTIONAL_FEATURES, 'default', 'rkmpp')}}
        self.assertEqual(select_features(manifest), list(FUNCTIONAL_FEATURES))
        self.assertIn('terminal', select_features(manifest))
        self.assertNotIn('rkmpp', select_features(manifest))

    def test_partial_current_schema_is_rejected(self):
        with self.assertRaisesRegex(ValueError, 'required features'):
            select_features({'features': {'terminal': [], 'desktop': []}})

    def test_unknown_schema_cannot_silently_disable_everything(self):
        with self.assertRaisesRegex(ValueError, 'empty feature build'):
            select_features({'features': {'default': []}})

    def test_legacy_application_features_remain_supported(self):
        self.assertEqual(select_features({'features': {'desktop': [], 'openwrt-system': []}}),
                         ['desktop', 'openwrt-system'])
