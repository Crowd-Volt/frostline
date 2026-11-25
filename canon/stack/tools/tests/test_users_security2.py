"""lab 4 L4-0233..L4-0236: the second security review of #438 (N1-N11), one test class per finding. Each scenario of the review is
here as a test that it no longer works. CLI-level checks reuse test_users_security's child runner (multi-user mode switched on,
SUDO_USER naming a member, the member's stage roots given by T_STAGE).
Run: python3 -m unittest canon/stack/tools/tests/test_users_security2.py"""
import argparse
import ctypes
import importlib.util
import json
import os
import runpy
import shutil
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from _scratch import scratch_dir

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE / 'tests'))
sys.dont_write_bytecode = True
import frostline_users as U  # noqa: E402
from test_users_security import FCL, StateCase, cli  # noqa: E402

_kit = tempfile.TemporaryDirectory()


def mcp_module():
    """frostline_mcp, loaded against an empty kit (as test_mcp_tools does)"""
    (Path(_kit.name) / 'stack').mkdir(exist_ok=True)
    (Path(_kit.name) / 'stack/KIT-FILES.json').write_text(json.dumps({'release': 'canon4.36'}))
    with mock.patch.dict(os.environ, {'FROSTLINE_HOME': _kit.name, 'FROSTLINE_STATE': _kit.name}):
        spec = importlib.util.spec_from_file_location('frostline_mcp_s2', HERE / 'frostline_mcp.py')
        m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(m)
    return m


class StageCase(StateCase):
    """a state plus a member stage root (owned by the test user, standing in for /var/tmp/frostline-stage-UID)"""

    def setUp(self):
        StateCase.setUp(self)
        self.stage = self.state / 'stage-root'
        self.stage.mkdir(mode=0o711)
        self.env = {'T_STAGE': json.dumps([str(self.stage)]),
                    'FROSTLINE_NSGUARD': '1'}   # canon4.37.7.1 (#792): as inside the namespace helper; the fixture stack ships none
        self.victim = self.device('flbob', 'flbob') / 'owner.json'
        self.before = self.victim.read_bytes()

    def run_cli(self, args, **kw):
        env = dict(self.env, **kw.pop('extra_env', {}))
        return cli(args, state=self.state, extra_env=env, **kw)

    def untouched(self):
        self.assertEqual(self.victim.read_bytes(), self.before, "another member's owner.json changed")


class MemberRelaunchInput(StageCase):
    def test_relaunch_keeps_the_authenticated_head_app_snapshot_after_binding(self) -> None:
        with mock.patch.dict(os.environ, {'FROSTLINE_STATE': str(self.state), 'FROSTLINE_HOME': str(self.state)}), \
                mock.patch.object(sys, 'argv', ['frostline.py']):
            import frostline_core as core
        from frostline_commands.specs import RELAUNCH

        head = self.stage / 'Head.app'
        head.mkdir()
        (head / 'Info.plist').write_bytes(b'head app fixture')
        FCL.snapshot_archive(head)
        agent = self.state / 'frostline-agent'
        opts = core.parser().parse_args(['relaunch', '--app', str(head), '--clear-state'])
        with (mock.patch.multiple(core, CALLER='flalice', MULTI=True, GATED=False, AGENT_ROOT=agent, OUTS=None),
              mock.patch.object(U, 'is_admin', return_value=False),
              mock.patch.object(U, 'stage_roots', return_value=[self.stage]),
              mock.patch.object(U, 'user_uid', return_value=os.getuid())):
            core._member_io(opts)
            outputs = core.OUTS
            assert outputs is not None
            self.addCleanup(outputs.discard)
            private = Path(opts.app)
            self.assertNotEqual(private, head)
            self.assertTrue(private.is_relative_to(agent / 'outputs'))
            self.assertEqual((private / 'Info.plist').read_bytes(), b'head app fixture')
            with self.assertRaisesRegex(core.Fail, 'input must be in your own stage or readable by you'):
                core._checked_member_app_path(RELAUNCH.bind(argparse.Namespace(app=str(private))), str(private))
            self.assertEqual(core._checked_member_app_path(RELAUNCH.bind(opts), opts.app), str(private))


class N1Diag(StageCase):
    """N1: exec --diag FILE put FILE's folder in the tool's Landlock write set, unchecked"""

    def test_member_diag_outside_stage_refused(self):
        for target in (self.victim.parent / 'x.log', self.state / 'x.log'):
            rc, out, text = self.run_cli(['exec', '--diag', str(target), '--', '/bin/true'])
            self.assertEqual(rc, 2, text)
            self.assertEqual(out.get('error'), 'removed', text)
            self.assertFalse(target.exists())
        self.untouched()

    def test_diag_folder_never_in_a_members_write_set(self):
        src = (HERE / 'frostline_exec.py').read_text()
        self.assertIn("({str(diag.parent)} if a.diag and who is None else set())", src)
        self.assertIn('a.diag_member, a.diag = a.diag, None', src)   # a member's diag file is written in the exec's scratch



