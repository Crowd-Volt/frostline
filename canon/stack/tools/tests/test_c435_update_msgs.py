"""canon4.35 (DOGFOOD-4.34 rows 9, 14, 15): `frostline update` messages on the installed route.

Run: cd canon/stack/tools && python3 -B -m unittest tests.test_c435_update_msgs

  row 9   --list shows the kit's release name ("canon 4.35") when KIT-FILES.json has one, else the old "4.12.0 (hex)".
  row 14  an update to the kit already active says "already on this kit; nothing changed" and mentions --rollback
          only when PREFIX.prev exists.
  row 15  a kit whose install.sh has no --keep-prev is refused before its installer runs, with a `next`; a failed
          installer names PREFIX.prev only when it exists.

The kits are tiny throwaway fixtures; sudo is never called (the module's _root and warm-up are replaced).
"""
import argparse
import contextlib
import importlib.util
import io
import json
import os
import sys
import tarfile
import tempfile
import unittest
from unittest import mock
from pathlib import Path

from _scratch import scratch_dir

_HOME = tempfile.TemporaryDirectory()
_STATE = tempfile.TemporaryDirectory()
os.environ['FROSTLINE_HOME'] = _HOME.name
os.environ['FROSTLINE_STATE'] = _STATE.name
_spec = importlib.util.spec_from_file_location('frostline_update_c435', Path(__file__).resolve().parents[1] / 'frostline_update.py')
FU = importlib.util.module_from_spec(_spec)
sys.dont_write_bytecode = True
_spec.loader.exec_module(FU)

NEW_INSTALLER = b'#!/bin/bash\ncase "$1" in --keep-prev) KEEP_PREV=1 ;; esac\n'
OLD_INSTALLER = b'#!/bin/bash\ncase "$1" in --yes) YES=1 ;; *) echo "install.sh: unknown option $1"; exit 2 ;; esac\n'


def make_home(parent, content, release=None, version='4.12.0'):
    d = Path(parent)
    (d / 'stack').mkdir(parents=True, exist_ok=True)
    kf = {'kind': 'frostline-kit-files', 'version': version, 'content_sha256': content}
    if release:
        kf['release'] = release
    (d / 'stack/KIT-FILES.json').write_text(json.dumps(kf))
    (d / 'stack/core.json').write_text(json.dumps({'version': version}))
    return d


def make_tar(dest, content, installer, release=None, version='4.12.0'):
    src = Path(scratch_dir()) / 'kit'
    for rel in ('bin/frostline', 'stack/tools/frostline.py', 'stack/tools/frostline_derive.py'):
        (src / rel).parent.mkdir(parents=True, exist_ok=True)
        (src / rel).write_text('#\n')
    make_home(src, content, release, version)
    (src / 'install').mkdir()
    (src / 'install/install.sh').write_bytes(installer)
    with tarfile.open(dest, 'w') as t:
        for p in sorted(src.rglob('*')):
            t.add(str(p), arcname='./' + str(p.relative_to(src)), recursive=False)
    return dest


def args(**kw):
    base = dict(list=False, rollback=False, src=None, sha256=None, no_warm=False, warm=False, quiet=True)
    base.update(kw)
    return argparse.Namespace(**base)


