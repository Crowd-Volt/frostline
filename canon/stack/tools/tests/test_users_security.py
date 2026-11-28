"""lab 4 L4-0228..L4-0230: the #438 security review (C1-C3, H1-H4, M1-M3, L1-L2), one test class per finding. Each of the
review's PoCs (test_poc.py) is here inverted: it must now fail to work. CLI-level checks run frostline.py in a child with
multi-user mode switched on (frostline_users patched in the child) and SUDO_USER naming a member, as sudo would.
Run: python3 -m unittest canon/stack/tools/tests/test_users_security.py"""
import contextlib
import importlib.util
import json
import os
import pwd
import subprocess
import sys
import tempfile
import textwrap
import unittest
from collections.abc import Generator
from pathlib import Path
from unittest import mock

from _scratch import scratch_dir

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
sys.dont_write_bytecode = True
import frostline_users as U  # noqa: E402

spec = importlib.util.spec_from_file_location('frostline_client_sec', HERE / 'frostline_client_main.py')
FCL = importlib.util.module_from_spec(spec)
spec.loader.exec_module(FCL)

from owner_store_fake import FakeOwners, owner_store  # noqa: E402

ACTIVE_OWNERS = []   # the FakeOwners of the running StateCase, handed to the CLI subprocess through T_OWNERS


@contextlib.contextmanager
def cli_owner_store() -> Generator[FakeOwners]:
    """owner_store() whose rows cli() also hands to its child process (the child's own changes do not come back)"""
    with owner_store() as owners:
        ACTIVE_OWNERS.append(owners)
        try:
            yield owners
        finally:
            ACTIVE_OWNERS.remove(owners)

ME = pwd.getpwuid(os.geteuid()).pw_name
ADMINS = ('carol',)
SHIM = textwrap.dedent('''
    import json, os, runpy, sys
    sys.path.insert(0, %r)
    sys.dont_write_bytecode = True
    import frostline_users as U
    U.multi_user = lambda: True
    sys.path.insert(0, %r)
    import owner_store_fake, session_store_fake
    _fake = owner_store_fake.FakeOwners()   # the parent's recorded owners; the core's store is not running under test
    _fake.rows = {(k, n): o for k, n, o in json.loads(os.environ.get('T_OWNERS', '[]'))}
    U.owner_call = _fake.call
    import atexit
    atexit.register(lambda: open(os.environ['T_OWNERS_OUT'], 'w').write(json.dumps([[k, n, o] for (k, n), o in _fake.rows.items()])))
    U.members = lambda: json.loads(os.environ.get('T_MEMBERS', '[]'))
    U.read_actor = lambda: (os.environ.get('SUDO_USER') or 'frostline', not os.environ.get('SUDO_USER'))
    U.is_admin = lambda u: u is None or u == 'root' or u in %r
    if os.environ.get('T_STAGE'):   # lab 4 L4-0233: the member's stage roots (test accounts do not exist on the test box)
        from pathlib import Path
        U.stage_roots = lambda u: [Path(x) for x in json.loads(os.environ['T_STAGE'])]
        U.user_uid = lambda u: os.getuid()
    if os.environ.get('T_HIDE_HOST_PROCS'):   # the launch preflight reads every /proc/N/comm for a process named mldr: not the box's
        _listdir = os.listdir
        os.listdir = lambda p='.': [str(os.getpid())] if str(p) == '/proc' else _listdir(p)
    sys.argv = ['frostline.py'] + json.loads(os.environ['T_ARGV'])
    runpy.run_path(%r, run_name='__main__')
''') % (str(HERE), str(Path(__file__).resolve().parent), ADMINS, str(HERE / 'frostline.py'))