class N3Outputs(StageCase):
    """N3: every output option wrote as the unconfined service user wherever the member said (owner.json, machine.json)"""

    def table(self, x):
        y = self.stage / 'f.yaml'
        y.write_text('appId: x\n---\n- launchApp\n')
        rec = self.stage / 'rec'
        rec.mkdir(exist_ok=True)
        return [
            (['test', '--headless', str(self.stage / 'T.xctest'), '--junit', x], 125),
            (['record', x, '--seconds', '1'], 2),
            (['record', x, '--seconds', '1', '--background'], 2),
            (['audio', '--out', x], 2),
            (['report', '--out', x], 2),
            (['flow', str(y), '--output', x, '--dry-run'], 2),
            (['strip', str(rec), '--out', x], 2),
            (['motion', 'analyze', str(rec), '--plot', x], 2),
            (['motion', 'stop', x], 2),
            (['screenshot', x], 2),
            (['test', str(self.stage), '--junit', x], 2),
        ]

    def test_every_output_option_outside_the_stage_is_refused(self):
        for x in (str(self.victim), str(self.state / 'machine.json'), str(self.victim.parent)):
            for args, code in self.table(x):
                rc, out, text = self.run_cli(args)
                self.assertEqual(rc, code, '%s: %s' % (args, text[-400:]))
                self.assertIn('inside your own stage', text, args)
            self.untouched()
        self.assertFalse((self.state / 'machine.json').exists())

    def test_a_link_in_the_stage_is_never_followed(self):
        link = self.stage / 'out'
        link.symlink_to(self.victim.parent)
        for args, code in self.table(str(link / 'owner.json')):
            rc, out, text = self.run_cli(args)
            self.assertEqual(rc, code, '%s: %s' % (args, text[-400:]))
        self.untouched()

    def test_a_link_where_a_folder_goes_is_refused_up_front(self):
        """lab 4 t80 (MEASURED): record/report --out STAGE/link ran, and only the move refused; now the check refuses first"""
        (self.stage / 'link').symlink_to(self.victim.parent)
        for args in (['record', str(self.stage / 'link'), '--seconds', '1'], ['report', '--out', str(self.stage / 'link')]):
            rc, out, text = self.run_cli(args)
            self.assertEqual(out.get('error'), 'permission', '%s: %s' % (args, text[-300:]))
        self.untouched()

    def test_refused_commands_leave_no_scratch(self):
        """lab 4 t80 (MEASURED): refusals after an output was registered left empty scratch folders in outputs/"""
        run = self.state / 'runs' / 'bob-run'
        run.mkdir(parents=True)
        U.claim(run, 'flbob')
        for args in (['report', '--run', 'bob-run', '--out', str(self.stage)],
                     ['test', '--headless', str(self.stage / 'T.xctest'), '--junit', str(self.stage / 'j.xml')]):
            self.run_cli(args)
        left = list((self.state / 'frostline-agent' / 'outputs').glob('*')) if (self.state / 'frostline-agent' / 'outputs').exists() else []
        self.assertEqual(left, [])

    def test_refused_background_record_can_retry_the_same_member_path(self) -> None:
        take = self.stage / 'take'
        command = ['record', str(take), '--background', '--seconds', '1']
        scratch = self.state / 'frostline-agent' / 'outputs'
        rc, out, text = self.run_cli([*command, '--min-frames', '0'])
        self.assertEqual(rc, 2, text)
        self.assertIn('--min-frames', out['message'])
        self.assertEqual(list(scratch.iterdir()), [])
        self.assertFalse(take.exists())
        _, out, text = self.run_cli(command)
        self.assertEqual(out.get('error'), 'no-session', text)
        self.assertEqual(list(scratch.iterdir()), [])
        self.assertFalse(take.exists())

    def test_refused_foreground_record_does_not_publish_empty_output(self) -> None:
        take = self.stage / 'take'
        scratch = self.state / 'frostline-agent' / 'outputs'
        for extra, error in ((['--min-frames', '0'], 'usage'), ([], 'no-session')):
            with self.subTest(error=error):
                _, out, text = self.run_cli(['record', str(take), '--seconds', '1', *extra])
                self.assertEqual(out.get('error'), error, text)
                self.assertEqual(list(scratch.iterdir()), [])
                self.assertFalse(take.exists())

    def test_discarding_a_foreground_output_keeps_other_scratch(self) -> None:
        with (mock.patch.object(U, 'stage_roots', return_value=[self.stage]),
              mock.patch.object(U, 'user_uid', return_value=os.getuid())):
            root = self.state / 'frostline-agent' / 'outputs'
            refused = U.Outputs('flalice', root)
            active = U.Outputs('flalice', root)
            dead = Path(refused.dir(str(self.stage / 'refused'), skip_empty=True))
            live = Path(active.dir(str(self.stage / 'active')))
            refused.discard()
            self.assertFalse(dead.exists())
            self.assertTrue(live.is_dir())
            active.discard()

    def test_member_over_cap_probe_does_not_require_a_staged_path(self) -> None:
        registry = runpy.run_path(str(HERE.parents[1] / 'valtools/common/user_check_registry.py'))

        def raw(*argv: str, **_options: object) -> tuple[int, str, str]:
            rc, reply, _ = self.run_cli(list(argv))
            return rc, json.dumps(reply), ''

        ctx = registry['CheckContext']('frostline', self.env, str(self.state), 'canon 4.37.19', lambda _: None)
        with mock.patch.object(ctx, 'raw', side_effect=raw):
            result = registry['chk_status_no_device_limits'](ctx)
        self.assertTrue(result.ok, result.detail)
        self.assertFalse((self.state / 'over-limit').exists())

    def test_own_run_by_session_id(self):
        """lab 4 t80 (MEASURED): a member's own session id was refused (looked up relative to their cwd)"""
        mine = self.state / 'runs' / 'alice-run'
        mine.mkdir(parents=True)
        U.claim(mine, 'flalice')
        rc, out, text = self.run_cli(['report', '--run', 'alice-run', '--out', str(self.stage)])
        self.assertNotEqual(out.get('error'), 'permission', text[-300:])

    def test_admin_exec_force_is_the_clis(self):
        rc, out, text = cli(['--device', 'flbob', 'exec', '--force', '--check'], caller='carol', state=self.state)
        self.assertNotIn('unrecognized arguments', text)
        self.assertNotIn('invalid choice', text)
        self.assertNotEqual(out.get('error'), 'permission')

    def test_outputs_move_into_the_stage_by_fd(self):
        """the success path: the command writes a scratch, the result lands in the stage; a link planted at the leaf is replaced"""
        with mock.patch.object(U, 'stage_roots', lambda u: [self.stage]), mock.patch.object(U, 'user_uid', lambda u: os.getuid()):
            o = U.Outputs('flalice', self.state / 'frostline-agent' / 'outputs')
            mode0 = os.stat(self.victim).st_mode & 0o777
            leaf = self.stage / 'report.json'
            leaf.symlink_to(self.victim)   # planted between the check and the write
            w = o.file(str(leaf))
            Path(w).write_text('{"ok": true}')
            d = o.dir(str(self.stage / 'take'), skip_empty=True)
            (Path(d) / 'frames').mkdir()
            (Path(d) / 'frames' / '0.png').write_bytes(b'p')
            os.link(self.victim, Path(d) / 'hard')   # a hard link to another file never gets the member's ACL
            self.assertEqual(o.finish(), [])
        self.untouched()
        self.assertEqual(os.stat(self.victim).st_mode & 0o777, mode0)
        try:
            self.assertEqual(os.listxattr(self.victim), [])
        except OSError:
            pass
        self.assertFalse(leaf.is_symlink())
        self.assertEqual(leaf.read_text(), '{"ok": true}')
        self.assertTrue((self.stage / 'take' / 'frames' / '0.png').is_file())
        self.assertEqual(os.stat(self.stage / 'take' / 'hard').st_ino != os.stat(self.victim).st_ino, True)

    def test_one_helper_for_every_output_option(self):
        src = (HERE / 'frostline_core.py').read_text()
        body = src[src.index('def _member_io(a):'):src.index('def _member_io_finish():')]
        for needle in ("a.out = OUTS.dir(a.out or '.')", 'a.out = OUTS.dir(raw', 'a.out = OUTS.file(a.out)',
                       'a.out = OUTS.dir(a.out or a.recording)', 'a.dir = OUTS.dir(a.dir)', 'a.plot = OUTS.file(a.plot)',
                       'a.output = OUTS.dir(a.output)', 'a.path = OUTS.file(a.path)', 'a.junit = OUTS.file(a.junit)'):
            self.assertIn(needle, body)
        ex = (HERE / 'frostline_exec.py').read_text()
        self.assertIn('a.report = outs.file(a.report)', ex)
        self.assertIn('outs.file(a.junit)', ex)


