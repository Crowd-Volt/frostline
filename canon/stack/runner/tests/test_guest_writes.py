"""SEC-H2: the runner runs unconfined, as the account, and the app may unlink, rename and symlink anything below
its write root (the run folder, with p/ and p/frames/ below it). The runner must never write, append, rename into or remove through
a link or FIFO the app left there, at the last name or at any folder above it. Every case plants what a confined app can and checks
that a canary file outside the root is untouched. Host-only; the runner module is loaded from source."""
import ast
import contextlib
import importlib.util
import os
import stat
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[4]
RUN_PY = ROOT / 'runtime/app-runner/run.py'
spec = importlib.util.spec_from_file_location('provider_runner_guest_writes', RUN_PY)
runner = importlib.util.module_from_spec(spec)
spec.loader.exec_module(runner)

CANARY = b'# canary: the account file a guest link points at\n'


class GuestRoot(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        self.rundir = base / 'launch/r/20261210T000000Z-abcd'
        self.prefix = self.rundir / 'p'
        (self.prefix / 'frames').mkdir(parents=True)
        self.home = base / 'home'
        self.home.mkdir()
        self.canary = self.home / '.bashrc'
        self.canary.write_bytes(CANARY)

    def assert_canary(self):
        self.assertEqual(self.canary.read_bytes(), CANARY)
        self.assertEqual(sorted(os.listdir(self.home)), ['.bashrc'])

    def plant(self, path, target=None):
        """the app's move: its own file at PATH unlinked, a link to the account's file left in its place"""
        with contextlib.suppress(FileNotFoundError):
            os.unlink(path)
        os.symlink(self.canary if target is None else target, path)
        return path

    def swap_frames(self):
        """the app's other move: frames/ renamed away and a link to an account folder put in its place"""
        os.rename(self.prefix / 'frames', self.prefix / 'frames.away')
        os.symlink(self.home, self.prefix / 'frames')


class RelaunchLogs(GuestRoot):
    """F1: the runner reopens stdout.log / stderr.log for every relaunch and hands them to the next generation"""

    def test_a_linked_log_is_replaced_and_its_target_never_appended_to(self):
        self.plant(self.rundir / 'stderr.log')
        notes = []
        with runner.guest_log(self.rundir, self.rundir / 'stderr.log', False, notes) as err:
            err.write(b'echo appended-by-the-app\n')
        self.assert_canary()
        log = self.rundir / 'stderr.log'
        self.assertTrue(stat.S_ISREG(os.lstat(log).st_mode))
        text = log.read_text()
        self.assertIn('frostline-guest-log-replaced name=stderr.log was=ELOOP', text)
        self.assertTrue(text.endswith('echo appended-by-the-app\n'))
        self.assertEqual(len(notes), 1)

    def test_a_fifo_at_the_log_does_not_block_the_runner(self):
        os.mkfifo(self.rundir / 'stdout.log')
        done = []

        def reopen():
            with runner.guest_log(self.rundir, self.rundir / 'stdout.log') as out:
                out.write(b'x\n')
            done.append(True)
        t = threading.Thread(target=reopen, daemon=True)
        t.start()
        t.join(5)
        self.assertEqual(done, [True], 'reopening a FIFO at stdout.log blocked')
        self.assertTrue(stat.S_ISREG(os.lstat(self.rundir / 'stdout.log').st_mode))

    def test_the_runners_own_log_is_appended_to_as_before(self):
        (self.rundir / 'stderr.log').write_bytes(b'generation 1\n')
        notes = []
        with runner.guest_log(self.rundir, self.rundir / 'stderr.log', False, notes) as err:
            self.assertEqual(err.name, str(self.rundir / 'stderr.log'))
            err.write(b'generation 2\n')
        self.assertEqual((self.rundir / 'stderr.log').read_bytes(), b'generation 1\ngeneration 2\n')
        self.assertEqual(notes, [])

    def test_a_fresh_log_refuses_a_planted_link(self):
        self.plant(self.rundir / 'stdout.log')
        with self.assertRaises(FileExistsError):
            runner.guest_log(self.rundir, self.rundir / 'stdout.log', True)
        self.assert_canary()

    def test_the_generations_open_the_logs_only_through_guest_log(self):
        """the relaunch (stdout/stderr for each generation) and the server-death line: no open by path in _generations"""
        tree = ast.parse(RUN_PY.read_text())
        fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == '_generations')
        src = ast.get_source_segment(RUN_PY.read_text(), fn)
        for bad in ("(run / 'stdout.log').open(", "(run / 'stderr.log').open("):
            self.assertNotIn(bad, src)
        self.assertGreaterEqual(src.count('guest_log(run, run / '), 3)


