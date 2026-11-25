"""canon4.35 (DOGFOOD-4.34 rows 9, 14, 15): `frostline update` messages on the installed route.

Run: cd canon/stack/tools && python3 -B -m unittest tests.test_c435_update_msgs

  row 9   --list shows the kit's release name ("canon 4.35") when KIT-FILES.json has one, else the old "4.12.0 (hex)".
  row 14  an update to the kit already active says "already on this kit; nothing changed" and mentions --rollback
          only when PREFIX.prev exists.
  row 15  a kit whose install.sh has no --keep-prev is refused before its installer runs, with a `next`; a failed
          installer names PREFIX.prev only when it exists.

The kits are tiny throwaway fixtures; sudo is never called (the module's _root and warm-up are replaced).
"""
from _scratch import scratch_dir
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
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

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
        FU._root = lambda argv, interactive, *, warm=None: self.calls.append(argv) or self.rc
        FU._warm_installed = lambda home, since, a, interactive: {'skipped': 'test'}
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
        self.assertNotIn('--rollback', r['next'])            # the fake installer made no .prev
        self.assertNotIn('unchanged', r)
        make_home(self.prev, 'd' * 64, release='canon 4.33')
        r = FU.installed_update(args(src=str(tar)), self.home)
        self.assertIn('--rollback', r['next'])
        self.assertIn('d' * 12, r['rollback_to'])   # the label format is #388's (_kit_label)


