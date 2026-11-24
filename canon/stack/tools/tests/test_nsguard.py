"""lab 3 v142 (F1): frostline_nsguard.py refuses everything outside its one shape. Unprivileged unit tests of each refusal;
the root-only end-to-end case runs when the tests run as root (sudo python3 -m unittest ...) and is skipped otherwise.
Run: python3 -m unittest canon/stack/tools/tests/test_nsguard.py"""
import importlib.util
import json
import os
import pwd
import re
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from _scratch import scratch_dir

HELPER = Path(__file__).resolve().parents[1] / 'frostline_nsguard.py'
spec = importlib.util.spec_from_file_location('frostline_nsguard_t', HELPER)
ns = importlib.util.module_from_spec(spec)
sys.dont_write_bytecode = True
spec.loader.exec_module(ns)


N = iter(range(10 ** 6))


def env_file(d, data='{"PATH": "/usr/bin"}', mode=0o600, name=None):
    p = os.path.join(d, name or 'nsguard-env-%d-%08x.json' % (os.getpid(), next(N)))
    with open(p, 'w') as f:
        f.write(data)
    os.chmod(p, mode)
    return p


class Argv(unittest.TestCase):
    def refused(self, argv, why):
        with self.assertRaises(ns.Refused) as c:
            ns.parse_argv(argv)
        self.assertIn(why, str(c.exception))

    def test_shapes(self):
        self.refused([], 'usage')
        self.refused(['exec', '--', '/usr/bin/python3'], 'usage')
        self.refused(['run'], 'expected --')
        self.refused(['run', '/usr/bin/python3'], 'expected --')
        self.refused(['run', '--'], 'expected --')
        self.refused(['run', '--env-file'], 'absolute path')
        self.refused(['run', '--env-file', 'rel.json', '--', '/usr/bin/python3'], 'absolute path')
        self.refused(['run', '--other', 'x', '--', '/usr/bin/python3'], 'expected --')
        self.refused(['Tree', '--', '/usr/bin/python3'], 'usage')

    def test_program_allowlist(self):
        self.refused(['run', '--', '/bin/sh', '-c', 'id'], 'program not allowed')
        self.refused(['run', '--', 'python3'], 'program not allowed')
        self.refused(['run', '--', '/usr/bin/../bin/python3'], 'program not allowed')

    def test_program_must_be_root_owned(self):
        with mock.patch.object(ns.os, 'stat', return_value=os.stat_result((0o100777, 0, 0, 1, 0, 0, 0, 0, 0, 0))):
            self.refused(['run', '--', '/usr/bin/python3'], 'root-owned')
        with mock.patch.object(ns.os, 'stat', return_value=os.stat_result((0o100755, 0, 0, 1, 1000, 0, 0, 0, 0, 0))):
            self.refused(['run', '--', '/usr/bin/python3'], 'root-owned')

    def test_accepts(self):
        self.assertEqual(ns.parse_argv(['check']), ('check', None, None))
        if os.stat('/usr/bin/env').st_uid == 0:
            self.assertEqual(ns.parse_argv(['tree', '--', '/usr/bin/env', 'true']), ('tree', None, ['/usr/bin/env', 'true']))
        if os.stat('/usr/bin/python3').st_uid == 0:
            self.assertEqual(ns.parse_argv(['run', '--env-file', '/x.json', '--', '/usr/bin/python3', '-c', 'pass']),
                             ('run', '/x.json', ['/usr/bin/python3', '-c', 'pass']))


class Caller(unittest.TestCase):
    def refused(self, env, why):
        with mock.patch.dict(ns.os.environ, env, clear=True):
            with self.assertRaises(ns.Refused) as c:
                ns.caller()
        self.assertIn(why, str(c.exception))

    def test_refusals(self):
        self.refused({}, 'SUDO_UID')
        self.refused({'SUDO_UID': 'x', 'SUDO_GID': '1'}, 'SUDO_UID')
        self.refused({'SUDO_UID': '0', 'SUDO_GID': '0'}, 'root')
        self.refused({'SUDO_UID': '1000', 'SUDO_GID': '0'}, 'root')
        with mock.patch.object(ns.pwd, 'getpwuid', side_effect=KeyError):
            self.refused({'SUDO_UID': '4242', 'SUDO_GID': '4242'}, 'no passwd entry')


