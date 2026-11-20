"""lab 4 t102 + review 6 (#786): drive the real frostline_exec.run() on a fake team layout up to the Popen that starts mldr,
and check whether a member snapshot is asked for and which file mldr is handed. Based on the reviewer's harness
(inbox/root/REVIEW-6-member-exec-786-harness.py); F1 cases now take the snapshot path."""
from _scratch import scratch_dir
import json
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import frostline_exec as E   # noqa: E402

MACHO = b'\xcf\xfa\xed\xfe\x0c\x00\x00\x01' + b'\0' * 56


class Snap(Exception):
    pass


class FakeUsers:
    StageError = OSError

    def __init__(self, t):
        self.t = t
        self.snapshots = []

    def is_admin(self, u):
        return False

    def path_allowed(self, p, u):
        return True   # the map host is the member's own stage (allowed by design)

    def member_may_read(self, u, p):
        return True

    def stage_open(self, u, p, flags):
        return os.open(str(p), os.O_PATH | os.O_DIRECTORY)

    def snapshot_input(self, u, p, work):
        self.snapshots.append(str(p))
        raise Snap('snapshot asked for %s' % p)


class FakeOuts:
    def __init__(self, d):
        self.d, self.items = Path(d), []

    def _scratch(self):
        w = Path(scratch_dir(dir=str(self.d)))
        return w


