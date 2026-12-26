"""lab 4 t92: the device language and region format (board v2 cause 4: en_001 instead of en_US).
frostline up/test --language/--locale become launch.py tokens lang.<L>/locale.<R>; run.py seeds the device global domain.
Run: python3 -m unittest canon/stack/tools/tests/test_device_locale_t92.py"""
import argparse
import ast
import contextlib
import errno
import hashlib
import os
import plistlib
import re
import secrets
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

from _scratch import scratch_dir

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
os.environ.setdefault('FROSTLINE_HOME', str(HERE.parent))
os.environ.setdefault('FROSTLINE_STATE', scratch_dir(prefix='fl-locale-'))
sys.argv = ['frostline']
sys.dont_write_bytecode = True
import frostline_core as F  # noqa: E402
from _names import RUNNER_PY

LAUNCH = HERE.parent / 'runner/launch.py'
RUNPY = HERE.parent.parent.parent / RUNNER_PY


def variant(**kw):
    a = argparse.Namespace(variant=kw.pop('variant', ''), **kw)
    F._locale_variant(a)
    return a.variant


class Cli(unittest.TestCase):
    def test_tokens(self):
        self.assertEqual(variant(language=None, locale=None), '')
        self.assertEqual(variant(language='fr-FR', locale=None), 'lang.fr-FR')
        self.assertEqual(variant(language='zh-Hans', locale='zh_CN', variant='uisdark'), 'uisdark+lang.zh-Hans+locale.zh_CN')
        self.assertEqual(variant(language=None, locale='de_DE'), 'locale.de_DE')

    def test_refusals(self):
        for kw in ({'language': 'en_US', 'locale': None}, {'language': None, 'locale': 'en-US'},
                   {'language': 'x+y', 'locale': None}, {'language': 'fr', 'locale': None, 'variant': 'lang.de'}):
            with self.assertRaises(F.Fail):
                variant(**kw)



class LaunchTokens(unittest.TestCase):
    """the launch.py token block, run on its own (launch.py needs a kit to import)"""
    def block(self, v):
        src = LAUNCH.read_text()
        start = src.index('    # lab 4 t92: lang.<language>')
        end = src.index("    tokens -= set(langs) | set(locs_fmt)\n") + len("    tokens -= set(langs) | set(locs_fmt)\n")
        code = 'def f(args, tokens):\n' + src[start:end] + '    return device_language, device_locale, device_locale_force, tokens\n'
        ns = {'re': re, **dict(re.findall(r"^(\w+_TOKEN) = r'(.*)'$", src, re.M))}
        exec(code, ns)
        return ns['f'](argparse.Namespace(variant=v), set(v.split('+')) if v else set())

    def test_default_en_us(self):
        self.assertEqual(self.block(''), ('en-US', 'en_US', False, set()))

    def test_derived(self):
        self.assertEqual(self.block('lang.fr-FR')[:3], ('fr-FR', 'fr_FR', True))
        self.assertEqual(self.block('locale.de_DE+uisdark'), ('de-DE', 'de_DE', True, {'uisdark'}))

    def test_bad_token(self):
        with self.assertRaises(AssertionError):
            self.block('lang.en_US')


class RunPySeed(unittest.TestCase):
    """run.py's seed_home_preferences (with the guest_* helpers it writes through), from run.py's source"""
    def seed(self, prefix, language, locale, force, store=None):
        names = {'seed_home_preferences', 'seed_plist_start', 'guest_root', 'guest_dir', 'guest_parent', '_guest_temp', 'guest_write',
                 'guest_open', 'guest_read', 'guest_lstat', '_GDIR', 'DICTATION_PLIST', 'DICTATION_SEED', 'seed_plist_read', 'SEED_PLIST_MAX'}
        body = [n for n in ast.parse(RUNPY.read_text()).body if getattr(n, 'name', None) in names
                or any(getattr(t, 'id', None) in names for t in getattr(n, 'targets', ()))]
        ns: dict[str, Any] = {'Path': Path, 'plistlib': plistlib, 'os': os, 'errno': errno, 'stat': stat, 'secrets': secrets, 'hashlib': hashlib,
              'contextlib': contextlib, 'contextmanager': contextlib.contextmanager, 'fl_switch': lambda name, default='': '0'}
        exec(compile(ast.Module(body=body, type_ignores=[]), str(RUNPY), 'exec'), ns)
        rec = {}
        ns['seed_home_preferences'](Path(prefix), Path(prefix) / 'Users/runner', argparse.Namespace(
            device_language=language, device_locale=locale, device_locale_force=force, app_data_store=store), rec)
        return rec['device_locale_seed']

    def test_new_device_then_kept_then_forced(self):
        with tempfile.TemporaryDirectory() as t:
            gp = Path(t) / 'Users/runner/Library/Preferences/.GlobalPreferences.plist'
            r = self.seed(t, 'en-US', 'en_US', False)
            self.assertEqual(plistlib.loads(gp.read_bytes()), {'AppleLanguages': ['en-US'], 'AppleLocale': 'en_US'})
            gp.write_bytes(plistlib.dumps({'AppleLanguages': ['ja-JP'], 'AppleLocale': 'ja_JP', 'Other': 1}))
            r = self.seed(t, 'en-US', 'en_US', False)   # Settings / defaults write -g stays
            self.assertEqual(r['value'], {'AppleLanguages': ['ja-JP'], 'AppleLocale': 'ja_JP'})
            r = self.seed(t, 'fr-FR', 'fr_FR', True)   # --language wins and keeps other keys
            self.assertEqual(plistlib.loads(gp.read_bytes()), {'AppleLanguages': ['fr-FR'], 'AppleLocale': 'fr_FR', 'Other': 1})

    def test_saved_language_survives_the_seed(self):
        with tempfile.TemporaryDirectory() as t, tempfile.TemporaryDirectory() as store:
            saved = Path(store) / 'home/Library/Preferences/.GlobalPreferences.plist'
            saved.parent.mkdir(parents=True)
            saved.write_bytes(plistlib.dumps({'AppleLanguages': ['fr-FR'], 'AppleLocale': 'fr_FR', 'K': 2}))
            r = self.seed(t, 'en-US', 'en_US', False, store)   # a fresh prefix: the seed is the saved copy
            self.assertTrue(r['from_saved'])
            gp = Path(t) / 'Users/runner/Library/Preferences/.GlobalPreferences.plist'
            self.assertEqual(plistlib.loads(gp.read_bytes()), {'AppleLanguages': ['fr-FR'], 'AppleLocale': 'fr_FR', 'K': 2})
            saved.write_bytes(plistlib.dumps({'K': 3}))   # saved globals without a language: filled in, kept
            self.seed(t, 'en-US', 'en_US', False, store)
            self.assertEqual(plistlib.loads(gp.read_bytes()), {'AppleLanguages': ['en-US'], 'AppleLocale': 'en_US', 'K': 3})


if __name__ == '__main__':
    unittest.main()
