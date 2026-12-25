"""The runtime descriptor is the single source of the runtime's identity.

``frostline_setup.BUILDS`` is generated from it; test_descriptor_matches_b8.py holds the B8 literal values. These
tests pin it to ``core.json:runtime_base`` and ``setup/images.json`` and prove the validator rejects each class of
broken descriptor.
"""
import copy
import json
import sys
import tempfile
import unittest
from pathlib import Path

RUNTIMES = Path(__file__).resolve().parents[1]
REPO = RUNTIMES.parents[2]
sys.path.insert(0, str(RUNTIMES))
sys.path.insert(0, str(REPO / 'canon/stack/tools'))

import runtime_descriptor as RD   # noqa: E402
import frostline_setup as FS      # noqa: E402

KEY = 'ios-26.5-23F77'
LEGACY_KEY = 'ios-26.5-23F77-arm64'


def shipped() -> dict:
    return RD.load_descriptor(KEY)


class DescriptorMatchesLegacyPins(unittest.TestCase):
    def test_every_field_setup_pins_is_the_same_value(self):
        d = shipped()
        row = FS.BUILDS[LEGACY_KEY]
        rt = d['runtime']
        for field in ('platform', 'version', 'build', 'arch', 'dvt_identifier', 'asset_type',
                      'asset_audience', 'volume_runtime_root', 'runtime_bytes', 'mach_o_cpu'):
            self.assertEqual(rt[field], row[field], field)
        self.assertEqual(rt['archive']['bytes'], row['archive_bytes'])
        self.assertEqual(rt['archive']['sha256'], row['archive_sha256'])
        self.assertEqual(rt['archive']['dmg_member'], row['dmg_member'])
        self.assertEqual(rt['archive']['dmg_bytes'], row['dmg_bytes'])
        self.assertEqual(rt['manifest']['path'], row['manifest'])
        self.assertEqual(rt['manifest']['sha256'], row['manifest_sha256'])
        self.assertEqual(rt['manifest']['prefix'], row['manifest_prefix'])
        self.assertEqual(rt['apfs_layout']['path'], row['apfs_layout'])
        self.assertEqual(rt['apfs_layout']['sha256'], row['apfs_layout_sha256'])
        self.assertEqual(d['runtime']['cache_key'], LEGACY_KEY)
        self.assertEqual(FS.DEFAULT_KEY, LEGACY_KEY)
        self.assertEqual(RD.load_descriptor(LEGACY_KEY)['key'], KEY)   # setup-key alias

    def test_core_recipe_and_image_pin(self):
        d = shipped()
        core = json.loads((REPO / 'canon/stack/core.json').read_text())
        rb = core['runtime_base']
        self.assertEqual(d['runtime']['version'], rb['runtime_version'])
        self.assertEqual(d['runtime']['build'], rb['runtime_build'])
        self.assertEqual(d['runtime']['runtime_bytes'], rb['bytes'])
        self.assertEqual(d['runtime']['manifest']['sha256'], rb['manifest_sha256'])
        images = json.loads((REPO / 'canon/stack/setup/images.json').read_text())
        self.assertEqual(d['runtime']['image']['sha256'], images['images'][LEGACY_KEY]['sha256'])
        self.assertEqual(d['runtime']['image']['bytes'], images['images'][LEGACY_KEY]['bytes'])

    def test_runtime_build_is_not_the_sdk_build(self):
        # MEASURED: runtime 23F77 ships SDK 23F81a (runtime/arm-ca-fixture/source_config.py:32)
        sdk = shipped()['runtime']['sdk']
        self.assertEqual(sdk['version'], '26.5')
        self.assertEqual(sdk['build'], '23F81a')
        self.assertNotEqual(sdk['build'], shipped()['runtime']['build'])

    def test_runtime_values_are_flat_and_legacy_named(self):
        v = RD.runtime_values(KEY)
        self.assertEqual((v['version'], v['build'], v['arch']), ('26.5', '23F77', 'arm64'))
        self.assertEqual(v['cache_key'], LEGACY_KEY)
        self.assertFalse(v['fallback'])
        self.assertEqual(v['sdk_build'], '23F81a')
        self.assertTrue(v['volume_runtime_root'].startswith('Library/Developer/CoreSimulator/'))
        self.assertFalse(v['volume_runtime_root'].startswith('/'))