class TeamCacheUpdate(Fixture):
    def test_team_update_leaves_warming_to_the_incoming_installer(self) -> None:
        tar = make_tar(self.tmp / 'team.tar', 'c' * 64, NEW_INSTALLER + b'warm_team_update() { :; }\n', release='canon 4.35')
        with (mock.patch.object(FU.grp, 'getgrnam', return_value=object()) as group,
              mock.patch.object(FU, '_warm_installed') as warm):
            result = FU.installed_update(args(src=str(tar), warm_timeout=1234), self.home)
            group.assert_called_once_with('frostline-users')
            warm.assert_not_called()
            self.assertTrue(self.calls)
            self.assertTrue(result['ok'])
            self.assertEqual(self.calls[0][-2:], ['--warm-timeout', '1234'])
            self.assertEqual(result['warm_up'], {'state': 'unverified'})

    def test_only_a_verified_waiter_receipt_replaces_unverified(self) -> None:
        verified = {'ok': True, 'state': 'done', 'seconds': 17, 'dyld_cache': 'admitted'}
        for row in ({'ok': True, 'state': 'still running'}, verified):
            with (self.subTest(row=row), tempfile.TemporaryFile(mode='w+') as output,
                  mock.patch.object(FU, '_root', self._orig[0]),
                  mock.patch.object(FU, 'SUDO', sys.executable),
                  contextlib.redirect_stderr(output)):
                warm = {'state': 'unverified'}
                script = f'print("installer progress"); print({("frostline-update-warm " + json.dumps(row))!r})'
                self.assertEqual(FU._root(['-c', script], True, warm=warm), 0)
                self.assertEqual(warm, verified if row == verified else {'state': 'unverified'})
                output.seek(0)
                self.assertEqual(output.read(), 'installer progress\n')

    def test_team_update_refuses_no_warm_before_fetch(self) -> None:
        with (mock.patch.object(FU.grp, 'getgrnam', return_value=object()),
              mock.patch.object(FU, 'fetch_tarball') as fetch,
              self.assertRaisesRegex(FU.UpdateError, 'run without --no-warm')):
            FU.installed_update(args(src='team.tar', no_warm=True), self.home)
        fetch.assert_not_called()

    def test_warm_timeout_rejects_an_invalid_value_before_discovery(self) -> None:
        with (mock.patch.object(FU, 'installed_home') as home,
              contextlib.redirect_stderr(io.StringIO()) as error,
              self.assertRaises(SystemExit) as refused):
            FU.main(['--from', 'team.tar', '--warm-timeout', '7201'])
        home.assert_not_called()
        self.assertEqual(refused.exception.code, 2)
        self.assertIn('--warm-timeout', error.getvalue())

    def test_warm_timeout_requires_a_team_install_before_fetch(self) -> None:
        with (mock.patch.object(FU.grp, 'getgrnam', side_effect=KeyError),
              mock.patch.object(FU, 'fetch_tarball') as fetch,
              self.assertRaisesRegex(FU.UpdateError, 'requires a team kit update')):
            FU.installed_update(args(src='team.tar', warm_timeout=100), self.home)
        fetch.assert_not_called()

    def test_team_update_reports_the_restored_warm_failure_in_json(self) -> None:
        tar = make_tar(self.tmp / 'team.tar', 'c' * 64, NEW_INSTALLER + b'warm_team_update() { :; }\n')
        kits = Path(str(self.home) + '-kits')
        active = kits / 'active'
        kits.mkdir()
        self.home.rename(active)
        self.home.symlink_to(active)
        previous = make_home(kits / 'previous', 'b' * 64)
        (kits / 'prev').symlink_to(previous)
        self.rc = 4
        for command, message in ((['--from', str(tar)], 'update not applied: cache warm failed'),
                                 (['--rollback'], f'rollback could not re-activate {previous} (see installer output)')):
            with (self.subTest(command=command),
                  mock.patch.object(FU, 'installed_home', return_value=self.home),
                  mock.patch.object(FU.os, 'geteuid', return_value=1001),
                  mock.patch.object(FU.grp, 'getgrnam', return_value=object()),
                  contextlib.redirect_stdout(io.StringIO()) as output):
                self.assertEqual(FU.main([*command, '--json']), 1)
                report = json.loads(output.getvalue())
                self.assertFalse(report['ok'])
                self.assertEqual(report['message'], message)

    def test_installed_update_recovers_before_resolving_rollback(self) -> None:
        kits = Path(str(self.home) + '-kits')
        candidate = kits / 'incoming'
        active = kits / 'original'
        saved = kits / 'saved'
        for path, content in ((candidate, 'a'), (active, 'b'), (saved, 'c')):
            make_home(path, content * 64)
        self.home.rename(self.home.with_suffix('.old'))
        self.home.symlink_to(candidate)
        prev = kits / 'prev'
        prev.symlink_to(active)
        journal = kits / '.update-pending.json'
        journal.write_text(json.dumps({'candidate': candidate.name}))
        journal.chmod(0o644)
        for path in (kits, candidate):
            path.chmod(0o755)
        lstat, fstat = Path.lstat, os.fstat

        def owned(info: os.stat_result) -> SimpleNamespace:
            return SimpleNamespace(st_uid=0, st_mode=info.st_mode)

        calls = []

        def installer(argv: list[str], _interactive: bool, **kwargs: object) -> int:
            calls.append(argv)
            if '--recover-team-update' in argv:
                self.assertEqual(kwargs, {'recovery': None})
                self.home.unlink()
                self.home.symlink_to(active)
                prev.unlink()
                prev.symlink_to(saved)
                journal.unlink()
            else:
                self.assertFalse(kwargs)
            return 0

        with (mock.patch.object(FU.grp, 'getgrnam', return_value=object()),
              mock.patch.object(Path, 'lstat', lambda path: owned(lstat(path))),
              mock.patch.object(FU.os, 'fstat', lambda fd: owned(fstat(fd))),
              mock.patch.object(FU, '_root', side_effect=installer),
              mock.patch.object(FU, '_warm_installed') as warm):
            out = FU.installed_update(args(rollback=True), self.home)
        self.assertEqual(calls[0], ['bash', str(candidate / 'install/install.sh'), '--recover-team-update', '--prefix', str(self.home)])
        self.assertEqual(calls[1], ['bash', str(active / 'install/install.sh'), '--yes', '--kit', str(saved), '--keep-prev', '--prefix', str(self.home)])
        self.assertEqual(out['warm_up'], {'state': 'unverified'})
        warm.assert_not_called()

    def test_updater_json_reports_a_recovered_admitted_kit(self) -> None:
        kits = Path(str(self.home) + '-kits')
        kits.mkdir(mode=0o755)
        candidate = kits / 'incoming'
        self.home.rename(candidate)
        candidate.chmod(0o755)
        self.home.symlink_to(candidate)
        (kits / 'prev').symlink_to(make_home(kits / 'original', 'b' * 64))
        journal = kits / '.update-pending.json'
        receipt = {'state': 'kept', 'kit': 'incoming'}
        root_call = self._orig[0]
        lstat, fstat = Path.lstat, os.fstat

        def owned(info: os.stat_result) -> SimpleNamespace:
            return SimpleNamespace(st_uid=0, st_mode=info.st_mode)

        def installer(argv: list[str], _interactive: bool, **kwargs: object) -> int:
            if '--recover-team-update' in argv:
                journal.unlink()
                script = f'print({("frostline-update-recovery " + json.dumps(receipt))!r})'
                return root_call(['-c', script], True, **kwargs)
            return self.rc

        for rc in (0, 1):
            self.rc = rc
            journal.write_text(json.dumps({'candidate': candidate.name}))
            journal.chmod(0o644)
            with (self.subTest(rc=rc),
                  mock.patch.object(FU, 'installed_home', return_value=self.home),
                  mock.patch.object(FU.os, 'geteuid', return_value=1001),
                  mock.patch.object(FU.grp, 'getgrnam', return_value=object()),
                  mock.patch.object(Path, 'lstat', lambda path: owned(lstat(path))),
                  mock.patch.object(FU.os, 'fstat', lambda fd: owned(fstat(fd))),
                  mock.patch.object(FU, '_root', side_effect=installer),
                  mock.patch.object(FU, 'SUDO', sys.executable),
                  tempfile.TemporaryFile(mode='w+') as progress,
                  contextlib.redirect_stderr(progress),
                  contextlib.redirect_stdout(io.StringIO()) as output):
                status = FU.main(['--rollback', '--json'])
                report = json.loads(output.getvalue())
                self.assertEqual(status, rc, report)
                self.assertEqual(report['ok'], rc == 0)
                self.assertEqual(report['recovery'], receipt)
                progress.seek(0)
                self.assertNotIn('frostline-update-recovery', progress.read())

    def test_team_update_refuses_an_incoming_installer_without_the_warm_gate(self) -> None:
        tar = make_tar(self.tmp / 'team.tar', 'c' * 64, NEW_INSTALLER, release='canon 4.35')
        with (mock.patch.object(FU.grp, 'getgrnam', return_value=object()),
              self.assertRaisesRegex(FU.UpdateError, 'cannot ensure a warm shared cache')):
            FU.installed_update(args(src=str(tar)), self.home)
        self.assertEqual(self.calls, [])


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
        self.assertEqual(out['next'], FU.OLD_KIT_NEXT)

    def test_failed_installer_claims_prev_only_when_it_exists(self):
        tar = make_tar(self.tmp / 'new.tar', 'c' * 64, NEW_INSTALLER, release='canon 4.35')
        self.rc = 2
        with self.assertRaises(FU.UpdateError) as e:
            FU.installed_update(args(src=str(tar)), self.home)
        self.assertNotIn('.prev', str(e.exception))
        self.assertIn('still the active kit', str(e.exception))
        # an installer that got as far as moving the old kit aside: PREFIX.prev now holds it
        FU._root = lambda argv, interactive: (make_home(self.prev, 'a' * 64, release='canon 4.34') and 2)
        with self.assertRaises(FU.UpdateError) as e:
            FU.installed_update(args(src=str(tar)), self.home)
        self.assertIn('the previous kit is in %s' % self.prev, str(e.exception))


class NoLabNames(unittest.TestCase):
    def test_user_facing_warm_text_has_no_lab_reference(self):
        self.assertNotRegex(FU.WARM_DEFAULT, r'lab \d|L\d-\d{4}|canon4\.')


if __name__ == '__main__':
    unittest.main()