class RecordWriter(GuestRoot):
    """F1: result.json and frames/shader-counters.json, written while and after the app runs"""

    def writer(self):
        (self.rundir / 'stderr.log').write_bytes(b'')
        record = {'status': 'running'}
        args = SimpleNamespace(full_record=False)
        secrets_ = {'redact': [], 'argv_mask': None}
        return runner.record_writer(record, args, self.rundir, secrets_, lambda: str(self.prefix))

    def test_result_json_never_goes_through_a_link_at_its_name_or_its_old_temp_name(self):
        _compact, _changed, _counts, save = self.writer()
        self.plant(self.rundir / 'result.json')
        self.plant(self.rundir / ('.result.json.%d.tmp' % threading.get_ident()))   # the name the runner used to write first
        save()
        self.assert_canary()
        self.assertTrue(stat.S_ISREG(os.lstat(self.rundir / 'result.json').st_mode))
        self.assertIn('"status":"running"', (self.rundir / 'result.json').read_text())

    def test_shader_counters_never_go_through_a_link_or_into_a_swapped_frames(self):
        _compact, _changed, shader_counts, _save = self.writer()
        self.plant(self.prefix / 'frames/shader-counters.tmp')   # the temp name the runner used to write first
        shader_counts()
        self.assert_canary()
        self.assertTrue(stat.S_ISREG(os.lstat(self.prefix / 'frames/shader-counters.json').st_mode))
        self.swap_frames()
        shader_counts()   # refused (a link where frames/ was), quietly: the counters are a convenience
        self.assert_canary()