class AnchorRegistry(unittest.TestCase):
    def test_ids_are_unique_and_kinds_are_known(self):
        anchors = shipped()['patch_anchors']
        self.assertGreaterEqual(len(anchors), 10)
        ids = [a['id'] for a in anchors]
        self.assertEqual(len(ids), len(set(ids)))
        for a in anchors:
            self.assertIn(a['kind'], RD.ALLOWED_ANCHOR_KINDS, a['id'])
            self.assertTrue(a['library'], a['id'])
            self.assertTrue(a['symbol'], a['id'])

    def test_every_pattern_is_whole_words_and_every_hint_agrees(self):
        for a in shipped()['patch_anchors']:
            if 'pattern_hex' in a:
                words = a['pattern_hex'].split()
                self.assertGreaterEqual(len(words), 4, a['id'])
                for w in words:
                    self.assertLessEqual(int(w, 16), 0xffffffff, a['id'])
            if 'offset_hint' in a:
                self.assertEqual(a['offset_hint'], int(a['offset_hint_hex'], 16), a['id'])
            if 'symbol_offset' in a:
                self.assertEqual(a.get('site_position'), 'interior', a['id'])
                self.assertEqual(a['symbol_offset'], int(a['symbol_offset_hex'], 16), a['id'])

    def test_corefoundation_interior_anchor_is_explicit(self):
        cf = next(a for a in shipped()['patch_anchors'] if a['id'] == 'corefoundation.runloop.observers')
        self.assertEqual(cf.get('site_position'), 'interior')
        self.assertEqual(cf.get('symbol_offset'), 0x344)
        self.assertEqual(cf.get('symbol_offset_hex'), '0x344')

    def test_every_source_exists_and_still_names_its_hint(self):
        import runtime_anchor_scan as S
        for a in shipped()['patch_anchors']:
            finding = S.check_sources(a)
            self.assertIsNone(finding, finding)

    def test_daemons_are_apple_labels_with_reasons(self):
        daemons = shipped()['daemons']
        for group in ('default_route', 'services_opt_in', 'view_services', 'hosted'):
            labels = [d['service'] for d in daemons[group]]
            self.assertEqual(len(labels), len(set(labels)), group)
            for d in daemons[group]:
                self.assertTrue(d['service'].startswith('com.apple.'), d)
                self.assertTrue(d.get('reason'), d)


