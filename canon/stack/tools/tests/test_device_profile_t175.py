"""lab 2 t175: the device profile. frostline up --profile warm|lean (or FROSTLINE_DEVICE_PROFILE) becomes the launch.py variant
token `lean` (warm adds none); the default is warm; `status` names the profile. Host-only; nothing is launched.
Run: python3 -m unittest canon/stack/tools/tests/test_device_profile_t175.py"""
import argparse
import hashlib
import json
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

from _scratch import scratch_dir

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
os.environ.setdefault('FROSTLINE_HOME', str(HERE.parent))
os.environ.setdefault('FROSTLINE_STATE', scratch_dir(prefix='fl-profile-'))
sys.argv = ['frostline']
sys.dont_write_bytecode = True
import frostline_core as F  # noqa: E402


def variant(profile=None, variant='', env=None):
    a = argparse.Namespace(variant=variant, profile=profile)
    with mock.patch.dict(os.environ, {'FROSTLINE_DEVICE_PROFILE': env} if env is not None else {}, clear=False):
        if env is None:
            os.environ.pop('FROSTLINE_DEVICE_PROFILE', None)
        F._profile_variant(a)
    return a.variant


class Selection(unittest.TestCase):
    def test_default_is_warm_and_adds_no_token(self):
        self.assertEqual(variant(), '')
        self.assertEqual(variant(variant='axlazy'), 'axlazy')
        self.assertEqual(variant(profile='warm'), '')

    def test_lean_adds_one_token_after_the_callers(self):
        self.assertEqual(variant(profile='lean'), 'lean')
        self.assertEqual(variant(profile='lean', variant='axlazy+pwkbd'), 'axlazy+pwkbd+lean')
        self.assertEqual(variant(profile='lean', variant='lean'), 'lean', 'the token is not doubled')

    def test_environment_chooses_when_no_flag_and_the_flag_wins(self):
        self.assertEqual(variant(env='lean'), 'lean')
        self.assertEqual(variant(env='LEAN '), 'lean')
        self.assertEqual(variant(env='warm'), '')
        self.assertEqual(variant(env=''), '')
        self.assertEqual(variant(profile='warm', env='lean'), '')
        self.assertEqual(variant(profile='lean', env='warm'), 'lean')

    def test_a_bad_environment_value_and_a_conflict_are_usage_errors(self):
        with self.assertRaises(F.Fail) as e:
            variant(env='tiny')
        self.assertIn('FROSTLINE_DEVICE_PROFILE', str(e.exception))
        with self.assertRaises(F.Fail):
            variant(profile='warm', variant='lean')

    def test_the_up_parser_has_the_flag_with_no_default(self):
        self.assertIsNone(F.parser().parse_args(['up']).profile)
        self.assertEqual(F.parser().parse_args(['up', '--profile', 'lean']).profile, 'lean')
        self.assertEqual(F._PROFILES, ('warm', 'lean'))

    def test_the_session_record_and_launch_call_site(self):
        src = (HERE / 'frostline_commands/up_effects.py').read_text()
        self.assertEqual(src.count('host._profile_variant(a)'), 1)
        self.assertLess(src.index('host._profile_variant(a)'), src.index('s: dict[str, Any] = {'))
        self.assertIn('"profile": "lean" if "lean" in (a.variant or "").split("+") else "warm"', src)


class Status(unittest.TestCase):
    EXPR = "'lean' if 'lean' in (s.get('variant') or '').split('+') else 'warm'"

    def test_record_profile(self):
        for s, want in (({}, 'warm'), ({'variant': ''}, 'warm'), ({'variant': 'axlazy'}, 'warm'), ({'variant': 'axlazy+lean'}, 'lean'),
                        ({'variant': 'leanish'}, 'warm')):
            self.assertEqual(eval(self.EXPR, {'s': s}), want, s)   # noqa: S307  (the shipped expression, nothing else)


class OrderRecord(unittest.TestCase):
    def test_the_profile_token_does_not_change_the_order_key(self):
        a = '/tmp/some.app'
        self.assertEqual(F.readahead_order_key(a, 'lean'), F.readahead_order_key(a, None))
        self.assertEqual(F.readahead_order_key(a, 'axlazy+lean'), F.readahead_order_key(a, 'axlazy'))
        self.assertNotEqual(F.readahead_order_key(a, 'axlazy'), F.readahead_order_key(a, None))
        for whose in ('ownlocalhost', 'machinelocalhost'):   # a launch that Frostline makes by itself writes the record that the person's reads
            self.assertEqual(F.readahead_order_key(a, 'lean+' + whose), F.readahead_order_key(a, None))

    def test_a_kits_order_key_is_the_one_its_records_were_written_under(self) -> None:
        # kits never carried the runtime base file the middle slot once hashed, so their keys always had 'none' there
        a = '/tmp/some.app'
        for variant, kept in ((None, ''), ('axlazy+lean', 'axlazy')):
            src = json.dumps([str(Path(a).resolve()), 'none', kept])
            self.assertEqual(F.readahead_order_key(a, variant), 'o' + hashlib.sha256(src.encode()).hexdigest()[:31])


if __name__ == '__main__':
    unittest.main()
