"""lab 4 L4-0244 (#438 review #4): F8 member_may_read check-then-use (a link swapped during the check; links inside an input
that lead somewhere the member cannot read) and R5 (a token hash an older kit wrote is rotated on a team box). This test's
account stands in for the member; "another member's" files are mode 000 here.
Run: python3 -m unittest canon/stack/tools/tests/test_users_review4.py"""
import os
import pwd
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
sys.dont_write_bytecode = True
import frostline_users as U   # noqa: E402

ME = pwd.getpwuid(os.geteuid()).pw_name


class F8MayReadPinned(unittest.TestCase):
    def setUp(self):
        if os.geteuid() == 0:
            self.skipTest('root reads everything')
        self.td = tempfile.TemporaryDirectory()
        self.d = Path(os.path.realpath(self.td.name))
        self.p = mock.patch.object(U, 'stage_roots', lambda u: [])
        self.p.start()
        self.ok = self.d / 'ok.app'
        (self.ok / 'sub').mkdir(parents=True)
        (self.ok / 'sub' / 'k').write_text('k')
        self.bob = self.d / 'bob'
        (self.bob / 'Secret.app').mkdir(parents=True)
        (self.bob / 'Secret.app' / 'key').write_text('bob')
        os.chmod(self.bob / 'Secret.app' / 'key', 0o000)

    def tearDown(self):
        self.p.stop()
        os.chmod(self.bob / 'Secret.app' / 'key', 0o600)
        self.td.cleanup()

    def test_link_swapped_during_the_walk_refused(self):
        """the member names ~/x (a link to a readable app); once the walk is under way they repoint it at another member's"""
        x = self.d / 'x'
        os.symlink(self.ok, x)
        real_walk = os.walk

        def swap_walk(top, **kw):
            os.unlink(x)
            os.symlink(self.bob / 'Secret.app', x)
            return real_walk(top, **kw)
        with mock.patch.object(U.os, 'walk', swap_walk), self.assertRaises(U.StageError) as e:
            U.member_may_read(ME, str(x))
        self.assertIn('changed while it was checked', e.exception.strerror)
        os.unlink(x)
        os.symlink(self.ok, x)
        self.assertTrue(U.member_may_read(ME, str(x)))   # unchanged: accepted

    def test_file_swapped_refused(self):
        f = self.d / 'f.xctestrun'
        f.write_text('a')
        x = self.d / 'y'
        os.symlink(f, x)
        real_stat = os.stat
        calls = []

        def swap_stat(pth, *a, **kw):
            calls.append(pth)
            if len(calls) == 3 and not os.path.islink(self.d / 'swapped'):
                os.unlink(x)
                os.symlink(self.bob / 'Secret.app' / 'key', x)
                os.symlink(x, self.d / 'swapped')
            return real_stat(pth, *a, **kw)
        with mock.patch.object(U.os, 'stat', swap_stat), self.assertRaises(U.StageError):
            U.member_may_read(ME, str(x))

    def test_link_inside_to_an_unreadable_place_refused(self):
        os.symlink(self.bob / 'Secret.app' / 'key', self.ok / 'sub' / 'leak')
        with self.assertRaises(U.StageError) as e:
            U.member_may_read(ME, str(self.ok))
        self.assertIn('a link inside', e.exception.strerror)

    def test_links_inside_the_tree_accepted(self):
        os.symlink('k', self.ok / 'sub' / 'rel')
        os.symlink(self.ok / 'sub', self.ok / 'abs-inside')
        self.assertTrue(U.member_may_read(ME, str(self.ok)))
        # L4-0248 (review #5 N3): links leaving the input (readable or dangling) are refused now: test_users_review5.py


class R5OlderKitHash(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.state = Path(self.td.name)
        import frostline_view as V
        self.V = V

    def tearDown(self):
        self.td.cleanup()

    def plant_hash(self, tok='C' * 43):
        p = self.V.token_path(self.state)
        p.parent.mkdir(parents=True, exist_ok=True)
        os.chmod(p.parent, 0o700)
        self.V._write_private(p, self.V.digest(tok))   # what a 6435f6d4-era kit left (a converted, maybe copied token)
        return tok

    def test_team_box_rotates_an_unmarked_hash(self):
        old = self.plant_hash()
        with mock.patch.object(self.V, '_shared_box', lambda: True):
            tok, created = self.V.ensure_token(self.state)
            self.assertTrue(created)
            cred = self.V.Credential(path=self.V.token_path(self.state))
            self.assertIsNone(self.V.authorized({'Authorization': 'Bearer ' + old}, cred))
            self.assertEqual(self.V.authorized({'Authorization': 'Bearer ' + tok}, cred), 'bearer')
            self.assertEqual(self.V.ensure_token(self.state), (None, False))   # minted by this kit: kept from now on

    def test_single_user_keeps_it(self):
        old = self.plant_hash()
        with mock.patch.object(self.V, '_shared_box', lambda: False):
            self.assertEqual(self.V.ensure_token(self.state), (None, False))
        cred = self.V.Credential(path=self.V.token_path(self.state))
        self.assertEqual(self.V.authorized({'Authorization': 'Bearer ' + old}, cred), 'bearer')


class DocsSoftened(unittest.TestCase):
    def test_no_cannot_become_root_claim(self):
        for f in ('docs/ALPHA-KNOWN-ISSUES.md', 'stack/kit/docs/ALPHA-KNOWN-ISSUES.md'):
            s = (HERE.parents[1] / f).read_text()
            self.assertNotIn('cannot use them to', s)
            self.assertIn('root helpers were hardened in 4.35.2', s.replace('\n  ', ' '))
            self.assertIn('member code is not known to reach root through them', s.replace('\n  ', ' '))
            self.assertIn('Update to 4.35.2', s)


if __name__ == '__main__':
    unittest.main()