class N4StageRace(unittest.TestCase):
    """N4: a folder in the member's stage swapped for a link between the check and Landlock's open (race_poc.py: 10.6%)"""

    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        base = Path(self.td.name)
        self.stage = base / 'frostline-stage'
        self.stage.mkdir()
        self.target = base / 'state'
        self.target.mkdir()
        (self.stage / 'x').mkdir()
        (self.stage / 'x' / 'd').mkdir()
        os.symlink(str(self.target), str(self.stage / 'x' / 'L'))

    def tearDown(self):
        self.td.cleanup()

    def test_race_poc_inverted(self):
        libc = ctypes.CDLL(None, use_errno=True)
        stop = []

        def flip():
            while not stop:
                libc.renameat2(-100, str(self.stage / 'x' / 'd').encode(), -100, str(self.stage / 'x' / 'L').encode(), 2)
        t = threading.Thread(target=flip, daemon=True)
        t.start()
        tino = os.stat(self.target).st_ino
        hits = opened = 0
        try:
            with mock.patch.object(U, 'stage_roots', lambda u: [self.stage]), \
                    mock.patch.object(U, 'user_uid', lambda u: os.getuid()):
                for _ in range(5000):
                    try:
                        fd = U.stage_open('flalice', self.stage / 'x' / 'd', os.O_PATH | os.O_DIRECTORY)
                    except OSError:
                        continue   # refused: the attacker only retries
                    opened += 1
                    if os.fstat(fd).st_ino == tino:   # the fd is what Landlock is bound to
                        hits += 1
                    os.close(fd)
        finally:
            stop.append(1)
            t.join()
        self.assertGreater(opened, 0)
        self.assertEqual(hits, 0, 'a stage fd landed on the state')

    def test_landlock_bound_by_fd(self):
        import frostline_exec as E
        work = self.stage / 'x' / 'd'
        fd = os.open(str(work), os.O_PATH | os.O_DIRECTORY)
        r1, w1 = os.pipe()
        r2, w2 = os.pipe()
        pid = os.fork()
        if pid == 0:   # the tool: rules bound to the fd; the member swaps the name for a link meanwhile; then it writes
            code = 3
            try:
                os.close(r1)
                os.close(w2)
                try:
                    E.restrict_fds([], [fd])
                except (OSError, RuntimeError):
                    os.write(w1, b'n')
                    os._exit(4)   # no Landlock here
                except Exception:
                    os._exit(5)   # no restrict_fds (an older kit)
                os.write(w1, b'y')
                os.read(r2, 1)
                try:
                    (work / 'pwn').write_text('x')   # the name now leads to the "state"
                    code = 1
                except PermissionError:
                    code = 0
                try:
                    (self.stage / 'x' / 'moved' / 'ok').write_text('x')   # the bound folder itself stays writable
                except OSError:
                    code = 2
            finally:
                os._exit(code)
        os.close(w1)
        os.close(r2)
        ok = os.read(r1, 1)
        if ok == b'y':
            os.rename(str(work), str(self.stage / 'x' / 'moved'))
            os.symlink(str(self.target), str(work))
        try:
            os.write(w2, b'g')
        except BrokenPipeError:
            pass
        _, st = os.waitpid(pid, 0)
        for x in (fd, r1, w2):
            os.close(x)
        rc = os.waitstatus_to_exitcode(st)
        if rc == 4:
            self.skipTest('no Landlock ABI 3 on this kernel')
        self.assertEqual(rc, 0, {1: 'a write through the swapped link landed', 2: 'the bound folder was not writable',
                                 3: 'child error', 5: 'no fd-bound Landlock (restrict_fds)'}.get(rc, rc))
        self.assertFalse((self.target / 'pwn').exists())

    def test_exec_binds_member_folders_by_fd(self):
        src = (HERE / 'frostline_exec.py').read_text()
        self.assertIn('member_fds.append(fl.USERS.stage_open(who', src)
        self.assertIn('restrict_fds(outputs, member_fds)', src)
        self.assertIn("| ({str(hp) for hp, _ in maps.items} if who is None else set())", src)