class EnvFile(unittest.TestCase):
    """REVIEW-7 N1: env files only from <runtime>/<uid>/frostline-nsguard (0700), deleted the moment they are open."""
    def setUp(self):
        self.rt = scratch_dir(self.addCleanup)
        self.uid = os.getuid()
        os.mkdir(os.path.join(self.rt, str(self.uid)), 0o700)
        self.d = os.path.join(self.rt, str(self.uid), ns.ENV_DIR)
        os.mkdir(self.d, 0o700)

    def read(self, path, uid=None):
        return ns.read_env_file(path, self.uid if uid is None else uid, runtime=self.rt)

    def refused(self, path, why, uid=None):
        with self.assertRaises(ns.Refused) as c:
            self.read(path, uid)
        self.assertIn(why, str(c.exception))

    def test_good_and_deleted(self):
        p = env_file(self.d)
        self.assertEqual(self.read(p), {'PATH': '/usr/bin'})
        self.assertFalse(os.path.exists(p))

    def test_deleted_even_when_refused(self):
        for kw, why in (({'data': 'not json'}, 'not JSON'), ({'mode': 0o644}, 'not 600'),
                        ({'data': '{"A": "%s"}' % ('x' * (ns.ENV_MAX + 1))}, 'larger than')):
            p = env_file(self.d, **kw)
            self.refused(p, why)
            self.assertFalse(os.path.exists(p), kw)

    def test_only_its_directory_and_name(self):
        other = scratch_dir(self.addCleanup)
        self.refused(env_file(other), 'env file must be')
        self.refused(env_file(self.d, name='env.json'), 'env file must be')
        self.refused(os.path.join(self.d, '..', ns.ENV_DIR, os.path.basename(env_file(self.d))), 'env file must be')

    def test_directory_mode_and_links(self):
        os.chmod(self.d, 0o755)
        self.refused(env_file(self.d), 'not mode 700')
        os.chmod(self.d, 0o700)
        os.rename(self.d, self.d + '.real')
        os.symlink(self.d + '.real', self.d)
        self.refused(env_file(self.d + '.real', name=None).replace('.real', ''), 'env file')

    def test_symlink(self):
        p = env_file(self.d)
        q = os.path.join(self.d, 'nsguard-env-1-0000abcd.json')
        os.symlink(p, q)
        self.refused(q, 'env file')
        self.assertTrue(os.path.exists(p))

    def test_not_regular(self):
        q = os.path.join(self.d, 'nsguard-env-1-0000fifo'.replace('fifo', 'f1f0') + '.json')
        os.mkfifo(q, 0o600)
        self.refused(q, 'not a regular file')

    def test_owner(self):
        self.refused(env_file(self.d), 'env file', uid=self.uid + 1)

    def test_links(self):
        p = env_file(self.d)
        os.link(p, os.path.join(self.d, 'hard'))
        self.refused(p, 'links')
        self.assertTrue(os.path.exists(p))

    def test_content(self):
        self.refused(env_file(self.d, data='["A=B"]'), 'object of strings')
        self.refused(env_file(self.d, data='{"A": 1}'), 'object of strings')
        self.refused(env_file(self.d, data='{"A=B": "c"}'), 'object of strings')
        self.refused(env_file(self.d, data='{"": "c"}'), 'object of strings')

    def test_missing(self):
        self.refused(os.path.join(self.d, 'nsguard-env-1-00000000.json'), 'env file')


