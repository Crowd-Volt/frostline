"""lab 3 v194: the runner's standby generation. Generation 1 starts in the
standby with no app (argv[2] a missing path, the identity keys unset, the standby line that hands it the bind channel); the claim
binds it over the private channel with exactly the lines a generation request carries; a claim that needs any other generation-start
line (a launch orientation) is a fresh generation; the standby wait ends on the supervisor's idle expiry before a claim and on a
dead standby generation; an unbound standby generation ends when the runner closes its end of the channel."""

import fcntl
import importlib.util
import json
import os
from pathlib import Path
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[4]
spec = importlib.util.spec_from_file_location('provider_runner_standby_gen', ROOT / 'runtime/app-runner/run.py')
runner = importlib.util.module_from_spec(spec)
spec.loader.exec_module(runner)
ENV = {'LINUX_DISPLAY_APP_BUNDLE_ID': 'com.apple.Preferences', 'LINUX_DISPLAY_UIS_CHILD_XPC_SERVICE_NAME': 'com.apple.Preferences',
       'LINUX_DISPLAY_WAIT_READY': '/frames/lsregister.ready:30:lsregister'}


class Lines(unittest.TestCase):
    def test_standby_generation_has_no_app(self):
        lines = runner.standby_generation_lines(ENV)
        self.assertEqual(lines[:2], ['standby\t1', 'argv\t2\t' + runner.STANDBY_UNBOUND])
        self.assertIn('unset\tLINUX_DISPLAY_APP_BUNDLE_ID', lines)
        self.assertNotIn('unset\tLINUX_UI_OBSERVER_BUNDLE', lines)   # only keys the launch has
        self.assertFalse(os.path.exists(runner.STANDBY_UNBOUND))

    def test_identity_and_registration_bind(self):
        claim = ['argv\t2\t/a/Ice.app/Ice', 'env\tLINUX_DISPLAY_APP_BUNDLE_ID=x.ice', 'env\tLINUX_DISPLAY_UIS_CHILD_XPC_SERVICE_NAME=x.ice',
                 'env\tLINUX_DISPLAY_DAEMONS=a|b|lsregister|/Volumes/SystemRoot/a/Ice.app', 'unset\tLINUX_DISPLAY_WAIT_READY']
        self.assertEqual(runner.standby_bind_lines(claim), (claim, None))

    def test_settings_starts_the_services_it_waits_for(self):
        jobs = {'com.apple.lsd': {'tag': 'lsd'}, 'com.apple.searchd': {'tag': 'searchd'}, 'com.apple.pasteboard.pasted': {'tag': 'pasted'},
                'com.apple.iconservices.iconservicesagent': {'tag': 'iconservicesagent'}}
        env = dict(ENV, LINUX_DISPLAY_JOB_PREWARM='pasted@0,lsd@ui,kbd@ui')
        want = ['env\tLINUX_DISPLAY_JOB_PREWARM=pasted@0,kbd@ui,lsd@+0,searchd@+0,iconservicesagent@+0']
        self.assertEqual(runner.early_job_lines([], env, jobs), want)   # the launch's own app
        self.assertEqual(runner.standby_bind_lines(want), (want, None))   # the generation that waits takes it
        other = ['argv\t2\t/a/Ice.app/Ice', 'env\tLINUX_DISPLAY_APP_BUNDLE_ID=x.ice']
        self.assertEqual(runner.early_job_lines(other, env, jobs), [])   # another app in Settings' phone keeps the launch's own list
        settings = ['env\tLINUX_DISPLAY_APP_BUNDLE_ID=com.apple.Preferences']
        self.assertEqual(runner.early_job_lines(settings, {'LINUX_DISPLAY_APP_BUNDLE_ID': 'x.ice'}, {'com.apple.searchd': {'tag': 'searchd'}}),
                         ['env\tLINUX_DISPLAY_JOB_PREWARM=searchd@+0'])   # only what this launch hosts
        self.assertEqual(runner.early_job_lines(settings, env, {}), [])
        text = (ROOT / 'runtime/app-runner/run.py').read_text()   # and each generation is asked for with it, before the bind takes the lines
        self.assertLess(text.index('gen_lines += early_job_lines('), text.index('= standby_bind_lines(gen_lines)'))

    def test_any_other_start_line_is_a_fresh_generation(self):
        for extra in ('env\tFROSTLINE_SCENE_INTERFACE_ORIENTATION=4', 'unset\tFROSTLINE_SCENE_INTERFACE_ORIENTATION',
                      'argv\t3\t/other', 'standby\t1', 'argc\t5'):
            lines, why = runner.standby_bind_lines(['argv\t2\t/a/Ice.app/Ice', extra])
            self.assertIsNone(lines)
            self.assertIn(extra.split('\t')[1][:10], why)

    def test_every_generation_of_a_claimed_phone_gets_the_apps_arguments(self):
        # a phone starts with none, and its device host hands on what the phone started with: the lines name all of them each time
        args = SimpleNamespace(standby_claim=True, language='en', locale='en_US')
        record = {'app_arguments_extra': runner.standby_claim_arguments({'app_arguments': ['-b', '', 'ü 1']})}
        lines = runner.claimed_argument_lines(args, record)
        self.assertEqual(lines, ['argv\t5\t-b', 'argv\t6\t', 'argv\t7\tü 1', 'argv\t8\t-AppleLanguages', 'argv\t9\t(en)',
                                 'argv\t10\t-AppleLocale', 'argv\t11\ten_US'])
        self.assertEqual(runner.standby_bind_lines(lines), (lines, None))   # the generation that waits takes them
        self.assertEqual(runner.claimed_argument_lines(args, {}), [])   # none given: what the phone started with stays
        args.standby_claim = False
        self.assertEqual(runner.claimed_argument_lines(args, record), [])   # a launch of its own has them in its argv

    def test_a_relaunch_gives_one_start_arguments_after_the_phones_own(self):
        record = {'launch': {'app_arguments': 4}}   # the language of this launch
        self.assertEqual(runner.relaunch_argument_lines({'record': record, 'start_arguments': ['-t', 'a b']}, ['env\tA=1']),
                         ['argv\t9\t-t', 'argv\t10\ta b'])
        claimed = ['argv\t2\t/a/Ice.app/Ice', 'argv\t%d\t-x' % (runner.LAUNCH_ARGUMENTS_AT + 6)]
        self.assertEqual(runner.relaunch_argument_lines({'record': record, 'start_arguments': ['-t']}, claimed), ['argv\t12\t-t'])
        for none in ({'record': record}, {'record': record, 'start_arguments': []}):
            self.assertEqual(runner.relaunch_argument_lines(none, claimed), [])
        with self.assertRaises(RuntimeError):
            runner.relaunch_argument_lines({'record': record, 'start_arguments': ['-x'] * 53}, [])

    def test_a_phone_without_a_device_host_gets_them_too(self):
        own = ['mldr', '/a/Ice.app/Ice', 'sock', '/p', '-AppleLanguages', '(en)']
        record = {'launch': {'app_arguments': 2}}
        self.assertEqual(runner.relaunch_argv({'record': record, 'start_arguments': ['-t', 'a b']}, own), [*own, '-t', 'a b'])
        self.assertEqual(runner.relaunch_argv({'record': record, 'start_arguments': []}, own), own)   # the next start is without them
        source = Path(runner.__file__).read_text()
        self.assertIn('subprocess.Popen(relaunch_argv(S, argv), stdout=out', source)   # the one place that starts such a generation

    def test_arguments_that_no_line_carries_are_refused(self):
        for given in ('-x', [1], ['a\nb'], ['a\tb'], ['a\0b']):
            with self.assertRaises(RuntimeError, msg=given):
                runner.standby_claim_arguments({'app_arguments': given})
        args = SimpleNamespace(standby_claim=True, language='en', locale='en_US')
        self.assertEqual(len(runner.claimed_argument_lines(args, {'app_arguments_extra': ['-x'] * 52})), 56)
        with self.assertRaises(RuntimeError):
            runner.claimed_argument_lines(args, {'app_arguments_extra': ['-x'] * 53})

    def test_supported_reads_the_sealed_launcher(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / 'arm-display').mkdir()
            self.assertFalse(runner.standby_generation_supported(d))
            (Path(d) / 'arm-display/launcher.c').write_text('int main(){}')
            self.assertFalse(runner.standby_generation_supported(d))
            (Path(d) / 'arm-display/launcher.c').write_text('getenv("LINUX_DISPLAY_BIND_CHANNEL")')
            self.assertTrue(runner.standby_generation_supported(d))
        self.assertTrue(runner.standby_generation_supported(ROOT / 'runtime'))