class FramesAndPrefix(GuestRoot):
    """F5: frames/ and p/ are below the write root; a folder swapped for a link must not take a write or delete with it"""

    def test_child_secret_files_never_land_in_a_swapped_frames(self):
        secrets_ = {'nonce': 'n0nce', 'args': [], 'env': {'TOKEN': 'value'}, 'order': []}
        self.swap_frames()
        with self.assertRaises(OSError):
            runner.write_child_env(str(self.prefix), secrets_)
        self.assert_canary()

    def test_removing_the_child_secret_files_never_follows_a_swapped_frames(self):
        (self.home / '.fl-child-env').write_bytes(b'account file')
        self.swap_frames()
        runner.remove_child_secret_files(str(self.prefix))
        self.assertEqual((self.home / '.fl-child-env').read_bytes(), b'account file')

    def test_archiving_frames_never_moves_an_account_folder(self):
        self.swap_frames()
        with self.assertRaises(OSError):
            runner.archive_dir(str(self.prefix), self.prefix / 'frames' / '.bashrc', 'frames.g1')
        self.assert_canary()

    def test_a_write_into_a_swapped_prefix_is_refused(self):
        os.rename(self.prefix, self.rundir / 'p.away')
        os.symlink(self.home, self.prefix)
        root = runner.guest_root(self.prefix)
        for call in (lambda: runner.guest_write(root, self.prefix / '.frostline-appdata.json', b'{}'),
                     lambda: runner.guest_mkdir(root, self.prefix / 'frames'),
                     lambda: runner.guest_unlink(root, self.prefix / '.bashrc'),
                     lambda: runner.guest_rmtree(root, self.prefix / 'Users')):
            with self.assertRaises(OSError):
                call()
        self.assert_canary()

    def test_the_relaunch_sees_a_replaced_prefix(self):
        before = runner.prefix_identity(self.prefix)
        self.assertIsNotNone(before)
        os.rename(self.prefix, self.rundir / 'p.away')
        os.symlink(self.home, self.prefix)
        self.assertIsNone(runner.prefix_identity(self.prefix))
        os.unlink(self.prefix)
        os.mkdir(self.prefix)
        self.assertNotEqual(runner.prefix_identity(self.prefix), before)

    def test_the_relaunch_refusal_is_wired_into_the_generations_and_survives_a_park(self):
        """SEC-2525 L2: the refusal itself, not only prefix_identity: _generations checks S['prefix_id'] (unknown = refused) before
        any relaunch step and ends the run; main takes prefix_id right after make_prefix; a park carries it"""
        text = RUN_PY.read_text()
        tree = ast.parse(text)
        fns = {n.name: n for n in tree.body if isinstance(n, ast.FunctionDef)}
        refusals = [n for n in ast.walk(fns['_generations']) if isinstance(n, ast.If)
                    and any(isinstance(c, ast.Call) and getattr(c.func, 'id', None) == 'prefix_identity' for c in ast.walk(n.test))]
        self.assertEqual(len(refusals), 1)
        test_src = ast.get_source_segment(text, refusals[0].test)
        self.assertIn("S.get('prefix_id') is None", test_src)
        body = ''.join(ast.get_source_segment(text, b) for b in refusals[0].body)
        self.assertIn('relaunch_refused', body)
        self.assertTrue(any(isinstance(b, ast.Break) for b in refusals[0].body))
        main = ast.get_source_segment(text, fns['main'])
        self.assertLess(main.index('prefix_id = prefix_identity(prefix)'), main.index('_gen_state = dict(locals())'))
        self.assertLess(main.index('h.make_prefix('), main.index('prefix_id = prefix_identity(prefix)'))
        self.assertIn('prefix_id', runner._PARK_S_KEYS)

    def test_no_copy_of_the_app_s_program_lies_in_the_prefix(self):
        """the prefix is memory: the copy (bin/hello, which nothing started) held as much as the program is large, in every device"""
        calls = [n for n in ast.walk(ast.parse(RUN_PY.read_text())) if isinstance(n, ast.Call) and getattr(n.func, 'attr', None) == 'make_prefix']
        self.assertEqual([ast.unparse(n.args[2]) for n in calls], ['None'])

    def test_a_hard_linked_log_is_replaced_not_appended_to(self):
        """SEC-2525 L1: a second name for a file (Landlock refuses host files across roots, but not the guest's own)"""
        other = self.rundir / 'guest-owned'
        other.write_bytes(CANARY)
        os.link(other, self.rundir / 'stderr.log')
        notes = []
        with runner.guest_log(self.rundir, self.rundir / 'stderr.log', False, notes) as err:
            err.write(b'generation 2\n')
        self.assertEqual(other.read_bytes(), CANARY)
        self.assertEqual(os.lstat(self.rundir / 'stderr.log').st_nlink, 1)
        self.assertIn('links=2', notes[0])

    def test_a_missing_log_is_made_without_a_replaced_note(self):
        """REV-2525 F5: a log not made yet (darlingserver died before generation 1) is no guest attack"""
        notes = []
        with runner.guest_log(self.rundir, self.rundir / 'stderr.log', False, notes) as err:
            err.write(b'frostline-server-died pid=1\n')
        self.assertEqual(notes, [])
        self.assertEqual((self.rundir / 'stderr.log').read_bytes(), b'frostline-server-died pid=1\n')

    def test_a_refused_relaunch_says_so_in_the_logs(self):
        """REV-2525 F7: the refusal prints one line to the runner's stderr and the run's stderr.log (through guest_log)"""
        text = RUN_PY.read_text()
        tree = ast.parse(text)
        gens = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == '_generations')
        refusal = next(n for n in ast.walk(gens) if isinstance(n, ast.If)
                       and any(isinstance(c, ast.Call) and getattr(c.func, 'id', None) == 'prefix_identity' for c in ast.walk(n.test)))
        body = ''.join(ast.get_source_segment(text, b) for b in refusal.body)
        self.assertIn('frostline-relaunch-refused reason=prefix-replaced', body)
        self.assertIn('guest_log(run, run / \'stderr.log\')', body)
        self.assertIn('sys.stderr.write(line)', body)

    def test_a_state_from_copy_keeps_times_and_extended_attributes(self):
        """REV-2525 F6: what shutil.copytree (copy2, copystat) kept"""
        src = self.rundir / 'state'
        (src / 'Library').mkdir(parents=True)
        f = src / 'Library/a.txt'
        f.write_bytes(b'a')
        try:
            os.setxattr(f, 'user.com.apple.metadata', b'darwin')
        except OSError:
            self.skipTest('no user xattrs on this filesystem')
        os.utime(f, ns=(1_000_000_000_000_000_000, 1_500_000_000_000_000_000))
        os.utime(src / 'Library', ns=(1_100_000_000_000_000_000, 1_600_000_000_000_000_000))
        os.symlink('a.txt', src / 'Library/link')
        os.utime(src / 'Library/link', ns=(1_200_000_000_000_000_000, 1_700_000_000_000_000_000), follow_symlinks=False)
        os.utime(src / 'Library', ns=(1_100_000_000_000_000_000, 1_600_000_000_000_000_000))
        users = self.prefix / 'Users/runner'
        users.parent.mkdir(parents=True)
        runner.guest_copytree(self.rundir, src, runner.guest_root(self.prefix), users)
        self.assertEqual(os.getxattr(users / 'Library/a.txt', 'user.com.apple.metadata'), b'darwin')
        self.assertEqual(os.stat(users / 'Library/a.txt').st_mtime_ns, 1_500_000_000_000_000_000)
        self.assertEqual(os.stat(users / 'Library').st_mtime_ns, 1_600_000_000_000_000_000)
        self.assertEqual(os.lstat(users / 'Library/link').st_mtime_ns, 1_700_000_000_000_000_000)

    def test_a_home_reset_write_replaces_a_link_and_never_writes_through_it(self):
        users = self.prefix / 'Users/runner/Library/Preferences'
        users.mkdir(parents=True)
        self.plant(users / 'app.plist')
        runner.guest_write(runner.guest_root(self.prefix), users / 'app.plist', b'seed bytes', parents=True)
        self.assert_canary()
        self.assertEqual((users / 'app.plist').read_bytes(), b'seed bytes')

    def test_rmtree_removes_links_below_it_not_their_targets(self):
        seed = self.prefix / 'Users/.claim-home-x'
        seed.mkdir(parents=True)
        self.plant(seed / 'link')
        runner.guest_rmtree(runner.guest_root(self.prefix), seed)
        self.assertFalse(seed.exists())
        self.assert_canary()

    def test_a_state_from_copy_copies_links_as_links_and_refuses_a_swapped_source(self):
        src = self.rundir / 'state'
        (src / 'Library').mkdir(parents=True)
        (src / 'Library/a.txt').write_bytes(b'a')
        os.symlink(self.canary, src / 'Library/link')
        users = self.prefix / 'Users/runner'
        users.parent.mkdir(parents=True)
        runner.guest_copytree(self.rundir, src, runner.guest_root(self.prefix), users)
        self.assertEqual((users / 'Library/a.txt').read_bytes(), b'a')
        self.assertEqual(os.readlink(users / 'Library/link'), str(self.canary))
        os.rename(src / 'Library', src / 'Library.away')
        os.symlink(self.home, src / 'Library')
        with self.assertRaises(OSError):
            runner.guest_copytree(self.rundir, src / 'Library', runner.guest_root(self.prefix), self.prefix / 'Users/other')
        self.assertFalse((self.prefix / 'Users/other/.bashrc').exists())


