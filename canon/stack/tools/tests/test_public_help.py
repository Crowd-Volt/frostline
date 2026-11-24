"""lab 4 L4-0189 (dogfood 4.34 #10): `frostline --help` / `--help-all` and every subcommand's help name no lab, patch or canon
round ("lab 3 v62: ...", "(lab 4 L4-0109)", "canon4.24: ..."), and the version output never shows a TODO.
Run: python3 -m unittest canon/stack/tools/tests/test_public_help.py"""
import argparse
import importlib.util
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

_kit = tempfile.TemporaryDirectory()
os.environ.setdefault('FROSTLINE_HOME', _kit.name)
os.environ.setdefault('FROSTLINE_STATE', _kit.name)
_argv = sys.argv
sys.argv = ['frostline', '--help-all']   # ADVANCED (--help-all) options are built only when it is on the command line
spec = importlib.util.spec_from_file_location('frostline_cli_help', Path(__file__).resolve().parents[1] / 'frostline_core.py')
fl = importlib.util.module_from_spec(spec)
sys.dont_write_bytecode = True
spec.loader.exec_module(fl)
sys.argv = _argv


def all_help():
    p = fl.parser()
    out = [('frostline', p.format_help())]
    sub = next(a for a in p._actions if isinstance(a, argparse._SubParsersAction))
    for name, sp in sub.choices.items():
        out.append((name, sp.format_help()))
    return out


from frostline_parser import _PROV_ANY, public_text  # noqa: E402


class PublicHelp(unittest.TestCase):
    def test_no_provenance_in_help(self):
        bad = [(n, line.strip()) for n, text in all_help() for line in text.splitlines() if _PROV_ANY.search(line)]
        self.assertEqual(bad, [])

    def test_strip_shapes(self):
        t = public_text
        self.assertEqual(t('lab 3 v62: relaunch up to N times'), 'relaunch up to N times')
        self.assertEqual(t('two taps in one injector plan (lab 2 P111)'), 'two taps in one injector plan')
        self.assertEqual(t('tap this text (lab 4 L4-0109)'), 'tap this text')
        self.assertEqual(t('canon4.8 lab bisect: start the next generation'), 'start the next generation')
        self.assertEqual(t('(a ui-tree label, else OCR; L4-0109)'), '(a ui-tree label, else OCR)')
        self.assertEqual(t('canon4.15: the shared cache'), 'the shared cache')
        self.assertEqual(t('plain help'), 'plain help')
        self.assertIs(t(argparse.SUPPRESS), argparse.SUPPRESS)
        self.assertIsNone(t(None))

    def test_version_has_no_todo_and_names_the_release(self):
        home = Path(_kit.name)
        (home / 'stack').mkdir(exist_ok=True)
        (home / 'stack/SOURCE-OFFER.json').write_text(json.dumps({
            'tarball': 'frostline-darling-source-canon4.34.tar.xz', 'sha256': 'ab' * 32, 'darling_base': 'c' * 40, 'series': 'D01-D172',
            'where': 'TODO(founder): where this tarball is offered.'}))
        (home / 'stack/KIT-FILES.json').write_text(json.dumps({'version': '4.12.0', 'content_sha256': 'd' * 64, 'files': {}}))
        (home / 'stack/core.json').write_text(json.dumps({'release': 'canon4.34'}))
        os.environ['FROSTLINE_HOME'] = str(home)
        v = fl.kit_version()
        self.assertEqual(v['release'], 'canon 4.34')
        text = '\n'.join(fl.version_lines(v)) + json.dumps(v)
        self.assertNotIn('TODO', text)
        self.assertIn('canon 4.34', fl.version_lines(v)[0])
        self.assertIn('dddddddddddd', fl.version_lines(v)[0])
        # a newer kit names its release itself
        (home / 'stack/KIT-FILES.json').write_text(json.dumps({'version': '4.12.0', 'release': 'canon4.35', 'content_sha256': 'e' * 64}))
        (home / 'stack/core.json').write_text(json.dumps({'version': '4.12.0', 'kit': {'recipe_content_sha256': 'f' * 64}}))
        v = fl.kit_version()
        self.assertEqual(v['release'], 'canon 4.35')
        self.assertEqual(v['format'], '4.12.0')
        self.assertIn('format 4.12.0', fl.version_lines(v)[0])
        # canon4.35.1: `version` is the release number; the recipe format is `format`, never `version`
        self.assertEqual(v['version'], '4.35')
        self.assertNotEqual(v.get('version'), '4.12.0')
        self.assertIn('4.35', fl.version_lines(v)[0])


if __name__ == '__main__':
    unittest.main()