class Validation(unittest.TestCase):
    def assertInvalid(self, d, needle):
        problems = RD.validate_descriptor(d)
        self.assertTrue(any(needle in p for p in problems), (needle, problems))

    def test_shipped_descriptor_is_valid(self):
        self.assertEqual(RD.validate_descriptor(shipped()), [])

    def test_rejects_wrong_kind_and_schema(self):
        d = copy.deepcopy(shipped())
        d['kind'] = 'something-else'
        self.assertInvalid(d, 'kind')
        d = copy.deepcopy(shipped())
        d['schema_version'] = 99
        self.assertInvalid(d, 'schema_version')

    def test_rejects_v2_pin_and_capability_mistakes(self):
        d = copy.deepcopy(shipped())
        d['pins']['base_layer']['full_manifest_sha256'] = 'a' * 64
        self.assertInvalid(d, 'pins.base_layer.full_manifest_sha256')
        d = copy.deepcopy(shipped())
        d['pins']['additions']['trampolines']['size'] = 0
        self.assertInvalid(d, 'pins.additions.trampolines.size')
        d = copy.deepcopy(shipped())
        d['capabilities']['scene_regions']['evidence'] = 'looks right'
        self.assertInvalid(d, 'capabilities.scene_regions.evidence')
        d = copy.deepcopy(shipped())
        d['capabilities']['Bad-Name'] = {'value': True, 'evidence': 'MEASURED x', 'probe': {'kind': 'manual'}}
        self.assertInvalid(d, 'capabilities.Bad-Name')
        d = copy.deepcopy(shipped())
        d['status'] = 'complete'
        d['patch_anchors'] = []
        self.assertInvalid(d, 'status')

    def test_feature_flags_are_told_by_build_and_the_default_has_none(self):
        table = RD.feature_flags()
        self.assertNotIn(RD.load_descriptor()['runtime']['build'], table)   # the default runtime's flag files stay its own
        self.assertEqual(table['24B8117'], {'System/Library/FeatureFlags/Domain/UIKit.plist': {
            'kbarbiter_in_inputui': False, 'keyboard_frontboard_scenes': False}})

    def test_rejects_feature_flag_mistakes(self):
        good = {'on': False, 'why': 'MEASURED: no keyboard was seen'}
        for flags, where in (({}, 'feature_flags'), ({'../UIKit': {'one': good}}, 'feature_flags.../UIKit'), ({'UIKit': {}}, 'feature_flags.UIKit'),
                             ({'UIKit': {'one': {'on': 0, 'why': good['why']}}}, 'feature_flags.UIKit.one'),
                             ({'UIKit': {'one': {'on': False, 'why': 'looks right'}}}, 'feature_flags.UIKit.one'),
                             ({'UIKit': {'one': dict(good, note='')}}, 'feature_flags.UIKit.one')):
            with self.subTest(flags):
                self.assertInvalid(dict(copy.deepcopy(shipped()), feature_flags=flags), where)
        self.assertEqual(RD.validate_descriptor(dict(copy.deepcopy(shipped()), feature_flags={'UIKit': {'one': good}})), [])

    def test_rejects_bad_version_build_arch(self):
        d = copy.deepcopy(shipped())
        d['runtime']['version'] = '26.x'
        self.assertInvalid(d, 'runtime.version')
        d = copy.deepcopy(shipped())
        d['runtime']['build'] = 'build'
        self.assertInvalid(d, 'runtime.build')
        d = copy.deepcopy(shipped())
        d['runtime']['arch'] = 'mips'
        self.assertInvalid(d, 'runtime.arch')

    def test_rejects_absolute_volume_root(self):
        d = copy.deepcopy(shipped())
        d['runtime']['volume_runtime_root'] = '/abs/path'
        self.assertInvalid(d, 'volume_runtime_root')

    def test_rejects_short_hash(self):
        d = copy.deepcopy(shipped())
        d['runtime']['manifest']['sha256'] = 'abc'
        self.assertInvalid(d, 'manifest.sha256')

    def test_rejects_hint_disagreement(self):
        d = copy.deepcopy(shipped())
        d['patch_anchors'][0]['offset_hint'] += 4
        self.assertInvalid(d, 'disagrees with offset_hint_hex')

    def test_rejects_duplicate_anchor_id(self):
        d = copy.deepcopy(shipped())
        d['patch_anchors'][1]['id'] = d['patch_anchors'][0]['id']
        self.assertInvalid(d, 'duplicate')

    def test_rejects_bad_uuid_and_source(self):
        d = copy.deepcopy(shipped())
        d['patch_anchors'][0]['uuid'] = 'XYZ'
        self.assertInvalid(d, 'uuid')
        d = copy.deepcopy(shipped())
        d['patch_anchors'][0]['source'] = 'no-line-number'
        self.assertInvalid(d, 'source')

    def test_rejects_bad_site_position_and_symbol_offset(self):
        d = copy.deepcopy(shipped())
        d['patch_anchors'][0]['site_position'] = 'middle'
        self.assertInvalid(d, 'site_position')
        d = copy.deepcopy(shipped())
        d['patch_anchors'][0]['symbol_offset'] = 16
        d['patch_anchors'][0]['symbol_offset_hex'] = '0x10'
        self.assertInvalid(d, 'only valid when site_position is interior')
        d = copy.deepcopy(shipped())
        d['patch_anchors'][0]['site_position'] = 'interior'
        d['patch_anchors'][0]['symbol_offset'] = 16
        d['patch_anchors'][0]['symbol_offset_hex'] = '0x20'
        self.assertInvalid(d, 'disagrees with symbol_offset_hex')
        d = copy.deepcopy(shipped())
        d['patch_anchors'][0]['site_position'] = 'interior'
        d['patch_anchors'][0]['symbol_offset'] = 0
        d['patch_anchors'][0]['symbol_offset_hex'] = '0x0'
        self.assertInvalid(d, 'positive int')

    def test_rejects_bad_audit_regex(self):
        d = copy.deepcopy(shipped())
        d['audit']['version_patterns'] = ['(']
        self.assertInvalid(d, 'version_patterns')

    def test_load_descriptor_raises_on_invalid_file(self):
        with tempfile.TemporaryDirectory() as t:
            p = Path(t) / 'bad.json'
            p.write_text('{"kind": "nope"}')
            with self.assertRaises(RD.DescriptorError):
                RD.load_descriptor(path=p)


class NoFallback(unittest.TestCase):
    """frostline_setup.BUILDS is generated from the descriptors now, so a missing descriptor is an error, not a fallback."""
    def test_missing_descriptor_is_an_error(self):
        saved = RD.DESCRIPTOR_DIR
        try:
            with tempfile.TemporaryDirectory() as t:
                RD.DESCRIPTOR_DIR = Path(t)
                with self.assertRaises(RD.DescriptorError):
                    RD.load_descriptor(KEY)
                with self.assertRaises(RD.DescriptorError):
                    RD.load_descriptor('ios-99.9-99Z99-arm64')
        finally:
            RD.DESCRIPTOR_DIR = saved

    def test_setup_key_is_an_alias_and_one_default(self):
        self.assertEqual(RD.canonical_key(LEGACY_KEY), KEY)
        self.assertEqual(RD.DEFAULT_KEY, KEY)
        self.assertEqual([d['key'] for d in RD.all_descriptors() if d.get('default')], [KEY])

    def test_available_keys_lists_the_shipped_descriptor_and_hides_the_baseline(self):
        keys = RD.available_keys()
        self.assertIn(KEY, keys)
        self.assertNotIn('version-audit-baseline', keys)


class CLIParsing(unittest.TestCase):
    def test_show_flat_exits_zero(self):
        self.assertEqual(RD.main(['show', '--flat']), 0)

    def test_validate_exits_zero(self):
        self.assertEqual(RD.main(['validate']), 0)


if __name__ == '__main__':
    unittest.main()