class Fixture(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(scratch_dir(self.addCleanup))
        self.home = make_home(self.tmp / 'frostline', 'a' * 64, release='canon 4.34', version='4.12.0')
        self.prev = Path(str(self.home) + '.prev')
        self.calls = []
        self._orig = (FU._root, FU._warm_installed)
        FU._root = lambda argv, *_: self.calls.append(argv) or self.rc
        FU._warm_installed = lambda home, since, a, interactive: {'skipped': 'test'}
        check = mock.patch.object(FU, 'refuse_devices_up', lambda home, interactive, again: None)   # test_update.py InstalledRouteDevicesUp
        check.start()
        self.addCleanup(check.stop)
        self.rc = 0

    def tearDown(self):
        FU._root, FU._warm_installed = self._orig


class SameKit(Fixture):
    def test_same_kit_says_nothing_changed_and_no_rollback_without_prev(self):
        tar = make_tar(self.tmp / 'same.tar', 'a' * 64, NEW_INSTALLER, release='canon 4.34')
        r = FU.installed_update(args(src=str(tar)), self.home)
        self.assertTrue(r['ok'])
        self.assertTrue(r['unchanged'])
        self.assertEqual(r['message'], 'already on this kit; nothing changed')
        self.assertNotIn('rollback', json.dumps(r).replace('rollback_to', ''))
        self.assertIsNone(r['rollback_to'])

    def test_new_kit_mentions_rollback_only_when_prev_exists(self):
        tar = make_tar(self.tmp / 'new.tar', 'c' * 64, NEW_INSTALLER, release='canon 4.35')
        r = FU.installed_update(args(src=str(tar)), self.home)
        self.assertEqual(r['next'], 'frostline app list')
        self.assertNotIn('--rollback', r['hint'])            # the fake installer made no .prev
        self.assertNotIn('unchanged', r)
        make_home(self.prev, 'd' * 64, release='canon 4.33')
        r = FU.installed_update(args(src=str(tar)), self.home)
        self.assertIn('--rollback', r['hint'])
        self.assertIn('d' * 12, r['rollback_to'])   # the label format is #388's (_kit_label)


class OlderKit(Fixture):
    def test_installer_without_keep_prev_is_refused_up_front(self):
        tar = make_tar(self.tmp / 'old.tar', 'e' * 64, OLD_INSTALLER, version='4.12.0')
        with self.assertRaises(FU.UpdateError) as e:
            FU.installed_update(args(src=str(tar)), self.home)
        self.assertEqual(self.calls, [])                       # the installer never ran
        msg = str(e.exception)
        self.assertIn("older than the alpha release and can't be an update target", msg)
        self.assertIn('nothing was changed', msg)
        self.assertNotIn('.prev', msg)
        self.assertTrue(e.exception.next)

    def test_refusal_json_carries_the_next(self):
        tar = make_tar(self.tmp / 'old2.tar', 'e' * 64, OLD_INSTALLER)
        orig = FU.installed_home
        FU.installed_home = lambda: self.home
        buf = io.StringIO()
        try:
            with contextlib.redirect_stdout(buf):
                rc = FU.main(['--from', str(tar)]) if os.geteuid() != 0 else None
        finally:
            FU.installed_home = orig
        if rc is None:
            self.skipTest('running as root takes the other route')
        out = json.loads(buf.getvalue().strip().splitlines()[-1])
        self.assertEqual(rc, 1)
        self.assertEqual(out['error'], 'update-refused')
        self.assertEqual((out['next'], out['hint']), ('frostline update --list', FU.OLD_KIT_HINT))

    def test_failed_installer_claims_prev_only_when_it_exists(self):
        tar = make_tar(self.tmp / 'new.tar', 'c' * 64, NEW_INSTALLER, release='canon 4.35')
        self.rc = 2
        with self.assertRaises(FU.UpdateError) as e:
            FU.installed_update(args(src=str(tar)), self.home)
        self.assertNotIn('.prev', str(e.exception))
        self.assertIn('still the active kit', str(e.exception))
        # an installer that got as far as moving the old kit aside: PREFIX.prev now holds it
        FU._root = lambda argv, *_: (make_home(self.prev, 'a' * 64, release='canon 4.34') and 2)
        with self.assertRaises(FU.UpdateError) as e:
            FU.installed_update(args(src=str(tar)), self.home)
        self.assertIn('the previous kit is in %s' % self.prev, str(e.exception))

    def test_an_installer_that_refuses_before_the_switch_names_no_way_back(self) -> None:
        make_home(self.prev, 'b' * 64, release='canon 4.33')   # a kit to go back to is there, and going back would mend nothing
        (self.prev / 'stack/tools').mkdir()
        (self.prev / 'stack/tools/frostline_nsd.py').write_text('#\n')
        tar = make_tar(self.tmp / 'new.tar', 'c' * 64, NEW_INSTALLER, release='canon 4.35')
        self.rc = 1
        with self.assertRaises(FU.UpdateError) as e:
            FU.installed_update(args(src=str(tar)), self.home)
        self.assertIn('nothing was switched', str(e.exception))
        self.assertNotIn('previous kit', str(e.exception))
        self.assertNotIn('--rollback', json.dumps(e.exception.step()))

    def test_an_update_from_a_clones_kit_that_breaks_off_names_the_way_back(self) -> None:
        # the previous kit was the release before, and stays it (install.sh, no_release): only the active one is another
        make_home(self.prev, 'b' * 64, release='canon 4.34')
        (self.prev / 'stack/tools').mkdir()
        (self.prev / 'stack/tools/frostline_nsd.py').write_text('#\n')
        tar = make_tar(self.tmp / 'new.tar', 'c' * 64, NEW_INSTALLER, release='canon 4.35')
        for rc in (2, FU.SELFTEST_FAILED):
            def installer(argv: list[str], interactive: bool, heard: 'list[str] | None' = None, rc: int = rc) -> int:   # it switched, said the way back and ended with RC
                make_home(self.home, 'c' * 64, release='canon 4.35')
                if heard is not None:
                    heard.append('    Go back: sudo bash install.sh\n')
                return rc
            with mock.patch.object(FU, '_root', installer), self.assertRaises(FU.UpdateError) as e:
                FU.installed_update(args(src=str(tar)), self.home)
            self.assertIn(f'the previous kit is in {self.prev}', str(e.exception))
            self.assertEqual(e.exception.next, 'frostline update --rollback')
            make_home(self.home, 'a' * 64, release='your clone')


class NoLabNames(unittest.TestCase):
    def test_user_facing_warm_text_has_no_lab_reference(self):
        self.assertNotRegex(FU.WARM_DEFAULT, r'lab \d|L\d-\d{4}|canon4\.')


if __name__ == '__main__':
    unittest.main()