def cli(args, caller='flalice', state=None, members=(), extra_env=None, stdin=''):
    """run frostline.py as the service user for CALLER on a multi-user box; (exit status, last JSON line or {}, stdout)"""
    env = {k: v for k, v in os.environ.items() if not k.startswith(('FROSTLINE_', 'SUDO_'))}
    env.update(FROSTLINE_HOME=str(state), FROSTLINE_STATE=str(state), FROSTLINE_OUTPUT='json', T_ARGV=json.dumps(args),
               T_MEMBERS=json.dumps(list(members)), OS_ACTIVITY_MODE='disable',
               T_OWNERS=json.dumps([[k, n, o] for (k, n), o in (ACTIVE_OWNERS[-1].rows.items() if ACTIVE_OWNERS else [])]))
    if caller:
        env['SUDO_USER'] = caller
    env['FL_FAKE_SESSIONS'] = os.environ.get('FL_FAKE_SESSIONS') or str(Path(str(state)) / 'fake-sessions.json')   # the child shares the session store
    env.update(extra_env or {})
    with tempfile.TemporaryDirectory() as out_dir:
        env['T_OWNERS_OUT'] = os.path.join(out_dir, 'owners.json')
        p = subprocess.run([sys.executable, '-B', '-c', SHIM], env=env, input=stdin, capture_output=True, text=True, timeout=120)
        if ACTIVE_OWNERS and os.path.exists(env['T_OWNERS_OUT']):   # what the child recorded or cleared comes back to the parent's store
            ACTIVE_OWNERS[-1].rows.clear()
            ACTIVE_OWNERS[-1].rows.update({(k, n): o for k, n, o in json.loads(open(env['T_OWNERS_OUT']).read())})
    last = {}
    for line in reversed(p.stdout.strip().splitlines()):
        try:
            last = json.loads(line)
            break
        except ValueError:
            continue
    return p.returncode, last, p.stdout + p.stderr


class StateCase(unittest.TestCase):
    def setUp(self):
        if os.geteuid() == 0:
            self.skipTest('the CLI treats root as no caller')
        self.td = tempfile.TemporaryDirectory()
        self.state = Path(self.td.name)
        os.environ['FL_FAKE_SESSIONS'] = str(self.state / 'fake-sessions.json')
        self.addCleanup(os.environ.pop, 'FL_FAKE_SESSIONS', None)
        (self.state / 'frostline-agent' / 'devices').mkdir(parents=True)
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        self.owners = stack.enter_context(cli_owner_store())

    def tearDown(self):
        self.td.cleanup()

    def device(self, name, owner=None):
        d = self.state / 'frostline-agent' / 'devices' / name
        d.mkdir(parents=True, exist_ok=True)
        if owner:
            U.claim(d, owner)
        return d


class C1ScoreboardFlow(StateCase):
    """C1: `flow X.json` picked a run.py from the flow's own parent folders and ran it as the service user, with GATED inherited"""

    def test_planted_runner_never_runs(self):
        evil = self.state / 'evil'
        (evil / 'flows').mkdir(parents=True)
        marker = self.state / 'pwned'
        (evil / 'run.py').write_text('open(%r, "w").write("x")\n' % str(marker))
        (evil / 'flows' / 'a.json').write_text('{}')
        rc, out, _ = cli(['flow', str(evil / 'flows' / 'a.json')], state=self.state)
        self.assertFalse(marker.exists(), 'a planted run.py ran as the service user')
        self.assertEqual(out.get('error'), 'removed')
        self.assertIn('Run it yourself', out.get('message', ''))
        rc, out, _ = cli(['--device', 'flbob', 'flow', str(evil / 'flows' / 'a.json')], state=self.state)
        self.assertFalse(marker.exists())
        self.assertEqual(out.get('error'), 'removed')