class FakeGeneration:
    """the launcher's side of the bind channel (launcher.c standby_bind)"""

    def __init__(self, chan):
        self.chan, self.got, self.returncode, self.pid = chan, None, None, 4242
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.thread.start()

    def run(self):
        self.chan.send(b'R 4242\n')
        data = self.chan.recv(65536)
        if not data:
            self.got = 'eof'
        else:
            self.got = data.decode()
            lines = self.got.split('\n')[1:]
            self.chan.send(b'B %d 0\n' % len([x for x in lines if x]))
        self.chan.close()
        self.returncode = 0

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        self.thread.join(timeout)
        return self.returncode

    def kill_tree(self):
        return []


class Bind(unittest.TestCase):
    def pair(self):
        ours, theirs = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        self.addCleanup(ours.close)
        return SimpleNamespace(bind=ours), FakeGeneration(theirs)

    def test_ready_then_bind_once(self):
        device, gen = self.pair()
        self.assertEqual(runner.standby_bind_message(device.bind, 5), ('R', ['4242']))
        lines = ['argv\t2\t/a/Ice.app/Ice', 'env\tLINUX_DISPLAY_APP_BUNDLE_ID=x.ice']
        self.assertEqual(runner.standby_bind_send(device.bind, lines), (2, 0))
        gen.wait(5)
        self.assertEqual(gen.got, 'bind 1\n' + ''.join(x + '\n' for x in lines))

    def test_unbound_generation_ends_when_the_runner_closes(self):
        device, gen = self.pair()
        runner.standby_bind_message(device.bind, 5)
        self.assertEqual(runner.standby_generation_end(device, gen, timeout=5), 0)
        self.assertEqual(gen.got, 'eof')
        self.assertIsNone(device.bind)

    def test_a_partial_bind_is_refused(self):
        # the generation applied 1 of 2 lines and refused none (an allocation failure counted as applied): the claimed app
        # would spawn without its bundle id, so the runner must not take it as bound
        ours, theirs = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        self.addCleanup(ours.close)
        self.addCleanup(theirs.close)
        theirs.send(b'B 1 0\n')
        with self.assertRaisesRegex(RuntimeError, 'applied 1 of 2 lines'):
            runner.standby_bind_send(ours, ['argv\t2\t/x/Ice.app/Ice', 'env\tLINUX_DISPLAY_APP_BUNDLE_ID=com.example.ice'], timeout=2)

    def test_a_silent_generation_is_an_error_not_a_hang(self):
        ours, theirs = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        self.addCleanup(ours.close)
        self.addCleanup(theirs.close)
        self.assertEqual(runner.standby_bind_message(ours, 0.2)[0], 'error')
        theirs.close()
        self.assertEqual(runner.standby_bind_message(ours, 0.2), ('eof', []))