class TmpGrant(unittest.TestCase):
    """SEC-H2: R/tmp is no guest write root (the core and the tools stage there); of the device's own data (launch.py --device-data,
    STATE/appdata/<device>) only its Indium shader cache is, made by launch.py, never by the runner"""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.out = Path(tmp.name)
        self.own = self.out / 'appdata/d1'
        self.own.mkdir(parents=True)
        self.cache = self.own / '.frostline-indium'
        self.env = ['FROSTLINE_CHILD_ENV_FROSTLINE_INDIUM_CACHE=%s' % self.cache]

    def test_no_cache_asked_grants_nothing(self):
        self.assertEqual(runner.indium_cache_grant(self.own, []), [])
        self.assertEqual(runner.indium_cache_grant(None, self.env), [])

    def test_the_host_made_cache_folder_is_granted_and_never_made_here(self):
        self.assertEqual(runner.indium_cache_grant(self.own, self.env), [])
        self.assertFalse(os.path.lexists(self.cache))
        self.cache.mkdir(mode=0o700)
        self.assertEqual(runner.indium_cache_grant(self.own, self.env), [str(self.cache)])

    def test_a_linked_or_shared_cache_folder_is_not_granted(self):
        os.symlink(self.out, self.cache)
        self.assertEqual(runner.indium_cache_grant(self.own, self.env), [])
        os.unlink(self.cache)
        self.cache.mkdir(mode=0o777)
        os.chmod(self.cache, 0o777)
        self.assertEqual(runner.indium_cache_grant(self.own, self.env), [])

    def test_a_cache_outside_the_devices_own_folder_is_not_granted(self):
        for elsewhere in (self.out / 'tmp/flindium-cache', self.out / 'appdata/d2/.frostline-indium', self.own / 'other'):
            elsewhere.mkdir(parents=True, mode=0o700)
            self.assertEqual(runner.indium_cache_grant(self.own, ['FROSTLINE_CHILD_ENV_FROSTLINE_INDIUM_CACHE=%s' % elsewhere]), [])

    def test_the_daemon_cache_is_its_own_folder_for_the_device_host_only(self):
        """SEC-3490 F1: Mesa's entries are native code iconservicesagent runs, so its cache is DEVICE_DATA/.frostline-indium-daemon,
        granted in the device host's argv only (a generation's never names it) and never the app's .frostline-indium"""
        daemon = self.own / '.frostline-indium-daemon'
        grant = lambda path: runner.indium_cache_grant(self.own, None, path and str(path), runner.INDIUM_CACHE + '-daemon')
        self.assertEqual(grant(daemon), [])   # never made here
        daemon.mkdir(mode=0o700)
        self.cache.mkdir(mode=0o700)
        self.assertEqual(grant(daemon), [str(daemon)])
        self.assertEqual(grant(self.cache), [])   # the app's cache is not the daemon's
        self.assertEqual(grant(None), [])
        self.assertEqual(runner.indium_cache_grant(self.own, ['FROSTLINE_CHILD_ENV_FROSTLINE_INDIUM_CACHE=%s' % daemon]), [])
        src = RUN_PY.read_text()
        self.assertIn('device_host_start(run, prefix, host_argv, dict(env, LINUX_DISPLAY_DAEMON_INDIUM_CACHE=dcache[0]) if dcache else env', src)
        self.assertEqual(src.count('args.daemon_indium_cache'), 1)   # read in the device host branch only

    def test_the_guest_argv_names_no_r_tmp_root(self):
        src = RUN_PY.read_text()
        self.assertNotIn("['--allow-output', str(workspace.output_root() / 'tmp')]", src)
        self.assertIn('indium_cache_grant(args.device_data, args.child_env)', src)