class C2SetupUpdate(StateCase):
    """C2: members ran `setup --base-layer-module FILE` (exec_module as the service user), `setup --force` and `update`"""

    def test_member_setup_and_update_refused(self):
        marker = self.state / 'pwned'
        mod = self.state / 'evil.py'
        mod.write_text('open(%r, "w").write("x")\n' % str(marker))
        for args in (['setup', '--base-layer-module', str(mod)], ['setup', '--force'], ['setup'],
                     ['update', '--from', str(mod)], ['update', '--rollback']):
            rc, out, _ = cli(args, state=self.state)
            self.assertEqual(rc, 2, args)
            self.assertEqual(out.get('error'), 'permission', args)
        self.assertFalse(marker.exists())

    def test_look_only_allowed(self):
        self.assertIsNone(U.setup_check('setup', ['--status', '--json'], 'flalice'))
        self.assertIsNone(U.setup_check('setup', ['--list'], 'flalice'))
        self.assertIsNone(U.setup_check('update', ['--list'], 'flalice'))
        self.assertIsNotNone(U.setup_check('setup', ['--status', '--force'], 'flalice'))
        with mock.patch.object(U, 'is_admin', lambda u: u in ADMINS):
            self.assertIsNone(U.setup_check('setup', ['--force'], 'carol'))
        self.assertIsNone(U.setup_check('setup', ['--force'], None))


class C3ExecPaths(StateCase):
    """C3: exec --map reached any folder the service user can; exec/test --headless skipped DEVICE_RE (--device ../../x)"""

    def test_device_name_checked_before_exec(self):
        evil = self.state / 'x'
        evil.mkdir()
        U.claim(evil, 'flalice')
        for args in (['--device', '../../x', 'exec', '--check'], ['--device', '../x', 'test', '--headless', 'y.xctest'],
                     ['--device', '../x', 'status']):
            rc, out, _ = cli(args, state=self.state)
            self.assertEqual(out.get('error'), 'usage', args)
            self.assertIn('device must match', out.get('message', ''))
        rc, out, _ = cli(['exec', '--check'], state=self.state, extra_env={'FROSTLINE_DEVICE': '../../x'})
        self.assertEqual(out.get('error'), 'usage')

    def test_map_only_inside_own_stage(self):
        import frostline_exec as E
        uid = os.getuid()
        mine = Path('/var/tmp/frostline-exec-%d' % uid)
        made = not mine.exists()
        mine.mkdir(mode=0o711, exist_ok=True)
        inside = None
        try:
            inside = Path(scratch_dir(self.addCleanup, dir=str(mine)))
            fl = mock.Mock(MULTI=True, CALLER=ME, USERS=mock.Mock(is_admin=lambda u: False,
                                                                     path_allowed=lambda p, u: U.path_allowed(p, u)))
            with mock.patch.object(U, 'is_admin', lambda u: False):
                for spec in (str(self.state), '%s:/w' % self.state, '/var/lib:/w', '%s/../../..%s' % (inside, self.state)):
                    a = mock.Mock(map=[spec], same_path=[], same_path_rw=False)
                    with self.assertRaises(E.ExecError, msg=spec):
                        E.member_paths(a, fl)
                E.member_paths(mock.Mock(map=['%s:/w' % inside], same_path=[], same_path_rw=False), fl)
                E.member_paths(mock.Mock(map=[], same_path=[str(self.state)], same_path_rw=False), fl)   # read-only: allowed
                with self.assertRaises(E.ExecError):
                    E.member_paths(mock.Mock(map=[], same_path=[str(self.state)], same_path_rw=True), fl)
                link = inside / 'out'
                link.symlink_to(self.state)
                with self.assertRaises(E.ExecError):   # a link in the stage that leads out
                    E.member_paths(mock.Mock(map=[str(link)], same_path=[], same_path_rw=False), fl)
            admin = mock.Mock(MULTI=True, CALLER='carol', USERS=mock.Mock(is_admin=lambda u: True))
            E.member_paths(mock.Mock(map=[str(self.state)], same_path=[], same_path_rw=True), admin)
        finally:
            import shutil
            if inside:
                shutil.rmtree(inside, ignore_errors=True)
            if made:
                shutil.rmtree(mine, ignore_errors=True)