class Layout(unittest.TestCase):
    def setUp(self):
        old_umask = os.umask(0o022)   # the layout under test must not be group-writable, whatever the caller's umask (002 on the lab tree failed 3 tests)
        self.addCleanup(os.umask, old_umask)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.t = Path(tmp.name).resolve()
        original_lstat = Path.lstat

        def fixture_lstat(path):
            info = original_lstat(path)
            if path in self.t.parents:
                return types.SimpleNamespace(st_mode=info.st_mode & ~0o022, st_uid=0)
            return info

        # canon4.37.7.1: run() makes its process a child subreaper (PR_SET_CHILD_SUBREAPER, for the tool's orphans). Left on in
        # the unittest process, later suites' orphans come back here as zombies and still answer kill(pid, 0): the serve
        # lifecycle tests then fail (hosted check on #786 and on the release branch). Put it back after each test.
        self.addCleanup(lambda: __import__('ctypes').CDLL(None).prctl(36, 0, 0, 0, 0))
        patch = mock.patch.object(Path, 'lstat', fixture_lstat)
        patch.start()
        self.addCleanup(patch.stop)
        R = self.R = self.t / 'var/lib/frostline'
        self.rt = R / 'cache/runtimes/ios-26.5-23F77-arm64'
        (self.rt / 'RuntimeRoot/usr/bin').mkdir(parents=True)
        self.xmllint = self.rt / 'RuntimeRoot/usr/bin/xmllint'
        self.xmllint.write_bytes(MACHO)
        (R / 'machine.json').write_text(json.dumps({'runtime_base': {'path': str(self.rt)}}))
        self.prefix = R / 'dn-1/p'
        (self.prefix / 'runtime-resources/usr').mkdir(parents=True)
        os.symlink(str(self.rt / 'RuntimeRoot/usr/bin'), str(self.prefix / 'runtime-resources/usr/bin'))
        # something the service user can read and the member cannot (another member's app binary, say)
        self.secret = R / 'apps/other-member/Secret.app/Secret'
        self.secret.parent.mkdir(parents=True)
        self.secret.write_bytes(MACHO + b'OTHER MEMBER')
        self.stage = self.t / 'var/tmp/frostline-exec-1001/job'
        self.stage.mkdir(parents=True)
        self.mldr = self.t / 'mldr'
        self.mldr.write_text('#!/bin/sh\n')
        self.mldr.chmod(0o755)
        (R / 'frostline-agent').mkdir()
        self.users = FakeUsers(self.t)
        self.fl = types.SimpleNamespace(R=str(R), STATE=str(R / 'frostline-agent'), DEVICE='flb-u1001', USERS=self.users,
                                        MULTI=True, CALLER='flm1', GATED=False)
        self.seen = {}
        env = {'DYLD_ROOT_PATH': E.SYSTEM_ROOT + str(self.prefix / 'runtime-resources'), 'HOME': '/h', 'PATH': '/usr/bin'}
        for name, fn in (('device_session', lambda fl, up: {'prefix': str(self.prefix), 'id': 's1', 'app': {}}),
                         ('launch_record', lambda s: (env, str(self.mldr))), ('donor_pid', lambda prefix, mldr: None),
                         ('load_guard', lambda fl: types.SimpleNamespace(restrict=lambda outs: None))):
            p = mock.patch.object(E, name, fn); p.start(); self.addCleanup(p.stop)
        self.before_slot = None
        real_slot = E.slot

        def slot(statedir, timeout):   # the window between the classification and mldr: a member-controlled wait
            if self.before_slot:
                self.before_slot()
            return real_slot(statedir, timeout)
        p = mock.patch.object(E, 'slot', slot); p.start(); self.addCleanup(p.stop)

        class StopAtPopen(Exception):
            pass
        self.StopAtPopen = StopAtPopen

        def popen(argv, **kw):
            self.seen['argv'] = argv
            self.seen['real'] = os.path.realpath(argv[1])
            self.seen['bytes'] = Path(argv[1]).read_bytes()
            raise StopAtPopen()
        p = mock.patch.object(E.subprocess, 'Popen', popen); p.start(); self.addCleanup(p.stop)

    def args(self, program, maps=(), same=()):
        return types.SimpleNamespace(up=None, map=list(maps), same_path=list(same), same_path_rw=False, no_subst=False, env=[],
                                     program=program, args=['--version'], diag=None, cwd=None, tls_guard=False, timeout=30,
                                     umask=None, _snapshot_program=None, _program_snapshot_outputs=FakeOuts(self.t))

    def go(self, a):
        try:
            E.run(a, self.fl, {}, 1.0)
        except self.StopAtPopen:
            return 'exec'
        except E.ExecError as e:
            return 'refused: %s' % e
        return 'returned'

    def snapped(self, r):
        return r.startswith('refused: PROGRAM snapshot failed') and self.users.snapshots

    def test_runtime_tool_runs_without_snapshot_by_its_resolved_name(self):
        self.assertEqual(self.go(self.args('/usr/bin/xmllint')), 'exec')
        self.assertEqual(self.users.snapshots, [])
        self.assertEqual(self.seen['argv'][1], str(self.xmllint))   # no link left between the check and mldr

    def test_before_786_the_runtime_tool_was_refused(self):
        with mock.patch.object(E, 'runtime_base_roots', lambda fl: []):
            self.assertTrue(self.snapped(self.go(self.args('/usr/bin/xmllint'))))

    def test_F1a_mapped_link_into_the_runtime_takes_the_snapshot(self):
        os.symlink(str(self.xmllint), str(self.stage / 'xl'))
        self.assertTrue(self.snapped(self.go(self.args('{MAP}/xl', maps=[str(self.stage)]))))

    def test_F1c_link_retargeted_during_the_wait_never_runs_unsnapshotted(self):
        link = self.stage / 'xl'
        os.symlink(str(self.xmllint), str(link))

        def swap():
            os.unlink(str(link))
            os.symlink(str(self.secret), str(link))
        self.before_slot = swap
        r = self.go(self.args('{MAP}/xl', maps=[str(self.stage)]))
        self.assertTrue(self.snapped(r))
        self.assertNotIn('argv', self.seen)

    def test_F1d_same_path_guest_link_into_the_runtime_takes_the_snapshot(self):
        home = self.t / 'home/flm1/d'
        home.mkdir(parents=True)
        os.symlink(str(self.xmllint), str(home / 'xl'))
        self.assertTrue(self.snapped(self.go(self.args('/opt/x/xl', same=['%s=/opt/x' % home]))))

    def test_F1e_mapped_link_into_the_prefix_takes_the_snapshot(self):   # older than #786, closed by the same rule
        (self.prefix / 'bin').mkdir()
        (self.prefix / 'bin/tool').write_bytes(MACHO)
        os.symlink(str(self.prefix / 'bin/tool'), str(self.stage / 'pl'))
        self.assertTrue(self.snapped(self.go(self.args('{MAP}/pl', maps=[str(self.stage)]))))

    def test_runtime_looking_name_to_a_member_file_takes_the_snapshot(self):
        mine = self.t / 'home/flm1/tool'
        mine.parent.mkdir(parents=True, exist_ok=True)
        mine.write_bytes(MACHO)
        os.unlink(str(self.prefix / 'runtime-resources/usr/bin'))
        (self.prefix / 'runtime-resources/usr/bin').mkdir()
        os.symlink(str(mine), str(self.prefix / 'runtime-resources/usr/bin/xmllint'))
        self.assertTrue(self.snapped(self.go(self.args('/usr/bin/xmllint'))))

    def test_member_program_in_writable_prefix_requires_snapshot(self):
        (self.prefix / 'tmp').mkdir()
        program = self.prefix / 'tmp/tool'
        program.write_bytes(MACHO)
        self.assertTrue(self.snapped(self.go(self.args('/tmp/tool'))))
        self.assertEqual(self.users.snapshots, [str(program)])

    def test_view_program_on_readonly_mount_can_run(self):
        program = self.prefix / 'runtime-resources/usr/tool'
        program.write_bytes(MACHO)
        with mock.patch.object(E, 'readonly_runtime_view', return_value=True):
            self.assertEqual(self.go(self.args('/usr/tool')), 'exec')
        self.assertEqual(self.users.snapshots, [])
        self.assertEqual(self.seen['argv'][1], str(program))

    def test_dotdot_refused(self):
        self.assertTrue(self.go(self.args('/usr/bin/../../home/flm1/tool')).startswith('refused: PROGRAM must not contain'))

    def test_sibling_name_is_not_inside_a_root(self):
        sib = Path(str(self.rt) + '-x')
        sib.mkdir()
        (sib / 'm').write_bytes(MACHO)
        self.assertFalse(E.in_runtime(str(sib / 'm'), [str(self.rt)]))


if __name__ == '__main__':
    unittest.main()