class N5Tmp(StateCase):
    """N5: R/tmp was in every tool's write set and the CLI wrote pid-named files there (add-stdin-PID.tar through a link)"""

    def test_exec_scratch_is_per_exec(self):
        src = (HERE / 'frostline_exec.py').read_text()
        body = src[src.index('def run(a, fl, rep'):src.index('def apple_test_path(')]
        self.assertNotIn("str(st / 'tmp')", body)
        self.assertIn('tempfile.mkdtemp(prefix=tag', body)

    def test_cli_temp_names_are_exclusive(self):
        for f, bad in (('frostline.py', "'add-stdin-%d.tar' % os.getpid()"), ('frostline.py', "'push-%d' % os.getpid()"),
                       ('frostline_human.py', "'add-%d' % os.getpid()")):
            self.assertNotIn(bad, (HERE / f).read_text(), f)

    def test_add_stdin_never_writes_through_a_planted_link(self):
        tmp = self.state / 'tmp'
        tmp.mkdir()
        victim = self.device('flbob', 'flbob') / 'owner.json'
        before = victim.read_bytes()
        for pid in range(1, 4096):   # the review's plant: every likely pid
            os.symlink(str(victim), str(tmp / ('add-stdin-%d.tar' % pid)))
        cli(['add', '-', '--from-name', 'x.app'], state=self.state, stdin='{"owner":"flalice"}')
        self.assertEqual(victim.read_bytes(), before)


class N6Flow(StageCase):
    """N6: flow YAML errors quoted the offending line of any file the service user could read"""

    def test_flow_file_outside_stage_refused(self):
        secret = self.state / 'conf.yaml'
        secret.write_text('password: [hunter2\n')
        rc, out, text = self.run_cli(['flow', str(secret), '--dry-run'])
        self.assertEqual(out.get('error'), 'permission')
        self.assertNotIn('hunter2', text)

    def test_yaml_error_reports_place_only(self):
        y = self.stage / 'bad.yaml'
        y.write_text('appId: x\nbad: [hunter2\n')
        rc, out, text = self.run_cli(['flow', str(y), '--dry-run'])
        self.assertNotIn('hunter2', text)
        self.assertRegex(out.get('message', ''), r'line \d+, column \d+')

    def test_header_keys_and_values_not_echoed(self):
        y = self.stage / 'hdr.yaml'
        y.write_text('appId: com.secret.hunter2\napiKeyHunter3: x\n---\n- launchApp\n')
        rc, out, text = self.run_cli(['flow', str(y), '--dry-run'])
        self.assertNotIn('hunter3', text.lower())
        y.write_text('appId: com.secret.hunter2\n---\n- launchApp\n')
        rc, out, text = self.run_cli(['flow', str(y), '--dry-run'])
        self.assertNotIn('hunter2', text)

    def test_subflow_outside_stage_refused(self):
        secret = self.state / 'other.yaml'
        secret.write_text('- assertVisible: "hunter2"\n')
        y = self.stage / 'main.yaml'
        y.write_text('appId: x\n---\n- runFlow: %s\n' % os.path.relpath(secret, self.stage))
        rc, out, text = self.run_cli(['flow', str(y), '--dry-run'])
        self.assertNotIn('hunter2', text)
        self.assertNotEqual(rc, 0)


