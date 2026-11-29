"""lab 4 L4-0240: the third security review of #438 (R2-R5; R1 is a separate PR on main), one test class per finding, each
scenario inverted. CLI-level checks reuse test_users_security's child runner (multi-user mode on, SUDO_USER naming a member,
the member's stage roots given by T_STAGE; the member accounts do not exist on the test box).
Run: python3 -m unittest canon/stack/tools/tests/test_users_review3.py"""
import json
import os
import pwd
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE / 'tests'))
sys.dont_write_bytecode = True
import frostline_users as U  # noqa: E402
from test_users_security2 import StageCase  # noqa: E402

ME = pwd.getpwuid(os.geteuid()).pw_name


class R2RedactCopy(unittest.TestCase):
    """R2: report --redact's copy of the member's secrets stayed in STATE/frostline-agent/outputs for good"""

    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.root = Path(self.td.name) / 'outputs'
        self.p = mock.patch.object(U, 'user_uid', lambda u: os.getuid())
        self.p.start()

    def tearDown(self):
        self.p.stop()
        self.td.cleanup()

    def test_finish_removes_it(self):
        o = U.Outputs('flalice', self.root)
        f = o.temp('redact.json', b'{"PW": "s3cret"}')
        self.assertEqual(f.read_bytes(), b'{"PW": "s3cret"}')
        self.assertEqual(f.stat().st_mode & 0o777, 0o600)
        self.assertEqual(o.finish(), [])
        self.assertEqual(list(self.root.iterdir()), [])

    def test_discard_removes_it(self):
        o = U.Outputs('flalice', self.root)
        o.temp('redact.json', b'x')
        o.discard()
        self.assertEqual(list(self.root.iterdir()), [])

    def test_cli_uses_it(self):
        src = (HERE / 'frostline_core.py').read_text()
        self.assertIn("a.redact = str(OUTS.temp('redact.json', body))", src)
        self.assertNotIn("OUTS._scratch() / 'redact.json'", src)