class Precreate(unittest.TestCase):
    def test_view_created_0700_once(self):
        with tempfile.TemporaryDirectory() as st:
            self.assertEqual(ns.precreate(st, os.getuid(), os.getgid()), ['view', 'control-socket', 'core-io'])
            self.assertEqual(oct(os.stat(os.path.join(st, 'view')).st_mode & 0o777), '0o700')
            # made before a tree starts, so a device started first is still hidden from it (REVIEW-1422 M1)
            self.assertEqual(oct(os.stat(os.path.join(st, 'control-socket')).st_mode & 0o777), '0o700')
            self.assertEqual(os.stat(os.path.join(st, 'core-io')).st_mode & 0o777, 0o700)
            self.assertEqual(ns.precreate(st, os.getuid(), os.getgid()), [])

    def test_core_io_is_published_with_final_mode(self) -> None:
        with tempfile.TemporaryDirectory() as state:
            before = os.umask(0o777)
            try:
                ns.precreate(state, os.getuid(), os.getgid())
                state_info = (Path(state) / 'core-io').stat()
                self.assertEqual(stat.S_IMODE(state_info.st_mode), 0o700)
                self.assertEqual((state_info.st_uid, state_info.st_gid), (os.getuid(), os.getgid()))
            finally:
                self.assertEqual(os.umask(before), 0o777)

    @unittest.skipUnless(os.geteuid() == 0, 'requires switching effective uid and gid')
    def test_creation_syscall_uses_service_credentials(self) -> None:
        nobody = pwd.getpwnam('nobody')
        uid, gid = nobody.pw_uid, nobody.pw_gid
        with tempfile.TemporaryDirectory() as state:
            os.chown(state, uid, gid)
            mkdir = os.mkdir

            def observe(name: str, mode: int, *, dir_fd: int) -> None:
                self.assertEqual((os.geteuid(), os.getegid()), (uid, gid))
                mkdir(name, mode, dir_fd=dir_fd)
                created = os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
                self.assertEqual((created.st_uid, created.st_gid), (uid, gid))
                self.assertEqual(stat.S_IMODE(created.st_mode), 0o700)

            with mock.patch.object(ns.os, 'mkdir', side_effect=observe):
                ns.precreate(state, uid, gid)
            self.assertEqual(os.geteuid(), 0)

    def test_creation_sets_credentials_before_mkdir(self) -> None:
        with tempfile.TemporaryDirectory() as state:
            calls = mock.Mock()
            calls.seteuid.side_effect = os.seteuid
            calls.setegid.side_effect = os.setegid
            calls.mkdir.side_effect = os.mkdir
            with mock.patch.object(ns.os, 'seteuid', calls.seteuid), \
                    mock.patch.object(ns.os, 'setegid', calls.setegid), \
                    mock.patch.object(ns.os, 'mkdir', calls.mkdir), \
                    mock.patch.object(ns.os, 'chown', calls.chown):
                ns.precreate(state, os.getuid(), os.getgid(), names=('core-io',))
            self.assertEqual([call[0] for call in calls.mock_calls],
                             ['setegid', 'seteuid', 'mkdir', 'seteuid', 'setegid'])

    def test_noncanonical_state_configuration_is_refused(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / 'state-config'
            config.write_text('/absolute/../redirected')
            trusted = mock.Mock(st_uid=0, st_mode=stat.S_IFREG | 0o644)
            with mock.patch.object(ns, 'STATE_FILE', str(config)), \
                    mock.patch.object(ns.os, 'lstat', return_value=trusted), \
                    mock.patch.object(ns.os.path, 'realpath', return_value='/redirected'), \
                    self.assertRaisesRegex(ns.Refused, 'canonical'):
                ns.state_root()

    def test_missing_state_directory_refuses_precreation(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(ns.Refused, 'cannot pin state directory'):
                ns.precreate(str(Path(directory) / 'missing'), os.getuid(), os.getgid())

    def test_foreign_state_untouched(self):
        with tempfile.TemporaryDirectory() as st:
            with self.assertRaises(ns.Refused):
                ns.precreate(st, os.getuid() + 1, os.getgid())
            self.assertFalse(os.path.exists(os.path.join(st, 'view')))


class SudoersInvariant(unittest.TestCase):
    """REVIEW-7 N3: tree mode keeps sudo usable for unguarded in-tree processes. The invariant (frostline_nsguard.py's
    docstring) was checked for exactly these helpers; a new sudoers entry must be checked against it and added here."""
    def test_install_sh_entries_are_the_checked_set(self):
        sh = (HELPER.parents[1] / 'kit/install.sh').read_text()
        # review 19: the service account's line is built from svc_rule, so the invariant reads that definition
        line = next(l for l in sh.splitlines() if 'svc_rule=' in l)
        got = sorted(set(re.findall(r'\$PREFIX/(stack/tools/[A-Za-z0-9_.]+)', line)))
        self.assertEqual(got, sorted(ns.SUDO_HELPERS))

    def test_tree_mode_never_unmounts(self):
        src = HELPER.read_text()
        self.assertNotIn('umount', src.split('"""', 2)[2])


class Targets(unittest.TestCase):
    def test_hide_list_is_fixed(self):
        h = ns.hide_list(999, '/var/lib/frostline', '/var/lib/frostline')
        paths = [os.path.join(b, *p) for _, b, p, _ in h]
        self.assertIn('/run/user/999', paths)
        self.assertIn('/run/dbus', paths)
        self.assertIn('/run/frostline', paths)   # the core's socket is never reachable from a guarded tree
        self.assertIn('/var/lib/frostline/dispatch', paths)
        self.assertIn('/var/lib/frostline/control-socket', paths)   # every device's control socket (REVIEW-1422 M1)
        self.assertTrue(all('..' not in x for x in paths))

    def test_hide_makes_the_core_directory_before_masking(self) -> None:
        calls = []
        lc = mock.Mock()
        lc.unshare.return_value = 0
        lc.mount.return_value = 0
        with mock.patch.object(ns.os, 'mkdir', side_effect=lambda p, m: calls.append(('mkdir', p))), \
                mock.patch.object(ns, 'open_target', side_effect=lambda b, p, o, d, **kw: calls.append(('open', os.path.join(b, *p))) or None):
            ns.hide(lc, 999, None, None)
        self.assertEqual(calls[0], ('mkdir', '/run/frostline'))
        self.assertIn(('open', '/run/frostline'), calls)

    def test_private_core_io_is_masked_by_a_read_only_empty_mount(self) -> None:
        lc = mock.Mock()
        lc.unshare.return_value = 0
        lc.mount.return_value = 0
        uid, gid = os.getuid(), os.getgid()
        with tempfile.TemporaryDirectory() as state:
            ns.precreate(state, uid, gid)
            original = ns.open_target

            def open_core_io(base: str, parts: tuple[str, ...], owner: int | None, is_dir: bool, *, mandatory: bool = False) -> int | None:
                if base == state and parts == ('core-io',):
                    return original(base, parts, owner, is_dir, mandatory=mandatory)
                return None

            with mock.patch.object(ns.os, 'mkdir'), mock.patch.object(ns, 'open_target', side_effect=open_core_io):
                hidden = ns.hide(lc, uid, None, state)
            self.assertEqual(hidden, [os.path.join(state, 'core-io')])
        source, _, fs_type, flags, options = lc.mount.call_args.args
        self.assertEqual(source, b'frostline-nsguard')
        self.assertEqual(fs_type, b'tmpfs')
        self.assertTrue(flags & ns.MS_RDONLY)
        self.assertIn(b'nr_inodes=2', options)

    def test_mandatory_targets_never_skip_a_bad_directory(self) -> None:
        lc = mock.Mock()
        lc.unshare.return_value = 0
        lc.mount.return_value = 0
        uid, gid = os.getuid(), os.getgid()
        for fault in ('missing', 'link', 'file', 'mode', 'owner'):
            with self.subTest(fault=fault), tempfile.TemporaryDirectory() as state:
                ns.precreate(state, uid, gid)
                core_io = Path(state) / 'core-io'
                if fault == 'mode':
                    core_io.chmod(0o755)
                elif fault != 'owner':
                    core_io.rmdir()
                    if fault == 'link':
                        core_io.symlink_to(Path(state) / 'view')
                    elif fault == 'file':
                        core_io.touch()
                expected_uid = uid + 1 if fault == 'owner' else uid
                with mock.patch.object(ns.os, 'mkdir'), \
                        mock.patch.object(ns, 'hide_list', return_value=[('dir', state, ('core-io',), expected_uid)]), \
                        self.assertRaises(ns.Refused):
                    ns.hide(lc, uid, None, state)

    def test_open_target_refuses_links_and_foreign_owner(self):
        with tempfile.TemporaryDirectory() as d:
            os.mkdir(os.path.join(d, 'real'))
            os.symlink(os.path.join(d, 'real'), os.path.join(d, 'link'))
            self.assertIsNone(ns.open_target(d, ('link',), os.getuid(), True))
            self.assertIsNone(ns.open_target(d, ('real',), os.getuid() + 1, True))
            fd = ns.open_target(d, ('real',), os.getuid(), True)
            self.assertIsNotNone(fd)
            os.close(fd)
            with self.assertRaises(ns.Refused):
                ns.open_target(d, ('..',), None, True)


class Main(unittest.TestCase):
    def test_not_root(self):
        if os.getuid() == 0:
            self.skipTest('running as root')
        with mock.patch.dict(ns.os.environ, {'SUDO_UID': '1000', 'SUDO_GID': '1000'}):
            self.assertEqual(ns.main(['run', '--', '/usr/bin/python3', '-c', 'pass']), 2)

    def test_bad_argv_exit_2(self):
        self.assertEqual(ns.main(['run', '--', '/bin/sh']), 2)
        self.assertEqual(ns.main(['bogus']), 2)


@unittest.skipUnless(os.getuid() == 0 and sys.platform.startswith('linux'), 'root-only end-to-end case')
class EndToEnd(unittest.TestCase):
    def test_tree_keeps_nnp_off(self):
        nobody = pwd.getpwnam('nobody')
        env = dict(os.environ, SUDO_UID=str(nobody.pw_uid), SUDO_GID=str(nobody.pw_gid))
        code = ('s=open("/proc/self/status").read();print(s.split("NoNewPrivs:")[1].split()[0],'
                '" ".join(l.split()[0]+l.split()[1] for l in s.splitlines() if l.startswith("Cap")))')
        p = subprocess.run([sys.executable, '-B', str(HELPER), 'tree', '--', '/usr/bin/python3', '-c', code], env=env,
                           capture_output=True, text=True, timeout=30, cwd='/')
        self.assertEqual(p.returncode, 0, p.stderr)
        nnp, caps = p.stdout.split(' ', 1)
        self.assertEqual(nnp, '0')
        for c in caps.split():
            if not c.startswith('CapBnd'):
                self.assertTrue(c.endswith('0000000000000000'), caps)

    def test_drop_and_hide(self):
        nobody = pwd.getpwnam('nobody')
        code = ('import os,json;s=open("/proc/self/status").read();'
                'print(json.dumps({"ids":[os.getresuid(),os.getresgid(),os.getgroups()],'
                '"caps":[l.split()[1] for l in s.splitlines() if l.startswith("Cap")],'
                '"nnp":s.split("NoNewPrivs:")[1].split()[0]}))')
        env = dict(os.environ, SUDO_UID=str(nobody.pw_uid), SUDO_GID=str(nobody.pw_gid))
        p = subprocess.run([sys.executable, '-B', str(HELPER), 'run', '--', '/usr/bin/python3', '-c', code], env=env,
                           capture_output=True, text=True, timeout=30, cwd='/')
        self.assertEqual(p.returncode, 0, p.stderr)
        r = json.loads(p.stdout)
        u, g = nobody.pw_uid, nobody.pw_gid
        self.assertEqual(r['ids'], [[u, u, u], [g, g, g], []])
        self.assertTrue(all(int(c, 16) == 0 for c in r['caps']), r['caps'])
        self.assertEqual(r['nnp'], '1')


if __name__ == '__main__':
    unittest.main()
