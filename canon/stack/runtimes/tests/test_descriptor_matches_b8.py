"""The descriptors reproduce, value for value, the runtime pins B8 (canon/4.37.16, 5f06e3767) hard-coded.

iOS-version-as-data slice 1 moved these literals out of the code: frostline_setup.BUILDS / DEFAULT_KEY,
base_layer.FULL_MANIFEST, additions.{FULL_RECEIPT, FULL_MANIFEST, SHA256, SIZE, TRAMPOLINES_RECEIPT},
resource_view/textinputui.{FULL_MANIFEST, FULL_RECEIPT}. The literals below are copied from B8 (and, for 24B8117, from
lab 3's drafts #1232 and #1220, which this supersedes). Each consumer is loaded the way it loads in a checkout and must
produce exactly these values: if a descriptor or a consumer drifts, this fails.
"""
import importlib.util
import sys
import unittest
from pathlib import Path

RUNTIMES = Path(__file__).resolve().parents[1]
REPO = RUNTIMES.parents[2]
INPUTS = REPO / 'runtime/ui-runtime-inputs'

B8_ROW_23F77 = {   # canon/stack/tools/frostline_setup.py BUILDS['ios-26.5-23F77-arm64'] at 5f06e3767
    'platform': 'iOS', 'version': '26.5', 'build': '23F77', 'arch': 'arm64',
    'dvt_identifier': 'com.apple.dmg.iPhoneSimulatorSDK26_5_arm64',
    'asset_type': 'com.apple.MobileAsset.iOSSimulatorRuntime',
    'asset_audience': '02d8e57e-dd1c-4090-aa50-b4ed2aef0062',
    'archive_bytes': 8522825728,
    'archive_sha256': 'a0872c9d79380c56f1b3a6397bd15a59d8a50534ac67727d979e56a94e8f840b',
    'dmg_member': 'AssetData/Restore/094-56039-099.dmg',
    'dmg_bytes': 8494282293,
    'volume_runtime_root': 'Library/Developer/CoreSimulator/Profiles/Runtimes/iOS 26.5.simruntime/Contents/Resources/RuntimeRoot',
    'manifest': 'manifests/ios-26.5-23F77-arm64.manifest.jsonl.xz',
    'manifest_sha256': '0bd90aa92eb39b568660ac9878b064740f8d26c52a7b67590e4e3a811880bcb9',
    'manifest_prefix': 'Contents/Resources/RuntimeRoot/',
    'runtime_bytes': 16907322654,
    'mach_o_cpu': 0x0100000c,
    'apfs_layout': 'layouts/ios-26.5-23F77-arm64.apfs-layout.xz',
    'apfs_layout_sha256': '5e5832953adda7054b9698f93c57198065f38e9842f9cffa74fdf4cf3dffde3e',
}
ROW_24B8117 = {    # draft #1232 (lab 3 v190) frostline_setup.py BUILDS['ios-27.2-24B8117-arm64']
    'platform': 'iOS', 'version': '27.2', 'build': '24B8117', 'arch': 'arm64',
    'dvt_identifier': 'com.apple.dmg.iPhoneSimulatorSDK27_2_arm64',
    'asset_type': 'com.apple.MobileAsset.iOSSimulatorRuntime',
    'asset_audience': '02d8e57e-dd1c-4090-aa50-b4ed2aef0062',
    'archive_bytes': 8321499136,
    'archive_sha256': 'cf0271763d4ff4f1b3ed4623c0e74dae4d522b716e0e949bfbd4d7a9e6c9ff80',
    'dmg_member': 'AssetData/Restore/141-80522-035.dmg',
    'dmg_bytes': 8315434484,
    'volume_runtime_root': 'Library/Developer/CoreSimulator/Profiles/Runtimes/iOS 27.2.simruntime/Contents/Resources/RuntimeRoot',
    'manifest': 'manifests/ios-27.2-24B8117-arm64.manifest.jsonl.xz',
    'manifest_sha256': '5bbe7e0fa294f72ad1d481224863bfefdcc026c710c5d5bc6eb7e8cd94af9eee',
    'manifest_prefix': 'Contents/Resources/RuntimeRoot/',
    'runtime_bytes': 17855151104,
    'mach_o_cpu': 0x0100000c,
}
B8_FULL_MANIFEST = '0bd90aa92eb39b568660ac9878b064740f8d26c52a7b67590e4e3a811880bcb9'
B8_FULL_RECEIPT = 'a33d16727f7a2c041e16f80b71f6e6cebc4de5ac88ba9b33536d172daa62b231'
B8_TRAMPOLINES = ('a215d8697e03efe24c181f63e3dc05beb408e8c4869e13dad91a11d8fe3dbf92', 68256)
B8_TRAMPOLINES_RECEIPT = 'b91e067fa43cf491c3b13a2524e0675d7a3fb52d4820a910bc7db065e4cbee4d'
PINS_24B8117 = {   # draft #1220 (lab 3 v189) additions.RUNTIME_PINS['24B8117']
    'runtime_version': '27.2', 'source_full_receipt_sha256': None,
    'source_full_manifest_sha256': '5bbe7e0fa294f72ad1d481224863bfefdcc026c710c5d5bc6eb7e8cd94af9eee',
    'trampolines_receipt_sha256': None,
    'sha256': '12da24de1e85cfe0f8661bf76c36424fa7de9d32c64f619fd641982c7e3b3ccb', 'size': 67968,
}


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