class Reset(unittest.TestCase):
    def test_fallback_archives_stage_receipt_and_restores_seed(self):
        with tempfile.TemporaryDirectory() as d:
            prefix = Path(d)
            frames = prefix / 'frames'
            frames.mkdir()
            (frames / 'provider-stage-pid.txt').write_text('42')
            runner.standby_reset_frames(prefix, {'seed': b'owned'})
            self.assertFalse((frames / 'provider-stage-pid.txt').exists())
            self.assertEqual((frames / 'seed').read_bytes(), b'owned')
            self.assertEqual((prefix / 'frames.standby/provider-stage-pid.txt').read_text(), '42')


class Fallback(unittest.TestCase):
    def test_incompatible_bind_consumes_generation_and_launches_with_fresh_frames(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            control, users, seed = (root / name for name in ('control', 'users', 'seed'))
            for folder in (control, users, seed, root / 'frames'):
                folder.mkdir()
            frames = root / 'frames'
            (frames / 'provider-stage-pid.txt').write_text('42')
            (root / 'stdout.log').touch()
            (root / 'stderr.log').touch()
            ours, theirs = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
            self.addCleanup(ours.close)
            child = FakeGeneration(theirs)
            device = SimpleNamespace(bind=ours, pid=123, channel=Mock(), poll=lambda: None)
            server = Mock()
            server.__enter__ = lambda _self: server
            server.proc.pid = 2

            def make_server(*_: object) -> Mock:
                return server
            make_server.__enter__ = SimpleNamespace(guest_guarded=True)   # the guarded start guest_server_patch puts on it
            state = dict(
                args=SimpleNamespace(standby_claim=True, runtime_base_layer=None, relaunch_requests=True, relaunch_keep_server=True,
                                     device_host=True, seconds=100, textinputui_input=None,
                                     lsd_register_app=False, guest_root=False),
                generation=1, start=runner.time.monotonic(), prefix=root, run=root, control=control, app=root,
                app_copy=root, receipt={'executable': 'Profile', 'bundle_id': 'profile'}, users=users,
                standby_seed=seed, argv=['Profile'], env={}, integrity={'revoked': None}, bootstrap=None,
                record={'launch': {'argv': ['Profile']}, 'launch_orientation': {'orientation': 1}}, save=Mock(),
                seeded={'seed': b'owned'}, h=SimpleNamespace(Server=make_server, SERVER='darlingserver'),
                build={'artifacts': {'darlingserver': {'path': '/fake/darlingserver'}}},
            )
            claim = {'body': {}, 'taken_wall': runner.time.time()}
            generations = []

            class StartedFallback(Exception):
                pass

            def device_generation(prefix, host, gen, lines):
                generations.append(gen)
                if gen == 1:
                    return child
                self.assertEqual(gen, 2)
                self.assertEqual(child.got, 'eof')
                self.assertFalse((frames / 'provider-stage-pid.txt').exists())
                self.assertEqual((frames / 'seed').read_bytes(), b'owned')
                self.assertIn('env\tFROSTLINE_SCENE_INTERFACE_ORIENTATION=4', lines)
                raise StartedFallback

            def device_host_start(run, prefix, argv, env, *args, **kwargs):
                self.assertEqual(env['__mldr_ptracer'], '2:42')
                return device

            with patch.multiple(runner,
                                device_host_start=device_host_start, standby_generation_supported=Mock(return_value=True),
                                ptracer_for=Mock(return_value='2:42'), ptrace_policy=Mock(return_value=1),
                                descendants=Mock(return_value=[]), standby_settle=Mock(return_value=(0, 0)),
                                standby_wait=Mock(side_effect=[(None, 'bound'), (claim, 'claimed')]), device_generation=device_generation,
                                launch_orientation=Mock(return_value={'orientation': 4}),
                                pid_identity=Mock(return_value=SimpleNamespace(why_refused=lambda *_: None)),
                                relaunch_app_verify=Mock(return_value=('/claimed.app', {'bundle_id': 'claim', 'executable': 'Claim'})),
                                device_requests=Mock(return_value=['argv\t2\t/claimed.app/Claim']), device_reg_key=Mock(),
                                standby_lsd_kept=Mock(return_value=[]), standby_lsd_keep=Mock(), device_host_stop=Mock(),
                                record_unit_cgroup=Mock()):
                with self.assertRaises(StartedFallback):
                    runner._generations(state)
                runner._runner_end(state)
                runner.device_host_stop.assert_called_once_with(device, root)
            launch = json.loads((control / 'launch.json').read_text())
            self.assertEqual(launch['env']['__mldr_ptracer'], '2:42')
            self.assertEqual(generations, [1, 2])
            self.assertEqual((root / 'frames.standby/provider-stage-pid.txt').read_text(), '42')
            device.channel.close.assert_called_once()
            self.assertIn('device_generation_offset', runner._PARK_L_KEYS)


class StandbyHome(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.users = Path(root.name) / 'runner'
        self.staged = Path(root.name) / '.staged'
        self.users.mkdir()
        self.staged.mkdir()
        self.db = self.users / 'database.sqlite'
        self.db.write_bytes(b'standby')
        (self.staged / self.db.name).write_bytes(b'saved')
        self.identity = runner.pid_identity(ROOT / 'runtime')

    def holder(self, job):
        script = """
import subprocess, sys
with subprocess.Popen([sys.argv[1], '-c', sys.argv[2], sys.argv[3]], executable=sys.executable) as child:
    child.wait()
"""
        hold = """
import signal, sys
with open(sys.argv[1], 'rb'):
    print('holding', flush=True)
    signal.pause()
"""
        parent = subprocess.Popen([sys.executable, '-c', script, job, hold, str(self.db)],
                                  stdout=subprocess.PIPE, start_new_session=True)

        def cleanup():
            if parent.poll() is None:
                os.killpg(parent.pid, 9)
            parent.communicate(timeout=3)

        self.addCleanup(cleanup)
        self.assertEqual(parent.stdout.readline().strip(), b'holding')
        return parent

    def test_held_home_swaps_after_job_exits(self):
        parent = self.holder('securityd')
        original_inode = self.users.stat().st_ino
        jobs, _, installed = runner.standby_exchange_home(self.users, self.staged, parent, self.identity, {'securityd'}, anchor=self.users.parent,
                                         staged_id=self.staged_id())
        self.assertFalse(installed)
        self.assertEqual(list(jobs.values()), ['securityd'])
        self.assertEqual(self.db.read_bytes(), b'saved')
        self.assertEqual(self.staged.stat().st_ino, original_inode)
        self.assertEqual((self.staged / self.db.name).read_bytes(), b'standby')
        self.assertEqual(parent.wait(timeout=3), 0)

    def test_unknown_holder_leaves_home_intact_and_resumes_tree(self):
        parent = self.holder('unknown')
        with self.assertRaisesRegex(RuntimeError, 'cannot be restarted'):
            runner.standby_exchange_home(self.users, self.staged, parent, self.identity, {'securityd'}, anchor=self.users.parent,
                                         staged_id=self.staged_id())
        self.assertEqual(self.db.read_bytes(), b'standby')
        self.assertEqual((self.staged / self.db.name).read_bytes(), b'saved')
        self.assertTrue(all(not runner.standby_threads_stopped(pid) for pid in self.identity.tree(parent.pid)))

    def lsd_store(self):
        lsdb = self.users.parent / 'lsd'
        kept = self.users.parent / 'kept'
        lsdb.mkdir()
        kept.mkdir()
        for name in ('System-x-v2.csstore', 'SystemDataOnly-System-x-v2.csstore'):
            (lsdb / name).write_bytes(b'system only')
            (kept / name).write_bytes(b'system + app')
        pairs = runner.lsd_store_stage(self.users.parent, lsdb, sorted(kept.iterdir()), '.claim-')
        self.assertEqual({live.read_bytes() for _tmp, live in pairs}, {b'system only'})
        return lsdb, pairs

    def test_lsd_store_stage_never_writes_through_what_the_guest_left(self):
        # SEC-2525 F3: the staged names are in the device's prefix; a link or FIFO the guest planted there is replaced, never
        # written or chmodded through, and a linked store directory is refused
        lsdb = self.users.parent / 'lsd'
        kept = self.users.parent / 'kept'
        lsdb.mkdir()
        kept.mkdir()
        (kept / 'System-x-v2.csstore').write_bytes(b'system + app')
        (kept / 'SystemDataOnly-System-x-v2.csstore').write_bytes(b'data')
        outside = Path(self.enterContext(tempfile.TemporaryDirectory())) / 'canary'
        outside.write_bytes(b'canary')
        os.chmod(outside, 0o600)
        (lsdb / '.claim-System-x-v2.csstore').symlink_to(outside)
        os.mkfifo(lsdb / '.claim-SystemDataOnly-System-x-v2.csstore')
        old_umask = os.umask(0o077)   # SEC-2525-delta T2: the 0660 comes from fchmod, not from the box's umask (002 here)
        try:
            pairs = runner.lsd_store_stage(self.users.parent, lsdb, sorted(kept.iterdir()), '.claim-')
        finally:
            os.umask(old_umask)
        self.assertEqual(outside.read_bytes(), b'canary')
        self.assertEqual(stat.S_IMODE(outside.stat().st_mode), 0o600)
        for staged, _live in pairs:
            st = staged.lstat()
            self.assertTrue(stat.S_ISREG(st.st_mode))
            self.assertEqual(stat.S_IMODE(st.st_mode), 0o660)
        self.assertEqual(sorted(staged.read_bytes() for staged, _live in pairs), [b'data', b'system + app'])
        linked = self.users.parent / 'linked'
        linked.symlink_to(outside.parent)
        with self.assertRaises(OSError):
            runner.lsd_store_stage(self.users.parent, linked, sorted(kept.iterdir()), '.claim-')
        self.assertEqual(sorted(p.name for p in outside.parent.iterdir()), ['canary'])

    def test_the_claim_install_never_renames_through_a_swapped_store_folder(self):
        # SEC-2525-delta T2: the install renames by the lsd folder's descriptor below the guest root; a by-path rename would
        # follow a link the guest put in place of the folder and rename the names it finds there
        parent = self.holder('securityd')
        lsdb, pairs = self.lsd_store()
        outside = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for tmp, live in pairs:
            (outside / tmp.name).write_bytes(b'canary staged')
            (outside / live.name).write_bytes(b'canary live')
        before = {p.name: p.read_bytes() for p in outside.iterdir()}
        lsdb.rename(lsdb.with_name('lsd.away'))
        lsdb.symlink_to(outside)
        with self.assertRaises(OSError):
            runner.standby_exchange_home(self.users, None, parent, self.identity, {'securityd', 'lsd'}, lsd_store=pairs,
                                         anchor=self.users.parent)
        self.assertEqual({p.name: p.read_bytes() for p in outside.iterdir()}, before)

    def test_kept_lsd_store_goes_in_without_a_home_exchange(self):
        # lab 3 v196: a claim with no saved data still freezes the tree for the LaunchServices store; home holders stay up
        parent = self.holder('securityd')
        lsdb, pairs = self.lsd_store()
        jobs, _, installed = runner.standby_exchange_home(self.users, None, parent, self.identity, {'securityd', 'lsd'}, lsd_store=pairs,
                                                           anchor=self.users.parent)
        self.assertTrue(installed)
        self.assertEqual(jobs, {})
        self.assertEqual({live.read_bytes() for _tmp, live in pairs}, {b'system + app'})
        self.assertFalse(any(tmp.exists() for tmp, _live in pairs))
        self.assertEqual(self.db.read_bytes(), b'standby')
        self.assertIsNone(parent.poll(), 'securityd was not stopped: no home was exchanged')

    def test_running_lsd_restarts_with_the_kept_store(self):
        # lab 3 v196: the device host's ui prewarm starts lsd in a standby left 60 s; it must not keep (and later save) the old store
        parent = self.holder('lsd')
        lsdb, pairs = self.lsd_store()
        jobs, _, installed = runner.standby_exchange_home(self.users, None, parent, self.identity, {'lsd'}, lsd_store=pairs,
                                                           anchor=self.users.parent)
        self.assertTrue(installed)
        self.assertEqual(list(jobs.values()), ['lsd'])
        self.assertEqual({live.read_bytes() for _tmp, live in pairs}, {b'system + app'})
        self.assertEqual(parent.wait(timeout=3), 0)

    def test_running_lsd_without_relaunch_keeps_the_registration(self):
        parent = self.holder('lsd')
        lsdb, pairs = self.lsd_store()
        jobs, _, installed = runner.standby_exchange_home(self.users, None, parent, self.identity, {'securityd'}, lsd_store=pairs,
                                                           anchor=self.users.parent)
        self.assertFalse(installed)
        self.assertEqual(jobs, {})
        self.assertEqual({live.read_bytes() for _tmp, live in pairs}, {b'system only'})
        self.assertIsNone(parent.poll())

    def test_kept_store_only_where_plain_up_would_skip_registration(self):
        import types
        root = self.users.parent / 'stores'
        args = types.SimpleNamespace(lsd_system_store=str(root), lsd_register_app=True, daemon_logs=None, guest_root=True)
        record = {'lsd_system_store': {'source': 'cache', 'key': 'k1'}, 'lsd_register_app': {'bundles': ['/Volumes/SystemRoot/a.app']}}
        app = self.users.parent / 'A.app'
        app.mkdir()
        (app / 'Info.plist').write_bytes(runner.plistlib.dumps({'CFBundleExecutable': 'A'}))
        (app / 'A').write_bytes(b'exe')
        source = self.users.parent / 'src'
        self.assertEqual(runner.standby_lsd_kept(args, record, app, source), [], 'nothing kept yet')
        adir = root / ('app-' + runner.lsd_app_store_key('k1', app, source))
        adir.mkdir(parents=True)
        (adir / 'System-x-v2.csstore').write_bytes(b's')
        self.assertEqual(runner.standby_lsd_kept(args, record, app, source), [], 'an incomplete store is not used')
        self.assertFalse(adir.exists(), 'and it goes: it would block each later save')
        adir.mkdir()
        (adir / 'System-x-v2.csstore').write_bytes(b's')
        (adir / 'complete.json').write_text(json.dumps({'files': {'System-x-v2.csstore': runner.hashlib.sha256(b's').hexdigest()}}))   # as lsd_store_save writes it
        self.assertEqual(runner.standby_lsd_kept(args, record, app, source), [adir / 'System-x-v2.csstore'])
        for change in ({'daemon_logs': 'lsregister'}, {'lsd_register_app': False}):
            self.assertEqual(runner.standby_lsd_kept(types.SimpleNamespace(**dict(vars(args), **change)), record, app, source), [], change)
        # D355: a standby at uid 501 reads the app's store kept at 501, under its own key
        self.assertEqual(runner.standby_lsd_kept(types.SimpleNamespace(**dict(vars(args), guest_root=False)), record, app, source), [])
        seeded = dict(record, lsd_system_store={'source': 'seed', 'key': 'k1'})
        self.assertEqual(runner.standby_lsd_kept(args, seeded, app, source), [], 'a launch that seeds the system store registers')
        # a claim keeps what it registers under the same key, where nothing is kept yet, and never where a plain up would keep nothing
        with patch.object(runner, 'lsd_app_store_keep') as keep:
            prefix = self.users.parent / 'p'
            self.assertFalse(runner.standby_lsd_keep(args, record, app, source, prefix), 'it is kept already')
            self.assertFalse(runner.standby_lsd_keep(args, seeded, app, source, prefix))
            (adir / 'complete.json').unlink()
            self.assertTrue(runner.standby_lsd_keep(args, record, app, source, prefix))
            for _ in range(100):
                if keep.called:
                    break
                time.sleep(0.01)
            keep.assert_called_once_with(prefix, prefix / 'shared-resources/var/db/lsd', adir, adir.name.removeprefix('app-'), str(app.resolve()), user=False)
            (adir / 'complete.json').write_text('{}')
        two = dict(record, lsd_register_app={'bundles': ['a', 'b']})
        self.assertEqual(runner.standby_lsd_kept(args, two, app, source), [], 'a UI test runner bundle is registered too')

    def test_prepare_home_makes_no_folder_through_a_link(self):
        outside = self.users.parent / 'outside'
        (outside / 'Caches').mkdir(parents=True)
        (self.users / 'Library').symlink_to(outside, target_is_directory=True)
        refused = runner.standby_prepare_home(self.users.parent, self.users, 'org.example.profile', 'org.example.app')
        self.assertEqual(sorted(os.listdir(outside)), ['Caches'])
        self.assertEqual(os.listdir(outside / 'Caches'), [])
        self.assertEqual([r['path'] for r in refused], ['Library/Caches/org.example.app',
                                                         'Library/Application Support/org.example.app/RCTAsyncLocalStorage_V1'])
        self.assertEqual(runner.standby_prepare_home(self.users.parent, self.staged, 'org.example.profile', 'org.example.app'), [])
        self.assertTrue((self.staged / 'Library/Application Support/org.example.app/RCTAsyncLocalStorage_V1').is_dir())

    def test_exchange_renames_by_folder_fd_and_never_through_a_link(self):
        base = self.users.parent / 'w'
        outside = self.users.parent / 'outside/Users'
        for home, data in (('runner', b'outside home'), ('.staged', b'outside staged')):
            (outside / home).mkdir(parents=True)
            (outside / home / 'database.sqlite').write_bytes(data)
        (base / 'p').mkdir(parents=True)
        (base / 'p/Users').symlink_to(outside, target_is_directory=True)
        device = subprocess.Popen([sys.executable, '-c', 'import signal; signal.pause()'], start_new_session=True)
        self.addCleanup(device.wait, 3)
        self.addCleanup(device.kill)
        with self.assertRaises(OSError):
            runner.standby_exchange_home(base / 'p/Users/runner', base / 'p/Users/.staged', device, self.identity, set(), anchor=base)
        self.assertEqual((outside / 'runner/database.sqlite').read_bytes(), b'outside home')
        self.assertEqual((outside / '.staged/database.sqlite').read_bytes(), b'outside staged')
        self.assertIsNone(device.poll())

    def staged_id(self):
        st = os.lstat(self.staged)
        return st.st_dev, st.st_ino

    def test_the_exchange_takes_only_the_folder_the_claim_staged(self):
        outside = self.users.parent / 'outside'
        outside.mkdir()
        (outside / self.db.name).write_bytes(b'outside')
        noted = self.staged_id()
        for what in ('a link', 'another folder'):
            with self.subTest(what=what):
                aside = self.users.parent / ('.staged.' + what.replace(' ', '-'))
                os.rename(self.staged, aside)
                if what == 'a link':
                    self.staged.symlink_to(outside, target_is_directory=True)
                else:
                    self.staged.mkdir()
                device = subprocess.Popen([sys.executable, '-c', 'import signal; signal.pause()'], start_new_session=True)
                self.addCleanup(device.wait, 3)
                self.addCleanup(device.kill)
                with self.assertRaises(OSError):
                    runner.standby_exchange_home(self.users, self.staged, device, self.identity, set(), anchor=self.users.parent,
                                                 staged_id=noted)
                self.assertFalse(self.users.is_symlink())
                self.assertEqual(self.db.read_bytes(), b'standby')
                self.assertIsNone(device.poll())
                if what == 'a link':
                    self.staged.unlink()
                else:
                    self.staged.rmdir()
                os.rename(aside, self.staged)

    def test_the_claim_copy_is_made_by_folder_fd(self):
        base = self.users.parent / 'w'
        outside = self.users.parent / 'outside/Users'
        (outside / 'runner').mkdir(parents=True)
        (outside / 'runner/database.sqlite').write_bytes(b'outside home')
        (base / 'p').mkdir(parents=True)
        (base / 'p/Users').symlink_to(outside, target_is_directory=True)
        with self.assertRaises(OSError):
            runner.stage_claim_home(base, base / 'p/Users/runner')
        self.assertEqual(os.listdir(outside), ['runner'])
        staged, ident = runner.stage_claim_home(self.users.parent, self.users)
        self.assertEqual((staged / self.db.name).read_bytes(), b'standby')
        self.assertEqual(ident, (os.lstat(staged).st_dev, os.lstat(staged).st_ino))
        self.assertTrue(staged.name.startswith('.claim-home-'))

    def test_saved_alias_restores_without_rewriting_live_inode(self):
        prefix = self.users.parent
        for home in (self.users, self.staged):
            (home / 'alias').symlink_to('.', target_is_directory=True)
        store = prefix / 'store'
        (store / 'home/alias').mkdir(parents=True)
        (store / 'home/alias' / self.db.name).write_bytes(b'restored')
        with self.db.open('rb') as old_fd:
            restored = runner.app_data_restore(self.staged, store, set(), prefix, staged=True)
            self.assertEqual(restored['files'], 1)
            self.assertEqual(old_fd.read(), b'standby')
        self.assertEqual((self.staged / self.db.name).read_bytes(), b'restored')

    def test_staged_restore_keeps_seed_link_and_live_target(self):
        prefix = self.users.parent
        (self.staged / 'link').symlink_to(self.users, target_is_directory=True)
        store = prefix / 'store'
        (store / 'home/link').mkdir(parents=True)
        (store / 'home/link' / self.db.name).write_bytes(b'overwrite')
        restored = runner.app_data_restore(self.staged, store, set(), prefix, staged=True)
        self.assertEqual(restored['files'], 0)
        self.assertEqual(self.db.read_bytes(), b'standby')
        self.assertFalse((prefix / '.frostline-appdata.json').exists())


class ClaimTransition(unittest.TestCase):
    def test_a_teardown_that_owns_the_control_lock_wins_over_bind(self):
        with tempfile.TemporaryDirectory() as d:
            control = Path(d)
            fd = os.open(control, os.O_RDONLY | os.O_DIRECTORY)
            self.addCleanup(os.close, fd)
            fcntl.flock(fd, fcntl.LOCK_EX)
            started, finished = threading.Event(), threading.Event()
            outcome = []

            def claim():
                started.set()
                try:
                    with runner.standby_transition(control):
                        outcome.append('bind')
                except Exception as error:
                    outcome.append(str(error))
                finally:
                    finished.set()

            worker = threading.Thread(target=claim)
            worker.start()
            try:
                self.assertTrue(started.wait(2))
                self.assertFalse(finished.wait(0.1))
                (control / 'teardown').touch()
            finally:
                fcntl.flock(fd, fcntl.LOCK_UN)
                worker.join(2)
            self.assertEqual(outcome, ['the standby claim was cancelled'])


class FakeDevice:
    pid, returncode = 1, None

    def poll(self):
        return self.returncode


class Wait(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.ctl = Path(tmp.name)
        self.dead = threading.Event()

    def test_idle_expiry_ends_the_wait_before_a_claim(self):
        (self.ctl / runner.STANDBY_EXPIRE).write_text('{}')
        (self.ctl / runner.STANDBY_CLAIM).write_text('{}')
        self.assertEqual(runner.standby_wait(self.ctl, FakeDevice(), 5, self.dead, None), (None, 'idle expiry'))
        self.assertTrue((self.ctl / runner.STANDBY_CLAIM).exists())   # never taken

    def test_a_dead_standby_generation_ends_the_wait(self):
        pre = SimpleNamespace(poll=lambda: 9, returncode=9)
        self.assertEqual(runner.standby_wait(self.ctl, FakeDevice(), 5, self.dead, None, pre=pre),
                         (None, 'standby generation exited (9)'))

    def test_teardown_still_first(self):
        (self.ctl / 'teardown').write_text('')
        (self.ctl / runner.STANDBY_EXPIRE).write_text('{}')
        self.assertEqual(runner.standby_wait(self.ctl, FakeDevice(), 5, self.dead, None), (None, 'teardown'))


if __name__ == '__main__':
    unittest.main()