class N7Reads(StageCase):
    """N7: report --run of another member's run, up --secrets PATH, MCP secrets_file and push-file read as the service user"""

    def test_report_and_doctor_other_members_run_refused(self):
        run = self.state / 'runs' / 'bob-run'
        run.mkdir(parents=True)
        U.claim(run, 'flbob')
        (run / 'app-stdout.log').write_text('bob secret\n')
        for args in (['report', '--run', str(run), '--out', str(self.stage)], ['report', '--run', 'bob-run', '--out', str(self.stage)],
                     ['report', '--run', '/etc', '--out', str(self.stage)], ['doctor', str(run)]):
            rc, out, text = self.run_cli(args)
            # a folder that is no run at all is "not found"; every real run of another member is refused
            self.assertEqual(out.get('error'), 'not-found', '%s: %s' % (args, text[-300:]))   # unreadable = absent, whichever way it is named
            self.assertNotIn('private', text)
            self.assertNotIn('bob secret', text)
        src = (HERE / 'frostline_core.py').read_text()   # lab 4 t80 (MEASURED): a session id looked up from an unreadable cwd gave a
        body = src[src.index('def _own_run(arg):'):src.index('def _member_io(a):')]   # traceback; the lookup is inside the try now
        self.assertIn("else Path(CFG.runs) / str(arg)", body)   # never relative to the caller's cwd

    def test_secrets_and_push_file_paths_refused(self):
        f = self.state / 's.json'
        f.write_text('{"PW": "hunter2"}')
        os.chmod(f, 0o600)
        for args in (['up', 'settings', '--secrets', str(f), '--secret-env', 'X=PW'], ['push-file', 'settings', str(f)]):
            rc, out, text = self.run_cli(args)
            self.assertEqual(out.get('error'), 'permission', '%s: %s' % (args, text[-300:]))
            self.assertNotIn('hunter2', text)




class N8Cleanup(StateCase):
    """N8: exec --cleanup took any member's stage, and its walk followed a folder swapped for a link"""

    def setUp(self):
        StateCase.setUp(self)
        self.uid = os.getuid()
        self.root = Path('/var/tmp/frostline-exec-%d' % self.uid)
        self.made = not self.root.exists()
        self.root.mkdir(mode=0o711, exist_ok=True)
        self.st = Path(scratch_dir(self.addCleanup, dir=str(self.root)))

    def tearDown(self):
        shutil.rmtree(self.st, ignore_errors=True)
        if self.made:
            shutil.rmtree(self.root, ignore_errors=True)
        StateCase.tearDown(self)

    def test_other_uid_refused(self):
        import frostline_exec as E
        fl = mock.Mock(USERS=mock.Mock(caller=lambda: 'flalice', user_uid=lambda u: self.uid + 1))
        with self.assertRaises(E.ExecError):
            E.cleanup(str(self.st), fl)

    def test_walk_never_follows_a_link(self):
        import frostline_exec as E
        keep = self.state / 'bobdir'
        keep.mkdir()
        (keep / 'owner.json').write_text('{"owner":"flbob"}')
        (self.st / 'a').symlink_to(keep)
        (self.st / 'mine').write_text('x')
        fl = mock.Mock(USERS=mock.Mock(caller=lambda: 'flalice', user_uid=lambda u: self.uid))
        E.cleanup(str(self.st), fl)
        self.assertTrue((keep / 'owner.json').exists())
        self.assertFalse((self.st / 'mine').exists())
        self.assertFalse(os.path.lexists(self.st / 'a'))   # the link itself goes


class N9N11ClientStaging(unittest.TestCase):
    """N9: exec/test staging copied owner-only files and the home; N11: no ACLs fell back to 0777 on a team box"""

    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.src = Path(self.td.name) / 'products'
        self.src.mkdir()
        (self.src / 'T.xctest').write_text('bin')
        (self.src / 'id_key').write_text('PRIVATE')
        os.chmod(self.src / 'id_key', 0o600)
        self.stages = []
        FCL.SKIPPED[:] = []

    def tearDown(self):
        for d in self.stages:
            shutil.rmtree(d, ignore_errors=True)
        self.td.cleanup()

    def test_team_box_staging_skips_private_files_and_home(self):
        with mock.patch.object(FCL, 'team_member', lambda: True), mock.patch.object(FCL, 'share', lambda p, w=True: True):
            staged, d = FCL.stage_copy(self.src)
            self.stages.append(d)
            self.assertTrue((staged / 'T.xctest').exists())
            self.assertFalse((staged / 'id_key').exists())
            with self.assertRaises(PermissionError):
                FCL.stage_copy(Path.home())
            with self.assertRaises(PermissionError):
                FCL.no_home(Path.home())

    def test_exec_staging_uses_the_same_rules(self):
        src = (HERE / 'frostline_client_main.py').read_text()
        body = src[src.index('def exec_staged('):src.index('CALLER_UMASK = ')]
        self.assertIn('no_home(hp)', body)
        self.assertIn('ignore=_private_file if team else None', body)

    def test_single_user_staging_unchanged(self):
        with mock.patch.object(FCL, 'team_member', lambda: False), mock.patch.object(FCL, 'share', lambda p, w=True: True):
            staged, d = FCL.stage_copy(self.src)
            self.stages.append(d)
            self.assertTrue((staged / 'id_key').exists())

    def test_no_acl_refuses_on_team_box(self):
        with tempfile.TemporaryDirectory() as t, mock.patch.object(FCL, 'team_member', lambda: True), \
                mock.patch.object(FCL, '_svc_uid', lambda: os.getuid() + 1), \
                mock.patch.object(FCL.os, 'setxattr', side_effect=OSError(95, 'not supported')):
            with self.assertRaises(OSError):
                FCL.share(t, True)
            self.assertEqual(os.stat(t).st_mode & 0o007, 0)   # never opened to other accounts


if __name__ == '__main__':
    unittest.main()