class SetupRows(unittest.TestCase):
    def setUp(self):
        sys.argv = ['frostline_setup']
        self.S = load('frostline_setup_b8', REPO / 'canon/stack/tools/frostline_setup.py')

    def test_23f77_row_is_the_b8_row(self):
        self.assertEqual(self.S.BUILDS['ios-26.5-23F77-arm64'], dict(   # plus the import-only kit's pins (DESIGN-import-only)
            B8_ROW_23F77, download=True, inventory_sha256='52e92045ef146200c70ea45ae2088be8a79add12fe9b2cf395623db6914b3371',
            runtime_tools_sha256='16c931504144076e02696d41664ae8aceabf10d0a41e5e47fefc45739bff97e3'))
        self.assertEqual(self.S.DEFAULT_KEY, 'ios-26.5-23F77-arm64')
        self.assertEqual(next(iter(self.S.BUILDS)), 'ios-26.5-23F77-arm64')   # default first, as B8's single row

    def test_24b8117_row_is_the_1232_row(self):
        self.assertEqual(self.S.BUILDS['ios-27.2-24B8117-arm64'], dict(
            ROW_24B8117, download=True, inventory_sha256='6d70612dc5a6e77aeb3394998678a958ed957736899a09d6b78119a7630db7d9', runtime_tools_sha256=None,
            own_cache={'directory': 'System/Library/Caches/com.apple.dyld', 'stem': 'dyld_sim_shared_cache_arm64',
                       'uuid': 'c54ad6fa9ff23edb9c8a53a82682d342'}))
        self.assertEqual(self.S.build_for('24B8117', 'arm64')[0], 'ios-27.2-24B8117-arm64')

    def test_only_complete_runtimes_are_offered(self):
        self.assertEqual(self.S.OFFERED, frozenset({'ios-26.5-23F77-arm64'}))


class InputPins(unittest.TestCase):
    def test_base_layer(self):
        m = load('base_layer_b8', INPUTS / 'base_layer.py')
        self.assertEqual(m.FULL_MANIFEST, B8_FULL_MANIFEST)
        self.assertEqual(m.MANIFESTS['23F77'], ('26.5', B8_FULL_MANIFEST))
        self.assertEqual(m.MANIFESTS['24B8117'], ('27.2', PINS_24B8117['source_full_manifest_sha256']))
        self.assertEqual(m.checks_text('23F77'),
                         'every entry is in the pinned 23F77 manifest with the same type; files match its size and sha256; '
                         'symlinks match its target text; parents present; tree made read-only before the stat digest')
        self.assertRegex(m.pins_digest('23F77'), r'^[0-9a-f]{64}$')

    def test_additions(self):
        m = load('additions_b8', INPUTS / 'additions.py')
        self.assertEqual((m.FULL_RECEIPT, m.FULL_MANIFEST, m.TRAMPOLINES_RECEIPT),
                         (B8_FULL_RECEIPT, B8_FULL_MANIFEST, B8_TRAMPOLINES_RECEIPT))
        self.assertEqual((m.SHA256, m.SIZE), B8_TRAMPOLINES)
        self.assertEqual(m.RELATIVE, 'usr/lib/libobjc-trampolines.dylib')
        self.assertEqual(m.RUNTIME_PINS['24B8117'], PINS_24B8117)

    def test_resource_view_and_textinputui(self):
        for name in ('resource_view', 'textinputui'):
            m = load(name + '_b8', INPUTS / (name + '.py'))
            pins = m._pinned_runtime({'runtime_version': '26.5', 'runtime_build': '23F77'})
            self.assertEqual((pins['source_full_manifest_sha256'], pins['source_full_receipt_sha256']),
                             (B8_FULL_MANIFEST, B8_FULL_RECEIPT), name)
            self.assertFalse(m._pinned_runtime({'runtime_version': '27.2', 'runtime_build': '23F77'}))
            self.assertFalse(m._pinned_runtime({'runtime_version': '26.5', 'runtime_build': '99Z99'}))


if __name__ == '__main__':
    unittest.main()