class H1HiddenCommands(StateCase):
    """H1: `_*`, prewarm and ls-prep skipped the gate; `_scrub` could strip another member's owner.json"""

    def test_poc_inverted_hidden_commands_are_gated(self):
        with tempfile.TemporaryDirectory() as d:
            dd = Path(d) / 'devices' / 'bob'
            self.owners.claim(dd, 'bob')
            with mock.patch.object(U, 'is_admin', return_value=False):
                for cmd in ('_scrub', '_supervise', '_views-gc', '_cache-build', 'prewarm', 'ls-prep'):
                    self.assertIsNotNone(U.device_check(cmd, 'bob', dd, 'alice', True, False), cmd)
                for cmd in ('_supervise', '_views-gc', '_cache-build', '_cache-kick', '_warm-wait', '_order-check', 'prewarm', 'ls-prep'):
                    self.assertIsNotNone(U.hidden_check(cmd, 'alice'), cmd)
                self.assertIsNone(U.hidden_check('_shot', 'alice'))
                self.assertIsNone(U.hidden_check('_scrub', 'alice'))
            self.assertIsNone(U.hidden_check('_cache-build', None))

    def test_member_cannot_run_runtime_commands(self):
        self.device('flbob', 'flbob')
        for args in (['_views-gc'], ['_cache-build'], ['prewarm'], ['ls-prep'], ['_supervise', 'x']):
            rc, out, _ = cli(args, state=self.state)
            self.assertEqual(out.get('error'), 'permission', args)

    def test_scrub_cannot_touch_another_members_owner_or_runs(self):
        bob = self.device('flbob', 'flbob')
        before = dict(self.owners.rows)
        other_run = self.state / 'runs' / 'bob-run'
        other_run.mkdir(parents=True)
        U.claim(other_run, 'flbob')
        (other_run / 'stderr.log').write_text('flbob secret\n')
        mine = self.state / 'runs' / 'alice-run'
        mine.mkdir(parents=True)
        U.claim(mine, 'flalice')
        (mine / 'stderr.log').write_text('value hunter2\n')
        req = json.dumps({'paths': [str(bob / 'owner.json'), str(bob), str(other_run), str(mine)], 'values': ['flbob', 'hunter2']})
        rc, out, _ = cli(['_scrub'], state=self.state, stdin=req)
        self.assertEqual({k: v for k, v in self.owners.rows.items() if k[1] == 'flbob'}, {k: v for k, v in before.items() if k[1] == 'flbob'})
        self.assertEqual(U.read_owner(bob), 'flbob')
        self.assertIn('flbob', (other_run / 'stderr.log').read_text())
        self.assertEqual(sorted(out.get('refused')), sorted([str(bob / 'owner.json'), str(bob), str(other_run)]))
        self.assertNotIn('hunter2', (mine / 'stderr.log').read_text())   # the member's own run is still scrubbed
        self.assertEqual(U.read_owner(mine), 'flalice')                    # and its owner is never rewritten

    def test_poc_inverted_scrubbed_owner_is_not_claimable_by_default_name(self):
        with tempfile.TemporaryDirectory() as d:
            dd = Path(d) / 'devices' / 'bob'
            self.owners.rows[('device', 'bob')] = '<redacted>'   # a scrubbed record is not a name anyone can claim by default
            with mock.patch.object(U, 'is_admin', return_value=False), mock.patch.object(U, 'members', lambda: ['alice', 'bob']):
                self.assertIsNotNone(U.device_check('up', 'bob', dd, 'alice', False, False))