class R3Inputs(StageCase):
    """R3: a member's input paths outside their stage were read as the service user (Bob's build copied into Alice's apps)"""

    def setUp(self):
        StageCase.setUp(self)
        self.bob_app = self.state / 'apps' / 'flbob' / 'Bob.app'
        self.bob_app.mkdir(parents=True)
        (self.bob_app / 'Info.plist').write_text('secret build')
        self.cert = self.state / 'bob.pem'
        self.cert.write_text('-----BEGIN CERTIFICATE-----\n')

    def refused(self, args, rc=13):
        code, out, text = self.run_cli(args)
        self.assertNotEqual(code, 0, text)
        self.assertIn('own stage or readable by you', text, args)
        return text

    def refused_installed(self, args: list[str]) -> str:
        """team papercut 11-26: another member's installed-app path is refused by where it is, without being opened"""
        code, out, text = self.run_cli(args)
        self.assertNotEqual(code, 0, text)
        self.assertEqual(out.get('error'), 'permission', text)
        self.assertIn('installed for another member', text, args)
        self.assertNotIn('secret build', text)
        return text

    def test_up_and_relaunch_app_path(self):
        self.refused_installed(['up', '--app', str(self.bob_app)])
        self.refused_installed(['up', str(self.bob_app)])
        self.refused_installed(['relaunch', '--app', str(self.bob_app)])

    def test_service_user_can_pass_a_private_app_path(self):
        self.bob_app.chmod(0o700)
        args = ['up', '--app', str(self.bob_app)]
        with mock.patch.dict(os.environ, SUDO_USER='flalice'):
            # The launch's preflight refuses while ANY process on the box is named mldr or DisplayHost, and the gate runs other
            # tests' fixtures (and other lanes' devices) beside this one: "Another launch is running on this box" (#1471, #1502 and
            # #1505 gates). The child does not look at the host's processes; the box is not what this test is about.
            # `up` is the Go core's on a box; its launches are the host step's: the runtime's own launch path (`_up-step run`) names the path itself
            step = ['_up-step', 'run', '--argv', json.dumps(args[1:])]
            _, service, output = self.run_cli(step, caller=None, extra_env={'FROSTLINE_MIN_FREE_GB': '0', 'T_HIDE_HOST_PROCS': '1', 'FROSTLINE_CORE_STEP': '1'})
        # The fixture has no runtime (and the launch's free-space gate is off: the box's disk is not the subject). The path passes staging and reaches launch.
        self.assertIn('FileNotFoundError', service.get('message', ''), output)
        self.refused_installed(args)

    def test_sudo_member_without_snapshot_gets_identity_hint(self):
        app = self.stage / 'Staged.app'
        app.mkdir()
        _, result, output = self.run_cli(['up', '--app', str(app)])
        self.assertEqual(result.get('error'), 'permission', output)
        self.assertIn('input needs a member-produced snapshot', result.get('message', ''))
        self.assertIn('sudo preserved your member identity', result.get('message', ''))

    def test_test_target_and_xctestrun(self):
        self.refused(['test', str(self.bob_app)])
        ok = self.stage / 'T.xctest'
        ok.mkdir()
        self.refused(['test', str(ok), '--xctestrun', str(self.state / 'x.xctestrun')])

    def test_trust_push_file_data_clear(self):
        self.refused(['trust', 'add-root', str(self.cert)])
        self.refused_installed(['push-file', str(self.bob_app), '-'])
        self.refused(['data', 'clear', str(self.bob_app)])

    def test_exec_program(self):
        prog = self.state / 'apps' / 'flbob' / 'tool'
        prog.write_text('#!/bin/sh\n')
        prog.chmod(0o755)
        code, out, text = self.run_cli(['exec', '--', str(prog)])
        self.assertEqual(code, 2, text)
        self.assertEqual(out.get('error'), 'removed', text)
        self.assertEqual(list((self.state / 'frostline-agent').glob('outputs/*')), [])

    def test_names_are_not_paths(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location('fl_r3', HERE / 'frostline_core.py')
        src = (HERE / 'frostline_core.py').read_text()
        self.assertIn('def _pathish(x):', src)
        ns = {}
        exec(src[src.index('def _pathish(x):'):src.index('def _member_inputs(a):')], {'os': os}, ns)
        self.assertFalse(ns['_pathish']('flbob/Bob'))
        self.assertFalse(ns['_pathish']('com.example.app'))
        self.assertFalse(ns['_pathish']('-'))
        self.assertTrue(ns['_pathish']('/x/Bob.app'))
        self.assertTrue(ns['_pathish']('./Bob.app'))

    def test_stage_input_passes_the_check(self):
        app = self.stage / 'Mine.app'
        app.mkdir()
        with mock.patch.object(U, 'stage_roots', lambda u: [self.stage]), mock.patch.object(U, 'user_uid', lambda u: os.getuid()):
            self.assertTrue(U.member_may_read('flalice', str(app)))


class R3MayRead(unittest.TestCase):
    """member_may_read: the member's own mode-bit access (this test's account stands in for the member)"""

    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.d = Path(self.td.name)
        self.p = mock.patch.object(U, 'stage_roots', lambda u: [])
        self.p.start()

    def tearDown(self):
        self.p.stop()
        for root, dirs, files in os.walk(self.d):
            for x in dirs:
                os.chmod(os.path.join(root, x), 0o700)
        self.td.cleanup()

    def test_readable_and_not(self):
        if os.geteuid() == 0:
            self.skipTest('root reads everything')
        f = self.d / 'f'
        f.write_text('x')
        self.assertTrue(U.member_may_read(ME, str(f)))
        f.chmod(0o000)
        with self.assertRaises(U.StageError):
            U.member_may_read(ME, str(f))
        app = self.d / 'A.app'
        (app / 'sub').mkdir(parents=True)
        (app / 'sub' / 'k').write_text('k')
        self.assertTrue(U.member_may_read(ME, str(app)))
        (app / 'sub' / 'k').chmod(0o000)
        with self.assertRaises(U.StageError):
            U.member_may_read(ME, str(app))
        locked = self.d / 'locked'
        locked.mkdir()
        (locked / 'g').write_text('g')
        locked.chmod(0o600)   # not searchable
        with self.assertRaises(U.StageError):
            U.member_may_read(ME, str(locked / 'g'))

    def test_unknown_account(self):
        """no account: only what everyone may read (a system binary yes, a 0700 folder no)"""
        with self.assertRaises(U.StageError):
            U.member_may_read('no-such-account-t81', str(self.d))
        self.assertTrue(U.member_may_read('no-such-account-t81', '/bin/true'))


class R4ChildEnv(StageCase):
    """R4: FROSTLINE_CHILD_ENV_* (kept by sudo) pointed the shipped Indium layer of Alice's app at Bob's device folder"""

    def test_path_values_dropped(self):
        bob = str(self.victim.parent)
        code, out, text = self.run_cli(['status'], extra_env={'FROSTLINE_CHILD_ENV_FROSTLINE_INDIUM_CACHE': bob,
                                                              'FROSTLINE_UITEST_OPEN': '/etc/passwd',
                                                              'FROSTLINE_CHILD_ENV_FROSTLINE_HOSTED_TREE': '1'})
        self.assertIn('dropped: FROSTLINE_CHILD_ENV_FROSTLINE_INDIUM_CACHE, FROSTLINE_UITEST_OPEN', text)
        self.assertNotIn('FROSTLINE_HOSTED_TREE', text.split('dropped:')[1].splitlines()[0])

    def test_admin_keeps_them(self):
        from test_users_security import cli
        code, out, text = cli(['status'], caller='carol', state=self.state,
                              extra_env={'FROSTLINE_CHILD_ENV_FROSTLINE_INDIUM_CACHE': '/x/y'})
        self.assertNotIn('dropped:', text)



if __name__ == '__main__':
    unittest.main()