class HostMadeDeviceData(unittest.TestCase):
    """launch.py makes the device's own folder and its Indium cache on the host and names them to the runner"""

    def setUp(self):
        old = os.umask(0o022)
        self.addCleanup(os.umask, old)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        spec = importlib.util.spec_from_file_location('launch_device_data', ROOT / 'canon/stack/runner/launch.py')
        self.launch = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.launch)
        self.launch.FL_STATE = self.state = Path(tmp.name)

    def test_the_device_folder_is_made_and_checked(self):
        self.assertIsNone(self.launch.device_data_dir({}))
        d = self.launch.device_data_dir({'FROSTLINE_DEVICE_DATA': str(self.state / 'appdata/d1')})
        self.assertEqual(d, self.state / 'appdata/d1')
        self.assertFalse(os.stat(d).st_mode & 0o022)
        for bad in (self.state / 'tmp', self.state / 'appdata/.x', self.state / 'appdata/d1/sub'):
            with self.assertRaises(SystemExit):
                self.launch.device_data_dir({'FROSTLINE_DEVICE_DATA': str(bad)})
        shared = self.state / 'appdata/d3'   # a device folder an earlier up made under umask 002 is still the device's
        shared.mkdir(mode=0o775)
        shared.chmod(0o775)
        self.assertEqual(self.launch.device_data_dir({'FROSTLINE_DEVICE_DATA': str(shared)}), shared)
        (self.state / 'appdata/d2').symlink_to(self.state / 'appdata/d1')
        with self.assertRaises(SystemExit):
            self.launch.device_data_dir({'FROSTLINE_DEVICE_DATA': str(self.state / 'appdata/d2')})

    def test_the_indium_cache_is_the_devices_own(self):
        src = (ROOT / 'canon/stack/runner/launch.py').read_text()
        self.assertNotIn("FL_TMP / 'flindium-cache'", src)
        self.assertIn("cache = private_dir(device_data / '.frostline-indium', 'Indium shader cache')", src)
        self.assertIn("flags += ['--device-data', str(device_data)] if device_data else []", src)
        self.assertIn("'--child-env=FROSTLINE_CHILD_ENV_FROSTLINE_INDIUM_CACHE=%s' % cache", src)
        # SEC-3490 F1/F2: a Metal daemon never widens the app's grant; it gets its own folder, for the device host only
        self.assertIn("if device_data and ('indiummetal' in tokens or ut_indium) and 'noshadercache' not in tokens:", src)
        self.assertIn("private_dir(device_data / '.frostline-indium-daemon', 'Indium daemon shader cache')", src)
        self.assertEqual(self.launch.private_dir(self.state / '.frostline-indium', 'cache'), self.state / '.frostline-indium')
        self.assertEqual(runner.INDIUM_CACHE, '.frostline-indium')
        up = (ROOT / 'canon/stack/tools/frostline_commands/up_effects.py').read_text()   # `up` names the device's own folder
        self.assertIn('env["FROSTLINE_DEVICE_DATA"] = str(\n            host.APP_DATA / host.app_data_key(variant=s.get("variant"))\n        )', up)

if __name__ == '__main__':
    unittest.main()