class H3StagePermissions(unittest.TestCase):
    """H3/M2: stages were world-readable (inputs) or world-writable (outputs); a flow's folder was copied whole, secrets and home"""

    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.src = Path(self.td.name) / 'proj'
        self.src.mkdir()
        (self.src / 'login.yaml').write_text('appId: x\n---\n- launchApp\n')
        (self.src / 'secrets.env').write_text('PW=hunter2\n')
        os.chmod(self.src / 'secrets.env', 0o600)
        (self.src / 'sub').mkdir()
        (self.src / 'sub' / 'k').write_text('key')
        os.chmod(self.src / 'sub' / 'k', 0o600)
        self.stages = []

    def tearDown(self):
        import shutil
        for d in self.stages:
            shutil.rmtree(d, ignore_errors=True)
        self.td.cleanup()

    def test_flow_stage_is_private_and_skips_secrets(self):
        staged, d = FCL.stage_copy(self.src, skip_private=True)
        self.stages.append(d)
        self.assertTrue((staged / 'login.yaml').is_file())
        self.assertFalse((staged / 'secrets.env').exists(), 'a mode-600 file was staged')
        self.assertFalse((staged / 'sub' / 'k').exists())
        for p in [d, staged, staged / 'login.yaml', staged / 'sub']:
            self.assertEqual(os.lstat(p).st_mode & 0o007, 0, '%s is open to other accounts' % p)

    def test_home_is_never_staged_whole(self):
        with self.assertRaises(PermissionError):
            FCL.stage_copy(Path.home(), skip_private=True)
        with self.assertRaises(PermissionError):
            FCL.stage_copy(Path('/'), skip_private=True)

    def test_output_stage_not_world_writable(self):
        d = FCL.private_stage()
        self.stages.append(d)
        self.assertEqual(os.lstat(d).st_mode & 0o077 if FCL._svc_uid() in (None, os.getuid()) else os.lstat(d).st_mode & 0o007, 0)

    def test_acl_grants_only_the_service_user(self):
        if FCL._svc_uid() in (None, os.getuid()):
            other = next((p for p in pwd.getpwall() if p.pw_uid not in (0, os.getuid())), None)
            if other is None:
                self.skipTest('no second account')
            FCL._ACL['svc'] = other.pw_uid
        d = FCL.private_stage()
        self.stages.append(d)
        try:
            raw = os.getxattr(d, FCL.ACL_ACCESS)
        except OSError:
            self.skipTest('no POSIX ACLs on /var/tmp here')
        import struct
        ents = [struct.unpack('<HHI', raw[4 + 8 * i:12 + 8 * i]) for i in range((len(raw) - 4) // 8)]
        users = {i for t, _, i in ents if t == 2}
        self.assertEqual(users, {FCL._svc_uid()})
        self.assertIn((0x20, 0, 0xFFFFFFFF), ents)   # other: nothing
        self.assertEqual(os.lstat(d).st_mode & 0o007, 0)

    def test_no_world_modes_left_in_client(self):
        src = (HERE / 'frostline_client_main.py').read_text()
        body = src[:src.index('def share(')] + src[src.index('def share_tree('):]
        self.assertNotIn('0o777', body)
        self.assertNotIn("os.chmod(d, 0o755)", body)


class M1PlotLink(unittest.TestCase):
    """M1: the motion --plot copy-back followed a link planted in the stage"""

    def test_copy_nofollow_refuses_links_and_specials(self):
        with tempfile.TemporaryDirectory() as t:
            t = Path(t)
            secret = t / 'id_ed25519'
            secret.write_text('PRIVATE')
            (t / 'curve.png').symlink_to(secret)
            with self.assertRaises(OSError):
                FCL._copy_nofollow(t / 'curve.png', t / 'out.png')
            self.assertFalse((t / 'out.png').exists() and (t / 'out.png').read_text() == 'PRIVATE')
            (t / 'real.png').write_bytes(b'\x89PNG')
            FCL._copy_nofollow(t / 'real.png', t / 'ok.png')
            self.assertEqual((t / 'ok.png').read_bytes(), b'\x89PNG')

    def test_copy_back_reports_links_without_following(self):
        with tempfile.TemporaryDirectory() as t:
            t = Path(t)
            st, out = t / 'stage', t / 'out'
            st.mkdir()
            (t / 'secret').write_text('PRIVATE')
            (st / 'x.png').symlink_to(t / 'secret')
            (st / 'y.txt').write_text('ok')
            self.assertTrue(FCL.copy_back(st, out))
            self.assertFalse((out / 'x.png').exists())
            self.assertEqual((out / 'y.txt').read_text(), 'ok')


class M3EnvFile(StateCase):
    """M3: `flow --env-file PATH` from a caller was checked against the service user (any service-user mode-600 file)"""

    def test_caller_env_file_path_refused(self):
        f = self.state / 'fixture.env'
        f.write_text('PW=hunter2\n')
        os.chmod(f, 0o600)
        stage = self.state / 'stage'
        stage.mkdir()
        y = stage / 't.yaml'   # L4-0233: a member's flow file must be in their stage (N6)
        y.write_text('appId: x\n---\n- assertVisible: "${PW}"\n')
        rc, out, text = cli(['flow', str(y), '--env-file', str(f), '--dry-run'], state=self.state,
                            extra_env={'T_STAGE': json.dumps([str(stage)])})
        self.assertEqual(out.get('error'), 'usage')
        self.assertIn('--env-file -', out.get('message', ''))
        self.assertNotIn('hunter2', text)


class H4Names(StateCase):
    """H4: data and ownership keyed on a folded 16-character name (collisions); another member's default name was claimable"""

    def test_poc_inverted_collisions_get_distinct_names(self):
        accounts = {'bob.smith': 2001, 'bob_smith': 2002, 'christophersmith1': 2003, 'christophersmith2': 2004}
        fake = lambda n: mock.Mock(pw_uid=accounts[n])   # noqa: E731
        with mock.patch.object(U.pwd, 'getpwnam', fake):
            ms = list(accounts)
            names = {m: U.default_device(m, ms) for m in ms}
        self.assertEqual(len(set(names.values())), 4, names)
        for n in names.values():
            self.assertRegex(n, '^%s$' % U.DEVICE_RE)
        self.assertEqual(U.default_device('alice', ['alice', 'bob']), 'alice')   # no collision: unchanged

    def test_poc_inverted_unclaimed_default_of_other_member_is_reserved(self):
        with tempfile.TemporaryDirectory() as d:
            with mock.patch.object(U, 'is_admin', lambda u: u in ADMINS), mock.patch.object(U, 'members', lambda: ['alice', 'bob', 'carol']):
                self.assertIsNotNone(U.device_check('up', 'bob', Path(d) / 'bob', 'alice', False, False))
                self.assertIsNotNone(U.device_check('data', 'bob', Path(d) / 'bob', 'alice', False, False, sub='clear'))
                self.assertIsNone(U.device_check('up', 'alice', Path(d) / 'alice', 'alice', False, False))
                self.assertIsNone(U.device_check('up', 'bob', Path(d) / 'bob', 'carol', False, True))   # admin --force
                self.assertIsNotNone(U.device_check('up', 'shared1', Path(d) / 'shared1', 'alice', False, False))   # DOGFOOD-1 #3
                self.assertIsNone(U.device_check('up', 'shared1', Path(d) / 'shared1', 'carol', False, False))   # admin

    def test_app_data_is_keyed_on_the_account(self):
        src = (HERE / 'frostline_core.py').read_text()
        i = src.index('def app_data_device(')
        body = src[i:src.index('\ndef ', i + 10)]
        self.assertIn("who = owner if owner and OWNER_FORCE and USERS.is_admin(CALLER) else CALLER", body)   # only an admin's --force reaches the owner's data
        self.assertIn("return '@' + who", body)   # the default device keeps the account key; the others add '@' + device (test_app_data_per_device.py)
        self.assertNotRegex('@x', '^%s$' % U.DEVICE_RE)   # '@' never starts a device name: no account/device collision
        bob = self.device('bob', 'bob')
        (self.state / 'appdata' / '@bob' / 'com.x').mkdir(parents=True)
        (self.state / 'appdata' / '@flalice' / 'com.y').mkdir(parents=True)
        rc, out, _ = cli(['data', 'list'], state=self.state, members=['flalice', 'bob'])
        self.assertEqual([r['device'] for r in out.get('data', [])], ['@flalice'])
        rc, out, _ = cli(['--device', 'bob', 'data', 'clear', '--all'], state=self.state, members=['flalice', 'bob'])
        self.assertEqual(out.get('error'), 'permission')
        self.assertTrue((self.state / 'appdata' / '@bob' / 'com.x').is_dir())
        self.assertTrue(bob.is_dir())


class L1Slots(unittest.TestCase):
    """L1: FROSTLINE_DEVICE_SLOTS (kept by sudo) let a member shrink everyone's CPU blocks"""

    def test_slots_clamped_for_members(self):
        src = (HERE / 'frostline_commands/up_effects.py').read_text()
        self.assertRegex(src, r'if host\.MULTI and not host\.USERS\.is_admin\(\s*host\.CALLER\s*\):')
        self.assertIn('slots = min(max(slots, 0), os.cpu_count() or 1)', src)


class L2Functional(unittest.TestCase):
    """L2: --team adds the installing admin to frostline-admin; a command's own --force is kept"""

    def test_installer_adds_admin(self):
        sh = (HERE.parent / 'kit' / 'install.sh').read_text()
        self.assertIn('usermod -aG frostline-admin,frostline-users "$ADMIN"', sh)

    def test_own_force_matches_parser(self):
        import argparse
        os.environ.setdefault('FROSTLINE_HOME', tempfile.gettempdir())
        os.environ.setdefault('FROSTLINE_STATE', tempfile.gettempdir())
        sp = importlib.util.spec_from_file_location('frostline_cli_sec', HERE / 'frostline_core.py')
        fl = importlib.util.module_from_spec(sp)
        argv, sys.argv = sys.argv, ['frostline', '--help-all']
        try:
            sp.loader.exec_module(fl)
        finally:
            sys.argv = argv
        sub = next(a for a in fl.parser()._actions if isinstance(a, argparse._SubParsersAction))
        own = {n for n, p in sub.choices.items() if any('--force' in a.option_strings for a in p._actions)}
        self.assertEqual(own, fl.OWN_FORCE)


if __name__ == '__main__':
    unittest.main()


class AppRegistryNamespace(StateCase):
    def test_direct_service_cli_refuses_shared_and_foreign_member_adds(self) -> None:
        for options in (
            ["--shared", "--name", "Demo"],
            ["--name", "flbob/Demo"],
            ["--name", "fla/Demo"],
            ["--name", "Flalice/Demo"],
            ["--name", "flalicex/Demo"],
        ):
            with self.subTest(options=options):
                rc, reply, _ = cli(["add", "-", "--no-warm", *options], state=self.state)
                self.assertNotEqual(rc, 0)
                self.assertEqual(reply.get("error"), "permission", reply)
                self.assertIn("caller's own registry namespace", reply["message"])
        self.assertFalse((self.state / "apps").exists())

    def test_direct_service_cli_refuses_dotted_namespace(self) -> None:
        app = self.state / "apps" / "demo.app"
        app.mkdir(parents=True)
        existing = app / "Info.plist"
        existing.write_text("shared fixture")
        rc, reply, _ = cli(["add", "-", "--no-warm", "--name", "Demo"], caller="demo.app", state=self.state)
        self.assertNotEqual(rc, 0)
        self.assertEqual(reply.get("error"), "permission", reply)
        self.assertIn("cannot contain dots", reply["message"])
        self.assertEqual(list(app.iterdir()), [existing])

    def test_direct_service_cli_allows_admin_to_use_shared_namespace(self) -> None:
        rc, reply, _ = cli(
            ["add", "-", "--no-warm", "--shared", "--name", "Demo"],
            caller="carol", state=self.state, stdin="not an app archive",
        )
        self.assertNotEqual(rc, 0)
        self.assertEqual(reply.get("error"), "usage", reply)
        self.assertNotIn("registry namespace", reply.get("message", ""))