class CorePrivateIO(StateCase):
    def test_only_the_service_account_can_redirect_a_bound_screenshot(self) -> None:
        from types import SimpleNamespace

        with mock.patch.dict(os.environ, {'FROSTLINE_STATE': str(self.state), 'FROSTLINE_HOME': str(self.state)}), \
                mock.patch.object(sys, 'argv', ['frostline.py']):
            import frostline_core as core

        parent = self.state.resolve() / 'core-io'
        parent.mkdir(mode=0o700)
        work = parent / 'shot-test'
        work.mkdir(mode=0o700)
        original = str(self.state / 'quoted"\\path.png')
        real_read_text = Path.read_text

        def read_text(path: Path, encoding: str | None = None, errors: str | None = None) -> str:
            if path == Path('/etc/frostline/user'):
                return 'fixture-service'
            return real_read_text(path, encoding=encoding, errors=errors)

        with mock.patch.object(core, 'R', self.state), mock.patch.object(core, 'GATED', False), \
                mock.patch.object(core, 'OUTS', None), mock.patch.object(Path, 'read_text', read_text), \
                mock.patch.object(core.USERS, 'user_uid', return_value=os.getuid()):
            with mock.patch.dict(os.environ, {'FROSTLINE_CORE_IO_DIR': str(work)}):
                a = SimpleNamespace(cmd='screenshot', path=original)
                core._member_io(a)
                self.assertEqual(Path(a.path), work / 'path.png')
                outputs = core.OUTS
                assert outputs is not None
                self.assertEqual(core._unmask_all({'path': a.path}, outputs.map), {'path': original})
                self.assertNotIn('FROSTLINE_CORE_IO_DIR', os.environ)
                self.assertFalse(Path(original).exists())

            unrelated = self.state / 'shot-unrelated'
            unrelated.mkdir(mode=0o700)
            symlink = parent / 'shot-link'
            symlink.symlink_to(work, target_is_directory=True)
            shared = parent / 'shot-shared'
            shared.mkdir(mode=0o700)
            shared.chmod(0o750)
            uid = os.getuid()
            for path, account_uid, gated in (
                (unrelated, uid, False),
                (symlink, uid, False),
                (shared, uid, False),
                (work, uid + 1, False),
                (work, uid, True),
            ):
                with mock.patch.object(core.USERS, 'user_uid', return_value=account_uid), \
                        mock.patch.dict(os.environ, {'FROSTLINE_CORE_IO_DIR': str(path)}), \
                        mock.patch.object(core, 'GATED', gated), mock.patch.object(core, 'emit'), self.assertRaises(SystemExit):
                    core._member_io(SimpleNamespace(cmd='screenshot', path=original))

    def test_static_test_bundle_binds_to_private_archive(self) -> None:
        import io
        import tarfile
        from types import SimpleNamespace

        with mock.patch.dict(os.environ, {'FROSTLINE_STATE': str(self.state), 'FROSTLINE_HOME': str(self.state)}), \
                mock.patch.object(sys, 'argv', ['frostline.py']):
            import frostline_core as core

        parent = self.state.resolve() / 'core-io'
        parent.mkdir(mode=0o700)
        real_read_text = Path.read_text

        def read_text(path: Path, encoding: str | None = None, errors: str | None = None) -> str:
            if path == Path('/etc/frostline/user'):
                return 'fixture-service'
            return real_read_text(path, encoding=encoding, errors=errors)

        real_fstat = os.fstat

        def other_owner(fd: int) -> os.stat_result:
            info = list(real_fstat(fd))
            info[4] = os.getuid() + 1
            return os.stat_result(info)

        for index, (target, archive_name, options, kind, allowed) in enumerate((
            ('/caller/run.xctestrun', 'run.xctestrun', {}, 'file', True),
            ('/caller/Products', 'Products', {}, 'dir', True),
            ('/caller/run.xctestrun', 'different.xctestrun', {}, 'file', False),
            ('/caller/run.xctestrun', '../escape.xctestrun', {}, 'file', False),
            ('/caller/run.xctestrun', 'run.xctestrun', {'list': False}, 'file', False),
            ('/caller/run.xctestrun', 'run.xctestrun', {'xctestrun': '/other/run.xctestrun'}, 'file', False),
            ('Products/run.xctestrun', 'run.xctestrun', {}, 'file', False),
            ('/', 'run.xctestrun', {}, 'file', False),
            ('/caller/../run.xctestrun', 'run.xctestrun', {}, 'file', False),
            ('/caller/run.xctestrun', 'run.xctestrun', {'path_alias': ['/a=/b']}, 'file', False),
            ('/caller/run.xctestrun', 'run.xctestrun', {'same_path': ['/outside']}, 'file', False),
            ('/caller/run.xctestrun', 'run.xctestrun', {'junit': '/outside.xml'}, 'file', False),
            ('/caller/run.xctestrun', 'run.xctestrun', {'evidence_dir': '/outside'}, 'file', False),
            ('/caller/run.xctestrun', 'run.xctestrun', {}, 'wrong-owner', False),
            ('/caller/run.xctestrun', 'run.xctestrun', {}, 'link', False),
        )):
            with self.subTest(target=target, name=archive_name, options=options, kind=kind):
                work = parent / f'archive-test-{index}'
                work.mkdir(mode=0o700)
                with tarfile.open(work / 'source.tar', 'w') as archive:
                    data = b'fixture'
                    header = tarfile.TarInfo(archive_name)
                    if kind == 'dir':
                        header.type = tarfile.DIRTYPE
                        archive.addfile(header)
                    elif kind == 'link':
                        header.type = tarfile.SYMTYPE
                        header.linkname = 'plan.xctestrun'
                        archive.addfile(header)
                        plan = tarfile.TarInfo(header.linkname)
                        plan.size = len(data)
                        archive.addfile(plan, io.BytesIO(data))
                    else:
                        header.size = len(data)
                        archive.addfile(header, io.BytesIO(data))
                fields: dict[str, Any] = dict(cmd='test', target=target, list=True, xctestrun=None, path_alias=None,
                                              same_path=None, junit=None, evidence_dir=None)
                fields.update(options)
                with mock.patch.object(core, 'R', self.state), mock.patch.object(core, 'GATED', False), \
                        mock.patch.object(core, 'OUTS', None), mock.patch.object(Path, 'read_text', read_text), \
                        mock.patch.object(core.USERS, 'user_uid', return_value=os.getuid()), \
                        mock.patch.dict(os.environ, {'FROSTLINE_CORE_IO_DIR': str(work), 'FROSTLINE_HOME': str(HERE.parent),
                                                     'FROSTLINE_STATE': str(self.state)}), mock.patch.object(core, 'emit'), \
                        mock.patch.object(os, 'fstat', other_owner if kind == 'wrong-owner' else real_fstat):
                    args = SimpleNamespace(**fields)
                    if not allowed:
                        with self.assertRaises(SystemExit):
                            core._member_io(args)
                        self.assertFalse((work / 'escape.xctestrun').exists())
                        continue
                    core._member_io(args)
                    self.assertEqual(Path(args.target), work / 'products' / archive_name)
                    if kind == 'dir':
                        self.assertIsNone(args.xctestrun)
                        self.assertTrue(Path(args.target).is_dir())
                    else:
                        self.assertEqual(args.xctestrun, args.target)
                        self.assertEqual(Path(args.target).read_bytes(), b'fixture')

    def test_core_flow_plan_reads_only_the_private_yaml(self) -> None:
        from types import SimpleNamespace

        with mock.patch.dict(os.environ, {'FROSTLINE_STATE': str(self.state), 'FROSTLINE_HOME': str(self.state)}), \
                mock.patch.object(sys, 'argv', ['frostline.py']):
            import frostline_core as core

        parent = self.state.resolve() / 'core-io'
        parent.mkdir(mode=0o700)
        work = parent / 'archive-plan-test'
        work.mkdir(mode=0o700)
        plan = work / 'plan.yaml'
        plan.write_text('appId: com.example.app\n---\n- assertTrue: true\n')
        outside = self.state / 'original.yaml'
        outside.write_text('appId: com.example.other\n---\n- assertTrue: false\n')
        with mock.patch.object(core, 'R', self.state), mock.patch.object(core, 'GATED', False), \
                mock.patch.object(core, 'OUTS', None), mock.patch.object(core, 'FLOW_CORE_INPUT', None), \
                mock.patch.object(Path, 'read_text', return_value='fixture-service'), \
                mock.patch.object(core.USERS, 'user_uid', return_value=os.getuid()), \
                mock.patch.dict(os.environ, {'FROSTLINE_CORE_IO_DIR': str(work)}):
            fields = dict(cmd='flow', file=str(outside), dry_run=True, output=None,
                          app=None, secrets=None, env=None, env_file=['-'])
            for invalid in (dict(dry_run=False), dict(file='relative.yaml'), dict(file='/x/../plan.yaml'),
                            dict(file='/plan.json'), dict(file='/plan\x00.yml'), dict(output='/write'), dict(app='/host.app'),
                            dict(secrets='/read'), dict(env=['S=secret']), dict(env_file=['/read'])):
                with self.subTest(invalid=invalid), self.assertRaises(SystemExit), \
                        mock.patch.object(core, 'emit'), mock.patch.dict(os.environ, {'FROSTLINE_CORE_IO_DIR': str(work)}):
                    core._member_io(SimpleNamespace(**(fields | invalid)))
            args = SimpleNamespace(**fields)
            core._member_io(args)
            self.assertEqual(Path(args.file), plan)
            header, _ = core._flow_docs(plan)
            self.assertEqual(header['appId'], 'com.example.app')
            with self.assertRaises(core.FlowSpecError):
                core._flow_docs(outside)
            with self.assertRaises(core.FlowSpecError):
                core._flow_file(plan, str(outside), [], {}, {}, 'fixture')
            plan.write_bytes(b'- assertTrue: true\n#' + b'x' * (4 << 20) + b'\n')
            with self.assertRaisesRegex(core.FlowSpecError, '4 MiB'):
                core._flow_docs(plan)
            plan.unlink()
            plan.symlink_to(outside)
            with self.assertRaises(core.FlowSpecError):
                core._flow_docs(plan)

    def test_core_record_uses_only_the_private_output_directory(self) -> None:
        from types import SimpleNamespace

        with mock.patch.dict(os.environ, {'FROSTLINE_STATE': str(self.state), 'FROSTLINE_HOME': str(self.state)}), \
                mock.patch.object(sys, 'argv', ['frostline.py']):
            import frostline_core as core

        parent = self.state.resolve() / 'core-io'
        parent.mkdir(mode=0o700)
        work = parent / 'take-1000-test'
        work.mkdir(mode=0o700)
        output = work / 'output'
        output.mkdir(mode=0o700)
        identity = work / 'identity.json'
        identity.write_text(json.dumps({'session_id': 'session', 'boot_id': core._boot_id(), 'instance': 'instance-a'}))
        identity.chmod(0o600)
        original = self.state / 'caller' / 'Tâche'
        with mock.patch.object(core, 'R', self.state), mock.patch.object(core, 'GATED', False), \
                mock.patch.object(core, 'OUTS', None), mock.patch.object(Path, 'read_text', return_value='fixture-service'), \
                mock.patch.object(core.USERS, 'user_uid', return_value=os.getuid()):
            with mock.patch.dict(os.environ, {'FROSTLINE_CORE_IO_DIR': str(work)}):
                args = SimpleNamespace(cmd='record', out=str(original))
                core._member_io(args)
                self.assertEqual(Path(args.out), output)
                self.assertEqual(args.raw_out, str(original))
                self.assertFalse(original.exists())
            output.rmdir()
            output.symlink_to(self.state, target_is_directory=True)
            with mock.patch.dict(os.environ, {'FROSTLINE_CORE_IO_DIR': str(work)}), \
                    mock.patch.object(core, 'emit'), self.assertRaises(SystemExit):
                core._member_io(SimpleNamespace(cmd='record', out=str(original)))

    def test_deferred_record_binding_reaches_background_parent_and_worker(self) -> None:
        from types import SimpleNamespace

        with mock.patch.dict(os.environ, {'FROSTLINE_STATE': str(self.state), 'FROSTLINE_HOME': str(self.state)}), \
                mock.patch.object(sys, 'argv', ['frostline.py']):
            import frostline_core as core
        import frostline_record as records
        from frostline_commands import capture, specs

        parent = self.state.resolve() / 'core-io'
        work = parent / 'take-1000-bound'
        output = work / 'output'
        output.mkdir(parents=True, mode=0o700)
        work.chmod(0o700)
        identity = work / 'identity.json'
        identity.write_text(json.dumps({'session_id': 'session', 'boot_id': core._boot_id(), 'instance': 'instance-a'}))
        identity.chmod(0o600)
        lock = work / 'worker.lock'
        lock.touch(mode=0o600)
        requested = '/caller/Tâche'
        argv = ['frostline.py', 'record', '--background', requested]
        host = mock.Mock(entry_file=str(HERE / 'frostline.py'), DEVICE='device')
        host.USERS.multi_user.return_value = False
        host.require_read.return_value = {'id': 'session'}
        host.read_session_raw.return_value = {'id': 'session'}
        host.record_interval_ms.return_value = None
        host.record_stream.return_value = (None, None)
        host.record_fit.return_value = None
        host.dur.return_value = 10.0
        host.Fail.side_effect = ValueError

        def sized(args: argparse.Namespace, *unused: object, **options: object) -> None:
            self.assertEqual(options['cap_mb'], records.CORE_MAX_MB)
            args.max_mb = records.CORE_MAX_MB
            args.max_mb_auto = True

        process = mock.Mock(pid=4242)
        process.poll.return_value = None

        def spawn(*unused: object, **options: object) -> object:
            self.assertIsInstance(options['env'], dict)
            (output / 'live.json').write_text('{}')
            return process

        with mock.patch.object(core, 'R', self.state), mock.patch.object(core, 'GATED', False), \
                mock.patch.object(core, 'OUTS', None), mock.patch.object(Path, 'read_text', return_value='fixture-service'), \
                mock.patch.object(core.USERS, 'user_uid', return_value=os.getuid()), \
                mock.patch.object(sys, 'argv', argv), mock.patch.object(records, 'size_take', side_effect=sized), \
                mock.patch.object(capture.subprocess, 'Popen', side_effect=spawn) as popen, \
                mock.patch.object(capture.os, 'statvfs', return_value=SimpleNamespace(f_bavail=100_000_000, f_frsize=4096)):
            with mock.patch.dict(os.environ, {'FROSTLINE_CORE_IO_DIR': str(work)}):
                args = core.parser().parse_args(argv[1:])
                core._member_io(args)
                result = capture.record(specs.RECORD.bind(args), host)
                self.assertTrue(result['ok'])
            worker_env = popen.call_args.kwargs['env']
            self.assertEqual(worker_env['FROSTLINE_CORE_IO_DIR'], str(work))
            self.assertEqual(worker_env['FROSTLINE_RECORD_SESSION'], 'session')
            self.assertEqual(worker_env['FROSTLINE_RECORD_INSTANCE'], 'instance-a')
            worker_argv = popen.call_args.args[0][3:]
            with mock.patch.dict(os.environ, worker_env), \
                    mock.patch.object(records, 'size_take', side_effect=RuntimeError('worker cap applied')) as worker_size:
                child = core.parser().parse_args(worker_argv)
                core._member_io(child)
                with self.assertRaisesRegex(RuntimeError, 'worker cap applied'):
                    capture.record(specs.RECORD.bind(child), host)
                self.assertEqual(worker_size.call_args.kwargs['cap_mb'], records.CORE_MAX_MB)
                for key in ('FROSTLINE_RECORD_INSTANCE', 'FROSTLINE_RECORD_SESSION'):
                    worker_size.reset_mock()
                    with self.subTest(old_parent_key=key), mock.patch.dict(os.environ, {key: 'old'}), \
                            self.assertRaises(ValueError):
                        capture.record(specs.RECORD.bind(child), host)
                    worker_size.assert_not_called()
                child.max_mb = records.CORE_MAX_MB + 1
                worker_size.reset_mock()
                with self.assertRaises(ValueError):
                    capture.record(specs.RECORD.bind(child), host)
                worker_size.assert_not_called()
                self.assertIn("--max-mb must be between", host.Fail.call_args.args[1])
