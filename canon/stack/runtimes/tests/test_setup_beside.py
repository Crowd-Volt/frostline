"""`frostline setup --key 27.2`: a runtime beside the default one. Its version is name enough, the room is said before anything is fetched, an
installed machine gets one command that works, and an update makes the launch inputs of every such runtime again. What a plain
`frostline setup` says for the default runtime stays what it was. Fake runtimes and fake steps; nothing is fetched, no Apple bytes.
Run: python3 canon/stack/runtimes/tests/test_setup_beside.py"""
import argparse
import contextlib
import fcntl
import io
import json
import os
import pwd
import re
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fake_runtime as F   # noqa: E402

STACK = F.RUNTIMES.parent
sys.path.insert(0, str(STACK / 'tools'))
import frostline_setup as S   # noqa: E402
import frostline_ui as U   # noqa: E402

KEY, DEFAULT, STORE = 'ios-27.2-24B8117-arm64', S.DEFAULT_KEY, '/var/lib/frostline'
INSTALL = (STACK / 'kit/install.sh').read_text()
CORE = (STACK / 'tools/frostline_core.py').read_text()
OWN = S.RD.own_caches()['24B8117']   # where the libraries of iOS 27.2 lie
QUIET = re.search(r"^LS_DEVICE = '(\w+)'", CORE, re.M)[1]   # the kit's own device, that no person names


class Fetched(Exception):
    """the first byte would have been asked for here"""


class Beside(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.home, self.cache = Path(t.name).resolve() / 'kit', Path(t.name).resolve() / 'cache'
        (self.home / 'stack').mkdir(parents=True)
        (self.home / 'stack/KIT-FILES.json').write_text(json.dumps({'content_sha256': 'kit-now'}))
        self.cache.mkdir()
        self.state = self.cache.parent / 'state'
        self.state.mkdir()

    def lay_down(self, key):
        S.layer_dir(self.cache, key).mkdir(parents=True)
        (self.cache / 'runtimes' / (key + '.setup.json')).write_text('{}')

    def machine(self, **runtimes):
        (self.state / 'machine.json').write_text(json.dumps({'kit_recipe_sha256': 'kit-now', 'runtimes': {
            k: {'kit_recipe_sha256': v} for k, v in runtimes.items()}}))

    def setup(self, *argv, status='opt-in', free=10**12, uid=1000, state=None):
        """main() -> (exit code, what it printed before it stopped or fetched, 'fetched' when it got that far)"""
        out, err, got = io.StringIO(), io.StringIO(), ''
        env = {'FROSTLINE_HOME': str(self.home), 'FROSTLINE_STATE': str(state or self.state), 'FROSTLINE_OUTPUT': 'human'}
        with (mock.patch.dict(os.environ, env), mock.patch.dict(S.STATUS, {KEY: status}), mock.patch.object(S, 'free_bytes', return_value=free),
              mock.patch.object(S.os, 'geteuid', return_value=uid), mock.patch.object(S, '_fetch', side_effect=Fetched),
              contextlib.redirect_stdout(out), contextlib.redirect_stderr(err)):
            try:
                rc = S.main([*argv, '--cache-dir', str(self.cache)])
            except Fetched:
                rc, got = None, 'fetched'
        return rc, out.getvalue() + err.getvalue(), got


class Names(Beside):
    def test_the_version_is_enough_and_every_other_name_still_works(self):
        for name in ('27.2', ' 27.2 ', 'ios-27.2', '24B8117', 'ios-27.2-24B8117', KEY):
            self.assertEqual(S.runtime_named(name), KEY, name)
        self.assertEqual(S.runtime_named('26.5'), DEFAULT)
        self.assertEqual(S.select(argparse.Namespace(key=S.runtime_named('27.2')))[1]['build'], '24B8117')

    def test_an_ios_for_one_phone_alone_has_a_word_of_its_own(self):
        """Apple ships two iOS 27.2. The ordinary one stays 27.2, whatever stands first, and every printed command names the one it means"""
        duo = 'ios-27.2-duo-24B91016s-arm64'
        for name in ('27.2-duo', 'ios-27.2-duo', '24B91016s', 'ios-27.2-duo-24B91016s', duo):
            self.assertEqual(S.runtime_named(name), duo, name)
        with mock.patch.object(S, 'BUILDS', dict(reversed(S.BUILDS.items()))):
            self.assertEqual((S.runtime_named('27.2'), S.runtime_named('27.2-duo')), (KEY, duo))
        self.assertNotIn('name', S.BUILDS[KEY], 'the ordinary rows are as they were')
        self.assertEqual([S.called(S.BUILDS[k]) for k in (DEFAULT, KEY, duo)], ['26.5', '27.2', '27.2-duo'])
        self.assertIn('--runtime 27.2-duo', ' '.join(map(str, S.beside_command('/opt/frostline', S.BUILDS[duo], argparse.Namespace(import_from=None, force=False)).commands[0])))

    def test_a_name_that_is_none_is_refused_with_what_the_kit_knows(self):
        for name in ('27', '27.2.0', '28.0', 'ios-27', 'ios', ''):
            rc, said, got = self.setup('--key', name)
            self.assertEqual((rc, got), (2, ''), said)
            self.assertIn('This kit has no iOS runtime %r.' % name, said)
            self.assertIn('It knows 26.5 (23F77), 27.2 (24B8117) and 27.2-duo (24B91016s).', said)
            self.assertIn('frostline setup --list', said)

    def test_the_word_of_up_is_taken_too(self):
        """`frostline up` and install.sh say --runtime; setup called that an ambiguous option"""
        for argv, of in ((('--runtime', '27.2'), '27.2'), (('--runtime=24B8117',), '24B8117'), (('--runtime', '27.2', '--key', KEY), '27.2')):
            rc, said, got = self.setup(*argv, free=100 * 10**9)
            self.assertEqual((rc, got), (None, 'fetched'), said)
            self.assertIn('iOS 27.2 takes about 23 GB on this disk, 6 GB more while it is set up, beside iOS 26.5', said, of)
        self.assertIn("This kit has no iOS runtime '28.0'.", self.setup('--runtime', '28.0')[1])
        rc, said, got = self.setup('--runtime', '27.2', '--key', '26.5')
        self.assertEqual((rc, got), (2, ''), said)
        self.assertIn('--runtime 27.2 and --key 26.5 name two runtimes, and setup takes one', said)

    def test_the_installer_asks_whether_it_is_one_beside_the_default(self):
        ask = re.search(r"python3 -I -B -c '([^']+)' \"\$\(dirname -- \"\$store_tool\"\)\" \"\$ADD_RUNTIME\" \|\| exit 2\n", INSTALL)[1]
        own = 'install.sh: iOS 26.5 is the one that every install has, and only another one is set up beside it. Nothing was changed.\n'
        none = "install.sh: This kit has no iOS runtime '28.0'. It knows 26.5 (23F77), 27.2 (24B8117) and 27.2-duo (24B91016s). Nothing was changed.\n"
        own, none = (x + '  Next:  frostline setup --list\n' for x in (own, none))
        for name, rc, said in (('26.5', 2, own), ('23F77', 2, own), (DEFAULT, 2, own), ('28.0', 2, none), ('27.2', 0, ''), (KEY, 0, '')):
            p = subprocess.run([sys.executable, '-I', '-B', '-c', ask, str(STACK / 'tools'), name], capture_output=True, text=True, cwd=self.state, env={'HOME': str(self.state)})
            self.assertEqual((p.returncode, p.stdout, p.stderr), (rc, '', said), name)
        self.assertEqual(list(self.state.iterdir()), [], 'root asks this: an answer and nothing else, no log either')


class Room(Beside):
    def test_the_room_is_said_before_the_first_byte(self):
        for status in ('opt-in', 'partial'):
            rc, said, got = self.setup('--key', '27.2', status=status, free=100 * 10**9)
            self.assertEqual((rc, got), (None, 'fetched'), said)
            self.assertIn('iOS 27.2 takes about 23 GB on this disk, 6 GB more while it is set up, beside iOS 26.5, which stays the default. 100 GB are free.', said)

    def test_too_little_room_is_refused_before_the_first_byte(self):
        # 20.7 for the files on the disk and 8.3 for Apple's disk image, which lies there until it is unpacked; then 2.1 for the first start. 10 stay free.
        # With 34 the room was called enough, and a minute later the download refused: "setup needs 27.1 GB with 10.0 GB kept free"
        for free, enough in ((34 * 10**9, False), (39 * 10**9, False), (39_100_000_000, True)):
            rc, said, got = self.setup('--key', '27.2', free=free)
            self.assertEqual((rc, got), (None, 'fetched') if enough else (2, ''), said)
        for free, enough in ((32 * 10**9, False), (33 * 10**9, True)):   # one's own copy brings no image of ours
            rc, said, got = self.setup('--key', '27.2', '--import-from', str(self.state), free=free)
            self.assertEqual('Not enough free disk space for iOS 27.2' in said, not enough, said)
            self.assertNotIn('while it is set up', said)
        rc, said, _ = self.setup('--key', '27.2', free=20 * 10**9)
        self.assertIn('Not enough free disk space for iOS 27.2 beside iOS 26.5.', said)
        self.assertIn('It takes about 23 GB, 6 GB more while it is set up, and 10 GB stay free: 39 GB in all. '
                      f'There are 20 GB on the disk that holds {self.cache}. Nothing was changed.', said)
        self.assertIn('Next:  frostline gc --dry-run --free-to 40\n', said)
        self.assertFalse((self.cache / 'runtimes').exists())

    def test_an_account_hears_of_one_that_root_has_not_finished(self):
        """root's half download lies in the shared store, in a folder that no account can look into: status said nothing of it"""
        import frostline_store as ST
        store = self.cache.parent / 'store'
        command = 'iOS 27.2: its setup is not through yet. If nobody runs it any more, frostline setup --runtime 27.2 says how it goes on.'
        for began, uid in ((False, 1000), (True, 1000), (True, 0)):
            if began:
                (store / 'cache/work' / KEY).mkdir(parents=True, exist_ok=True)
            with self.subTest(began=began, uid=uid), mock.patch.object(ST, 'store_dir', return_value=store), mock.patch.object(ST, 'STATE_TARGET', str(self.state)):
                self.assertEqual(command in self.setup('--status', uid=uid)[1], began and uid != 0)

    def test_one_that_stopped_half_way_goes_on_and_status_names_its_command(self):
        (self.cache / 'work' / KEY).mkdir(parents=True)
        (self.cache / 'work' / KEY / 'state.json').write_text('{"stage": "stream"}')
        self.assertEqual(self.setup('--key', '27.2', free=12 * 10**9)[2], 'fetched')
        for stage, words in (('stream', 'in the download'), ('extract', 'while it unpacked'), ('seal', 'at its last step'), ('another', 'before it was through')):
            (self.cache / 'work' / KEY / 'state.json').write_text(json.dumps({'stage': stage}))
            self.assertIn(f'iOS 27.2: setup stopped {words}. Run frostline setup --runtime 27.2 to continue.', self.setup('--status')[1])


class GoesOn(Beside):
    """what is printed when a setup of iOS 27.2 stops: the command that goes on with 27.2. `frostline setup` alone is about iOS 26.5, and it
    answered "iOS 26.5 is set up. Nothing to do." """

    def stopped(self, error, *argv, state=None, uid=1000):
        out = io.StringIO()
        env = {'FROSTLINE_HOME': str(self.home), 'FROSTLINE_STATE': str(state or self.state), 'FROSTLINE_OUTPUT': 'human'}
        with (mock.patch.dict(os.environ, env), mock.patch.dict(S.STATUS, {KEY: 'opt-in'}), mock.patch.object(S, 'free_bytes', return_value=10**12),
              mock.patch.object(S.os, 'geteuid', return_value=uid), mock.patch.object(S, 'room_beside', side_effect=error),
              contextlib.redirect_stdout(out), contextlib.redirect_stderr(out)):
            rc = S.main([*argv, '--cache-dir', str(self.cache), '--log', str(self.state / 'log')])
        said = out.getvalue()
        return rc, re.findall(r'Next:  (.*)', said), said

    def rows(self):
        import frostline_fetch
        return (*frostline_fetch.ERRORS, *S.ERRORS)

    def test_every_way_on_names_the_iOS_that_was_asked_for(self):
        mine = 'frostline setup --runtime 27.2'
        roots = f'sudo bash {self.home}/install/install.sh --runtime 27.2'
        looked = 0
        for needle, _what, _why, step in (*self.rows(), ('nobody has seen this one', '', None, S.Step('setup', '-v'))):
            words = step.commands[0] if step.commands else []
            if not (words[:2] == ['frostline', 'setup'] or S.INSTALLER in words) or words[2:3] in (['--list'], ['--status']) or needle in S.IMPORT_ONLY:
                continue
            looked += 1
            for state, uid, command in ((None, 1000, mine), (STORE, 0, roots)):   # root's own setup says it too, on an installed machine
                rc, said, whole = self.stopped(S.SetupError(needle + ' 1'), '--runtime', '27.2', state=state, uid=uid)
                self.assertEqual((rc, [s.removesuffix(' --force') for s in said]), (2, [command]), whole)
                self.assertEqual('--force' in said[0], 'installed runtime' in needle, whole)
        self.assertGreater(looked, 15)

    def test_no_room_in_the_middle_lists_what_can_go_and_then_goes_on(self):
        for state, uid, command in ((None, 1000, 'frostline setup --runtime 27.2'), (STORE, 0, f'sudo bash {self.home}/install/install.sh --runtime 27.2')):
            _, said, whole = self.stopped(S.SetupError('setup needs 27.1 GB with 10.0 GB kept free; 30.0 GB free. The disk-image route'), '--runtime', '27.2', state=state, uid=uid)
            self.assertEqual(said, ['frostline gc --dry-run --free-to 38'], whole)
            self.assertIn(f'Or:    {command}\n', whole)

    def test_a_copy_that_is_not_the_right_one_is_not_asked_for_again(self):
        for error in ('/x/RuntimeRoot is build 23F77, not 24B8117', 'no 24B8117 RuntimeRoot, .simruntime or .dmg under /x', 'DMG size 7 differs from pinned 8',
                      'this copy differs from the iOS 27.2 this kit pins'):
            _, said, whole = self.stopped(S.SetupError(error), '--runtime', '27.2', '--import-from', '/x')
            self.assertEqual(said, ['frostline setup --runtime 27.2'], whole)
            self.assertIn('with --import-from it takes a new copy of yours', whole)
        _, said, whole = self.stopped(S.SetupError('/x is unpacked without root and must be readable by every account: chmod a+r it'), '--runtime', '27.2', '--import-from', '/x')
        self.assertEqual(said, ['frostline setup --runtime 27.2 --import-from /x'], whole)

    def test_a_stop_by_hand_goes_on_with_the_same_iOS(self):
        rc, said, whole = self.stopped(KeyboardInterrupt(), '--runtime', '27.2')
        self.assertEqual((rc, said), (130, ['frostline setup --runtime 27.2']), whole)
        rc, said, whole = self.stopped(KeyboardInterrupt(), '--runtime', '27.2', state=STORE, uid=0)
        self.assertEqual((rc, said), (130, [f'sudo bash {self.home}/install/install.sh --runtime 27.2']), whole)

    def test_the_default_iOS_has_the_words_it_had(self):
        for needle, _what, _why, step in self.rows():
            self.assertEqual(S.explain(needle, '/c')[2].get('next'), step.said().get('next'), needle)


class Removed(Beside):
    """`setup --runtime 27.2 --remove`"""

    def setUp(self):
        super().setUp()
        trusted = mock.patch('frostline_update.others_can_write', return_value='')   # who owns /tmp here is not the subject
        trusted.start()
        self.addCleanup(trusted.stop)

    def set_up(self):
        layer = S.layer_dir(self.cache, KEY)
        (layer / 'RuntimeRoot' / OWN['directory']).mkdir(parents=True)
        (layer / 'RuntimeRoot' / OWN['directory'] / OWN['stem']).write_bytes(b'dyld' * 2048)
        (layer / 'RuntimeRoot').chmod(0o555)   # sealed
        rt = self.cache / 'runtimes'
        for name in (KEY + '.setup.json', KEY + '.extract-failed.log', DEFAULT + '.setup.json'):
            (rt / name).write_text('{}')
        for folder in (rt / DEFAULT / 'RuntimeRoot', rt / (KEY + '.setup-logs'), rt / ('.staging-' + KEY), self.cache / 'work' / KEY, self.cache / 'work' / DEFAULT,
                       self.state / 'derived/runtimes' / KEY, self.state / 'derived/additions'):
            folder.mkdir(parents=True)
        self.machine(**{KEY: 'kit-now'})
        return layer / 'RuntimeRoot' / OWN['directory'] / OWN['stem']

    def left(self):
        return sorted(str(p.relative_to(self.cache.parent)) for top in (self.cache, self.state) for p in top.rglob('*') if '27.2' in p.name)

    def test_everything_of_it_goes_and_nothing_else(self):
        self.set_up()
        rc, said, _ = self.setup('--runtime', '27.2', '--remove', uid=os.geteuid())
        self.assertEqual(rc, 0, said)
        self.assertIn('iOS 27.2 is off this machine. Your apps and their data are as they were.', said)
        self.assertEqual(self.left(), [])
        self.assertTrue((self.cache / 'runtimes' / DEFAULT / 'RuntimeRoot').is_dir() and (self.state / 'derived/additions').is_dir())
        self.assertTrue((self.cache / 'runtimes' / (DEFAULT + '.setup.json')).is_file() and (self.cache / 'work' / DEFAULT).is_dir())
        self.assertEqual(json.loads((self.state / 'machine.json').read_text()), {'kit_recipe_sha256': 'kit-now'})
        rc, said, _ = self.setup('--runtime', '27.2', '--remove', uid=os.geteuid())   # once more is no fault
        self.assertEqual((rc, 'iOS 27.2 is not set up here. Nothing to remove.' in said), (0, True), said)

    def removal_cut_off(self, state=None, uid=None):
        """a Ctrl-C while the files go: what was said, and what each step found"""
        self.set_up()
        seen, order = {}, []
        real = S.force_rmtree

        def stop(p):
            if Path(p).exists():
                seen.update(whole=S.layer_dir(self.cache, KEY).exists(), named=S.machine_names(KEY))
                raise KeyboardInterrupt
            return real(p)
        with mock.patch.object(S, 'force_rmtree', stop), mock.patch.object(S, 'tell_phones_starts', lambda: order.append(S.machine_names(KEY))):
            rc, said, _ = self.setup('--runtime', '27.2', '--remove', uid=os.geteuid())
        return rc, said, seen, order

    def test_a_removal_that_was_cut_off_leaves_nothing_to_start_and_names_its_own_command(self):
        rc, said, seen, order = self.removal_cut_off()
        self.assertEqual(rc, 130)
        self.assertEqual(seen, {'whole': False, 'named': False})   # no name, and no folder of that name with half of the files in it
        self.assertEqual(order, [False])   # the other iOS starts phones meanwhile: the new machine.json was handed on before a file went
        self.assertEqual(re.findall(r'Next:  (.*)', said), ['frostline setup --runtime 27.2 --remove'], said)
        self.assertEqual(self.setup('--runtime', '27.2', '--remove', uid=os.geteuid())[0], 0)
        self.assertEqual(self.left(), [])

    def test_whatever_stops_a_removal_the_way_on_is_the_removal(self):
        """a machine that is told to set iOS 27.2 up again fetches 8.3 GB"""
        self.set_up()
        with mock.patch.object(S, 'phones_on', side_effect=S.SetupError('nobody has seen this one')):
            rc, said, _ = self.setup('--runtime', '27.2', '--remove', uid=os.geteuid())
        self.assertEqual((rc, re.findall(r'Next:  (.*)', said)), (2, ['frostline setup --runtime 27.2 --remove']), said)
        row = S.BUILDS[KEY]
        a = argparse.Namespace(import_from=None, force=False, remove=True)
        with mock.patch.dict(os.environ, {'FROSTLINE_HOME': str(self.home), 'FROSTLINE_STATE': STORE}):
            self.assertEqual(S.once_more(row, a).said()['next'], f'sudo bash {self.home}/install/install.sh --runtime 27.2 --remove')

    def test_a_machine_json_that_cannot_be_written_stops_the_removal_before_a_file_goes(self):
        self.set_up()
        before = self.left()
        with mock.patch.object(S, 'atomic_write', side_effect=OSError(28, 'No space left on device')):
            rc, said, _ = self.setup('--runtime', '27.2', '--remove', uid=os.geteuid())
        self.assertEqual((rc, self.left()), (2, before), said)
        self.assertIn('iOS 27.2 is still here, nothing was removed.', said)
        self.assertIn('Next:  frostline setup --runtime 27.2 --remove\n', said)
        self.assertEqual(self.setup('--runtime', '27.2', '--remove', uid=os.geteuid())[0], 0)

    def test_only_root_takes_off_a_name_without_files_too(self):
        with mock.patch.object(S, 'machine_names', return_value=True), mock.patch.object(S, 'remove_beside') as removal:
            rc, said, _ = self.setup('--runtime', '27.2', '--remove', state=STORE)
        self.assertEqual((rc, removal.call_count), (2, 0), said)
        self.assertIn('Only root takes iOS 27.2 off this machine.', said)
        self.assertIn(f'Next:  sudo bash {self.home}/install/install.sh --runtime 27.2 --remove\n', said)

    def test_a_name_without_files_goes_too(self):
        self.machine(**{KEY: 'kit-now'})
        rc, said, _ = self.setup('--runtime', '27.2', '--remove', uid=os.geteuid())
        self.assertEqual((rc, json.loads((self.state / 'machine.json').read_text())), (0, {'kit_recipe_sha256': 'kit-now'}), said)

    def test_a_derive_that_runs_is_waited_for_and_what_it_wrote_goes(self):
        """it reads machine.json and writes it whole under its lock: beside it, either write could bring back what the other took out"""
        self.set_up()
        self.machine()
        (self.state / 'derived').mkdir(exist_ok=True)
        done = []
        with open(self.state / 'derived/.derive.lock', 'a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            removal = threading.Thread(target=lambda: done.append(self.setup('--runtime', '27.2', '--remove', uid=os.geteuid())))
            removal.start()
            removal.join(1)
            self.assertTrue(removal.is_alive() and S.layer_dir(self.cache, KEY).exists())
            self.machine(**{KEY: 'kit-now'})   # the derive's last step
        removal.join(30)
        self.assertEqual(done[0][0], 0, done)
        self.assertEqual((self.left(), json.loads((self.state / 'machine.json').read_text())), ([], {'kit_recipe_sha256': 'kit-now'}))

    def test_only_the_setup_of_the_shared_store_hands_machine_json_on(self):
        import frostline_store as ST
        with mock.patch.object(ST, 'lock_dir', return_value=self.cache):
            self.assertEqual(ST.build_env(self.cache.parent / 'store', self.home)['FROSTLINE_LIVE_NAMESPACES'], 'refresh')
        for env, told in (({'FROSTLINE_LIVE_NAMESPACES': 'refresh'}, 1), ({}, 0)):
            with mock.patch.dict(os.environ, env), mock.patch.object(ST, 'refresh_live_namespaces') as refresh:
                S.tell_phones_starts()
            self.assertEqual(refresh.call_count, told, env)

    def test_what_a_cut_off_download_left_goes_too(self):
        (self.cache / 'work' / KEY).mkdir(parents=True)
        (self.cache / 'work' / KEY / 'runtime.dmg.part').write_text('x')
        self.assertEqual(self.setup('--runtime', '27.2', '--remove', uid=os.geteuid())[0], 0)
        self.assertEqual(self.left(), [])

    def test_one_that_a_phone_runs_stays_whole(self):
        libraries = self.set_up()
        before = self.left()
        hold = subprocess.Popen([sys.executable, '-I', '-c', 'import mmap, sys\nf = open(sys.argv[1], "rb")\nm = mmap.mmap(f.fileno(), 0, prot=mmap.PROT_READ)\n'
                                 'print("held", flush=True)\nsys.stdin.read()', str(libraries)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        try:
            self.assertEqual(hold.stdout.readline(), 'held\n')
            self.assertEqual(S.phones_on(S.layer_dir(self.cache, KEY), '24B8117'), [hold.pid])
            rc, said, _ = self.setup('--runtime', '27.2', '--remove', uid=os.geteuid())
            self.assertEqual(rc, 3, said)
            self.assertIn(f'iOS 27.2 is in use: a device of {pwd.getpwuid(os.getuid()).pw_name} runs it.', said)
            self.assertIn('Next:  frostline device list', said)
            self.assertIn('Nothing was removed.', said)
            self.assertEqual(self.left(), before)
            self.assertIn(KEY, json.loads((self.state / 'machine.json').read_text())['runtimes'])
        finally:
            hold.communicate('')
        self.assertEqual(self.setup('--runtime', '27.2', '--remove', uid=os.geteuid())[0], 0)

    def test_the_default_iOS_is_never_meant(self):
        for argv in (('--remove',), ('--runtime', '26.5', '--remove'), ('--key', DEFAULT, '--remove')):
            rc, said, got = self.setup(*argv)
            self.assertEqual((rc, got), (2, ''), said)
            self.assertIn('iOS 26.5 is the one that every install has', said)

    def test_an_installed_machine_names_roots_command(self):
        self.set_up()
        env = {'FROSTLINE_HOME': str(self.home), 'FROSTLINE_STATE': STORE, 'FROSTLINE_OUTPUT': 'human'}
        out = io.StringIO()
        with mock.patch.dict(os.environ, env), mock.patch.object(S.os, 'geteuid', return_value=1000), contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            rc = S.main(['--runtime', '27.2', '--remove', '--cache-dir', str(self.cache), '--log', str(self.state / 'log')])
        self.assertEqual(rc, 2)
        self.assertIn(f'Next:  sudo bash {self.home}/install/install.sh --runtime 27.2 --remove\n', out.getvalue())
        self.assertTrue(S.layer_dir(self.cache, KEY).is_dir())

    def test_one_that_was_cut_off_is_swept_by_the_next_setup(self):
        (self.cache / 'runtimes' / ('.removed-' + KEY) / 'RuntimeRoot').mkdir(parents=True)
        self.assertEqual(S.sweep_unverified(self.cache / 'runtimes'), 1)
        self.assertEqual(self.left(), [])

    def test_no_view_of_it_is_kept(self):
        import frostline_store as ST
        store = self.cache.parent / 'store'
        root = '/cache/runtimes/' + S.LAYERS[KEY] + '/RuntimeRoot'
        (store / root[1:]).mkdir(parents=True)
        key, kits = {'view_source': 'v', 'additions_receipt': 'a', 'runtime_root': ST.STATE_TARGET + root}, {'v': {'a'}}
        self.assertTrue(ST.usable_view(key, kits, store))
        self.assertTrue(ST.usable_view(dict(key, runtime_root=str(store) + root), kits))   # as the account's own cleanup sees one
        (store / root[1:]).rmdir()
        self.assertFalse(ST.usable_view(key, kits, store))
        self.assertFalse(ST.usable_view(dict(key, runtime_root=str(store) + root), kits))
        for other in ('/elsewhere/RuntimeRoot', str(self.cache.parent / 'none/cache/runtimes/x'), None):   # no such folder at all says nothing
            self.assertTrue(ST.usable_view(dict(key, runtime_root=other), kits), other)


class InstalledMachine(Beside):
    def setUp(self):
        super().setUp()
        self.command = f'sudo bash {self.home}/install/install.sh --runtime 27.2'

    def installed(self, *argv, **kw):
        """setup(), as the account of a machine whose state is the shared store"""
        real = Path.read_text

        def read(path, *a, **k):
            return real(self.state / 'machine.json' if str(path) == STORE + '/machine.json' else path, *a, **k)
        with mock.patch.object(S.Path, 'read_text', read):
            return self.setup(*argv, state=STORE, **kw)

    def test_the_account_gets_one_command_and_the_room(self):
        for status in ('opt-in', 'partial'):
            rc, said, got = self.installed('--key', '27.2', status=status)
            self.assertEqual((rc, got), (2, ''), said)
            self.assertIn('takes about 23 GB on this disk', said)
            self.assertIn('iOS 27.2 is not set up on this machine for this kit yet.', said)
            self.assertIn(self.command + '\n', said)
            self.assertNotIn('--import', said)
        self.assertIn(self.command + ' --import-from ', self.installed('--key', '27.2', '--import-from', '/a b/iOS.dmg')[1])
        self.assertIn(" --import-from '/a b/iOS.dmg'\n", self.installed('--key', '27.2', '--import-from', '/a b/iOS.dmg')[1])

    def test_too_little_room_is_said_before_somebody_asks_root(self):
        rc, said, _ = self.installed('--key', '27.2', free=20 * 10**9)
        self.assertEqual(rc, 2)
        self.assertIn('Not enough free disk space', said)
        self.assertNotIn('sudo', said)

    def test_the_command_has_the_name_that_outlives_an_update(self):
        (kits := self.home.parent / 'frostline-kits').mkdir()   # MEASURED 12-23: an account's own view names the kit by this folder alone
        self.home = self.home.rename(kits / '4.12.0-0123456789ab')
        self.assertIn(f'sudo bash {kits.parent}/frostline/install/install.sh --runtime 27.2\n', self.installed('--key', '27.2')[1])

    def test_one_that_another_kit_prepared_is_roots_work_too_and_one_that_is_ready_is_not(self):
        self.lay_down(KEY)
        self.machine(**{KEY: 'kit-before'})
        rc, said, _ = self.installed('--key', '27.2', free=0)   # it is on the disk: nothing is asked of the room
        self.assertEqual(rc, 2)
        self.assertIn(self.command + '\n', said)
        self.assertIn(self.command + '\n', self.installed('--key', '27.2', '--derive')[1])
        self.machine(**{KEY: 'kit-now'})
        ready = SystemExit('already')
        for status in ('opt-in', 'partial'):
            with mock.patch.object(S, 'already_set_up', side_effect=ready), mock.patch.object(S, 'image_layer'), self.assertRaises(SystemExit):
                self.installed('--key', '27.2', status=status)

    def test_the_default_runtime_is_answered_as_before(self):
        rc, said, _ = self.installed()
        self.assertEqual(rc, 2)
        self.assertIn('On this installed box, the installer sets up the iOS runtime.', said)
        self.assertNotIn('--runtime', said)
        self.assertNotIn('takes about', said)
        rc, said, got = self.setup(free=0)   # a plain setup has its own check, in the download
        self.assertEqual((rc, got), (None, 'fetched'))
        self.assertNotIn('takes about', said)


class AfterAnUpdate(Beside):
    def again(self, fail=False, status='opt-in'):
        derived = []

        def derive(a, ui, key=DEFAULT):
            derived.append((key, a.xctest_platform, a.import_from))
            if fail and key != DEFAULT:
                raise S.SetupError('derive failed: no list')
            return {'trees': []}
        with (mock.patch.object(S, 'derive_with_progress', derive), mock.patch.object(S, 'gc_views_after_derive', return_value={}),
              mock.patch.object(S, 'refresh_base_layer_custody', return_value={})):
            rc, said, _ = self.setup('--derive', '--xctest-platform', '/x', uid=0, status=status)
        self.assertEqual(rc, 0, said)
        return derived, said

    def test_the_launch_inputs_of_a_runtime_beside_the_default_are_made_again(self):
        self.lay_down(KEY)
        self.machine()   # what the default's derive leaves: another kit's entries are gone
        self.assertEqual(self.again()[0], [(DEFAULT, '/x', None), (KEY, None, None)])
        self.machine(**{KEY: 'kit-now'})
        self.assertEqual(self.again()[0], [(DEFAULT, '/x', None)])

    def test_only_one_that_is_set_up_and_can_start(self):
        self.machine()
        self.assertEqual(self.again()[0], [(DEFAULT, '/x', None)])   # nobody asked for 27.2 here
        self.lay_down(KEY)
        self.assertEqual(self.again(status='partial')[0], [(DEFAULT, '/x', None)])

    def test_one_that_fails_does_not_stop_the_update(self):
        self.lay_down(KEY)
        self.machine()
        derived, said = self.again(fail=True)
        self.assertEqual([d[0] for d in derived], [DEFAULT, KEY])
        self.assertIn('iOS 27.2 does not start with this kit yet, iOS 26.5 does. Once this is done: sudo bash ', said)
        self.assertIn('/install/install.sh --runtime 27.2\n', said)


class FirstStart(Beside):
    """the kit's own first start of a runtime beside the default: once a kit, as the default has it"""

    def setUp(self):
        super().setUp()
        self.lay_down(KEY)
        self.machine(**{KEY: 'kit-now'})
        self.app = S.layer_dir(self.cache, KEY) / 'RuntimeRoot/Applications/Preferences.app'
        self.app.mkdir(parents=True)
        (self.app / 'Info.plist').write_text('x')
        self.marker = self.state / 'prewarm-beside.json'

    def start(self, answer=None, *, only=None, force=False, no_prewarm=False, status='opt-in', home=None, ram=64.0):
        """(what first_starts_beside answers, what it said, the commands it ran)"""
        ran, out = [], io.StringIO()

        def run(argv, **k):
            ran.append((argv[3:], k['env']['FROSTLINE_OUTPUT'], k['env']['FROSTLINE_DEVICE']))
            self.assertEqual(k['env']['FROSTLINE_CUSTODY_STALE'], 'sync')   # a walk that is due comes before this start: behind it nobody would end it
            return subprocess.CompletedProcess(argv, 0, answer if isinstance(answer, str) else json.dumps(answer or {'ok': True, 'apps': [{'ok': True, 'first_frame_s': 70.0}]}), 'last words')
        a = argparse.Namespace(cache_dir=str(self.cache), force=force, no_prewarm=no_prewarm)
        env = {'FROSTLINE_HOME': str(self.home) if home is None else home, 'FROSTLINE_STATE': str(self.state), 'FROSTLINE_OUTPUT': 'human'}
        with (mock.patch.dict(os.environ, env), mock.patch.dict(S.STATUS, {KEY: status}), mock.patch.object(S.subprocess, 'run', run),
              mock.patch.object(S, 'free_ram_gb', return_value=ram), contextlib.redirect_stdout(out), contextlib.redirect_stderr(out)):
            done = S.first_starts_beside(a, U.UI(json_out=False, out=out), only)
        return done, out.getvalue(), ran

    def test_it_starts_that_iOS_with_its_own_Settings_once_a_kit(self):
        done, said, ran = self.start()
        self.assertEqual(ran, [(['_prewarm', '--app', str(self.app), '--runtime', KEY, '--cache', 'off'], 'json', QUIET)])   # beside phones that are up
        self.assertEqual((done[KEY]['up'], done[KEY]['first_frame_s']), ({'ok': True, 'message': None}, 70.0))
        self.assertIn('First launch of iOS 27.2 (Settings)', said)
        self.assertEqual(json.loads(self.marker.read_text()), {KEY: 'kit-now'})
        self.assertEqual(self.start()[0::2], ({}, []))
        self.assertEqual(len(self.start(force=True)[2]), 1)
        (self.cache / 'runtimes' / (KEY + '.setup.json')).write_text('{"receipt_sha256": "another"}')   # taken off and set up again: nothing is prepared
        self.assertEqual(len(self.start()[2]), 1)
        self.assertEqual(self.start()[2], [])
        (self.home / 'stack/KIT-FILES.json').write_text(json.dumps({'content_sha256': 'kit-next'}))   # an update whose derive is still to come
        self.assertEqual(self.start()[2], [])
        self.machine(**{KEY: 'kit-next'})
        self.assertEqual(len(self.start()[2]), 1)

    def test_only_one_that_is_set_up_can_start_and_is_meant(self):
        self.assertEqual(self.start(only=DEFAULT)[2], [])
        self.assertEqual(self.start(no_prewarm=True)[2], [])
        self.assertEqual(self.start(status='partial')[2], [])
        self.assertEqual(self.start(home='')[2], [])
        (self.app / 'Info.plist').unlink()
        self.assertEqual(self.start()[2], [])
        self.assertFalse(self.marker.exists())

    def test_one_that_does_not_come_up_is_said_and_tried_again(self):
        for answer, words in (({'ok': False, 'apps': [{'ok': False, 'message': 'no first UI.'}]}, 'no first UI. The first'),
                              ({'ok': False, 'error': 'busy', 'message': 'A session is live: d1'}, 'A session is live: d1. The first'), ('', 'last words. The first')):
            done, said, _ = self.start(answer)
            self.assertFalse(done[KEY]['up']['ok'])
            self.assertIn(words + ' `frostline up --runtime 27.2` does this work', ' '.join(said.split()))
            self.assertFalse(self.marker.exists())

    def test_it_leaves_the_memory_to_the_phones_that_are_up(self):
        done, said, ran = self.start(ram=3.4)
        self.assertEqual((done, ran), ({KEY: {'skipped': 'only 3.4 GB of memory is free and this start needs about 3.5 GB'}}, []))
        self.assertIn('needs about 3.5 GB. The first `frostline up --runtime 27.2` does this work', ' '.join(said.split()))
        self.assertFalse(self.marker.exists())   # the next setup asks again
        self.assertEqual([len(self.start(ram=ram, force=True)[2]) for ram in (3.5, None)], [1, 1])   # a machine that does not say it starts, as `up` does
        figures = dict(re.findall(r'^(UNCACHED_DEVICE_RAM_GB|RAM_RESERVE_GB) = ([\d.]+)', CORE, re.M))
        self.assertEqual(S.FIRST_START_RAM_GB, sum(map(float, figures.values())), 'what a person\'s own start on it is asked for')
        self.assertGreater(S.free_ram_gb(), 0)

    def test_setup_makes_it_for_the_runtime_that_is_named_and_an_update_for_each(self):
        asked = []

        def beside(a, ui, only=None):
            asked.append(only)
            return {KEY: {'up': {'ok': True}}}
        self.lay_down(DEFAULT)
        plain = {'up': {'ok': True}}
        with (mock.patch.object(S, 'first_starts_beside', beside), mock.patch.object(S, 'prewarm', side_effect=lambda *_a: plain) as own,
              mock.patch.object(S, 'already_set_up', return_value={'already': True}), mock.patch.object(S, 'refresh_base_layer_custody', return_value={}),
              mock.patch.object(S, 'gc_views_after_derive', return_value={}), mock.patch.object(S, 'kick_shared_cache', return_value=None)):
            rc, said, _ = self.setup('--key', '27.2')
            self.assertEqual((rc, asked, own.call_count), (0, [KEY], 0), said)
            self.assertIn('iOS 27.2 is set up: first launch checked', said)
            self.assertEqual(self.setup('--key', '27.2', status='partial')[0], 0)
            self.assertEqual(asked, [KEY])
            rc, said, _ = self.setup()
            self.assertEqual((rc, asked, own.call_count), (0, [KEY, None], 1), said)
            plain = {'up': {'ok': False}}   # the kit does not start the default iOS: no second one is tried
            self.setup()
            self.assertEqual(asked, [KEY, None])


REMOVES = INSTALL[INSTALL.index("RUNTIME_DOCS_PY='"):INSTALL.index('# --runtime VERSION (frostline_setup.beside_command names it)')]


class Installer(unittest.TestCase):
    """install.sh --runtime VERSION: the block itself, with a fake store tool and a fake lock"""

    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.top = Path(t.name).resolve()
        for view in ('1000', '1000.own', '1002', '1003'):   # 1003: an account that is gone
            (self.top / 'store.d' / view).mkdir(parents=True)
        (self.top / 'store').mkdir()
        (self.top / 'store/machine.json').write_text('{}')
        (self.top / 'kit/stack/tools').mkdir(parents=True)
        (self.top / 'kit/stack/tools/frostline_store.py').write_text('')
        (self.top / 'named').write_text(f'{self.top}/store\n')
        start = INSTALL.index('if [ "$MODE" = runtime ]; then')
        self.at, self.block = start, INSTALL[start:INSTALL.index('\nfi\n', start) + 4].replace('/etc/frostline/store', str(self.top / 'named'))

    def run_block(self, *, uid=0, build=0, attach=0, held=False, import_from='', force=0, prewarm=1, start=0, named=0, remove=0, phones='', on='', gone=0):
        (self.top / 'calls').write_text('')
        program = f'''set -euo pipefail
cd {self.top}; MODE=runtime ADD_RUNTIME=27.2 PREFIX=kit IMPORT_FROM='{import_from}' FORCE={force} PREWARM={prewarm} REMOVE={remove} ACCOUNT=me ACCOUNT_UID=1000 STATE=/s
id() {{ case "$*" in (-u) echo {uid};; (*" 1003") return 1;; (*) echo "account ${{@: -1}}";; esac; }}
open_install_lock() {{ exec {{install_lock}}>lock; }}
install_lock_holder() {{ echo "pid 7"; }}
as_account() {{ printf 'me: %s\\n' "$*" >> calls; return {start}; }}
guard_accounts() {{ printf 'me\\t1000\\t/s\\nother\\t1002\\t/o\\n'; }}
device_rows() {{ [ "$1" = other ] || printf '{phones}'; }}
as_user() {{ case "$*" in (*RUNTIME_DOCS*|*session_docs*) [ "$1" = other ] || printf '{on}' ;; (*) printf '%s\\n' "$*" >> calls ;; esac; }}
{REMOVES}
python3() {{ printf '%s\\n' "$*" >> calls; case "$*" in (*frostline_setup.beside*) return {named} ;; (*frostline_setup.runtime_named*) echo {KEY} ;; (*" remove "*) return {gone} ;;
  (*" build "*) printf '%s\n' 'Fetch' $'\\033[32m✓\\033[0m iOS 27.2 is ready  (12 m)' '  Checked: every file' '' '  Next:  frostline up ./MyApp.app' '         frostline up settings' '✓ Launch inputs ready.' '{{"ok": true}}'; return {build};; (*" attach "*) echo '{{"views": []}}'; return {attach};; esac; }}
{self.block}
echo FELL THROUGH'''
        lock = ('flock', '-n', str(self.top / 'lock')) if held else ()
        p = subprocess.run([*lock, 'bash', '-c', program], capture_output=True, text=True, stdin=subprocess.DEVNULL)
        self.assertNotIn('FELL THROUGH', p.stdout)
        return p.returncode, p.stdout, p.stderr, (self.top / 'calls').read_text().splitlines()

    def test_the_store_gets_the_runtime_and_every_account_with_a_view_sees_it(self):
        tool = f'-B {self.top}/kit/stack/tools/frostline_store.py'
        rc, out, err, calls = self.run_block()
        self.assertEqual((rc, out, err), (0, 'Fetch\n✓ Launch inputs ready.\n', ''))   # its JSON is for programs, its end is said by the account's setup
        self.assertTrue(calls[0].endswith(f' {self.top}/kit/stack/tools 27.2'), calls[0])   # whether it is one beside the default, before all else
        self.assertEqual(calls[1:], [f'{tool} build --min-free-gb 10 -- --key 27.2', f'{tool} attach --uid 1000', f'{tool} attach --uid 1002',
                                 'me: env FROSTLINE_OUTPUT=human /usr/local/bin/frostline setup --key 27.2'])   # its first start, as the account
        self.assertEqual(self.run_block(import_from='/a b.dmg', force=1)[3][1], f'{tool} build --min-free-gb 10 -- --key 27.2 --import-from /a b.dmg --force')

    def test_what_goes_wrong_is_an_exit_code_and_a_sentence(self):
        rc, _, err, calls = self.run_block(uid=1000)
        self.assertEqual((rc, calls), (2, []))
        self.assertIn('run it with sudo', err)
        rc, _, _, calls = self.run_block(named=2)
        self.assertEqual((rc, len(calls)), (2, 1))   # the default iOS, or none that the kit knows: the setup has said so, and nothing is written
        rc, _, _, calls = self.run_block(build=2)
        self.assertEqual((rc, len(calls)), (1, 2))   # nobody is shown a store whose build failed
        rc, _, err, calls = self.run_block(attach=1)
        self.assertEqual((rc, len(calls)), (1, 4))   # one account that fails keeps it from no other
        self.assertIn('account 1000 does not see it yet: run this again, or restart the machine', err)
        _, out, _, calls = self.run_block(prewarm=0)   # --no-prewarm: nobody says the end after it
        self.assertEqual(calls[-1], f'-B {self.top}/kit/stack/tools/frostline_store.py attach --uid 1002')
        self.assertIn('✓\033[0m iOS 27.2 is ready  (12 m)\n  Checked: every file\n\n  Next:  frostline up ./MyApp.app\n         frostline up settings\n', out)
        self.assertEqual(self.run_block(start=2)[0], 1)
        rc, _, err, calls = self.run_block(held=True)
        self.assertEqual((rc, len(calls)), (1, 1))
        self.assertIn('a Frostline install or update is running (pid 7): run this again when it has ended', err)
        (self.top / 'store/machine.json').unlink()
        rc, _, err, calls = self.run_block()
        self.assertEqual((rc, calls), (2, []))
        self.assertIn('Frostline is not set up here yet', err)

    def test_remove_ends_the_phone_that_rests_and_no_other(self):
        tool = f'-B {self.top}/kit/stack/tools/frostline_store.py remove --key {KEY} --prefix kit'
        rows = r'free rests s-27\nup work s-26\n'   # what rests runs iOS 27.2; a phone on iOS 26.5 is at work
        rc, _, err, calls = self.run_block(remove=1, phones=rows, on=r's-27\ns-old\n')
        self.assertEqual((rc, err, calls[-1]), (0, '', tool), calls)
        self.assertEqual([c for c in calls if ' down ' in c], ['me XDG_RUNTIME_DIR=/run/user/1000 FROSTLINE_OUTPUT=json timeout 120 /usr/local/bin/frostline '
                                                              '--device rests down --session s-27 --only-unclaimed'])
        self.assertFalse([c for c in calls if ' build ' in c or 'setup --key' in c])

    def test_remove_names_the_command_for_a_phone_that_somebody_uses(self):
        rc, _, err, calls = self.run_block(remove=1, phones=r'up mine s-27\nup work s-26\n', on=r's-27\n')
        self.assertEqual((rc, err), (3, 'install.sh: iOS 27.2 is in use, and nothing was removed. End its phones first, then run this again:\n'
                                        '  as me:  frostline --device mine down\n'))
        self.assertFalse([c for c in calls if ' remove ' in c or ' down' in c], calls)
        self.assertEqual(self.run_block(remove=1, gone=3)[0], 3)   # the setup found one that no record names

    def test_which_records_name_the_iOS(self):
        import sqlite3
        program = re.search(r"RUNTIME_DOCS_PY='(.*?)'\n", INSTALL, re.S)[1]
        (self.top / 's/control-socket').mkdir(parents=True)
        ask = [sys.executable, '-I', '-c', program, str(self.top / 's'), KEY]
        self.assertEqual(subprocess.run(ask, capture_output=True, text=True).stdout, '')   # an account that never had a phone
        with contextlib.closing(sqlite3.connect(self.top / 's/control-socket/tap-state.sqlite')) as db:
            db.execute('CREATE TABLE session_docs (doc TEXT)')
            for doc in ({'id': 'a', 'variant': f'x+runtime.{KEY}'}, {'id': 'b', 'variant': 'x'}, {'id': 'c'}, {'id': 'd', 'variant': f'runtime.{KEY}-more'}, [], {'variant': f'runtime.{KEY}'}):
                db.execute('INSERT INTO session_docs VALUES (?)', (json.dumps(doc),))
            db.execute('INSERT INTO session_docs VALUES (?)', ('{',))
            db.commit()
        p = subprocess.run(ask, capture_output=True, text=True)
        self.assertEqual((p.stdout, p.stderr), ('a\n', ''))

    def test_remove_stands_beside_the_iOS_it_means_and_nothing_else(self):
        self.assertEqual(self.options('--runtime', '27.2', '--remove', '--yes')[2], 'MODE runtime')
        for argv, words in ((('--remove',), '--remove needs the iOS that is to go'), (('--yes', '--remove'), '--remove needs the iOS that is to go'),
                            (('--uninstall', '--remove'), '--remove needs the iOS that is to go'), (('--runtime', '27.2', '--remove', '--import-from', '/x'), 'leave one of them out')):
            rc, said, mode = self.options(*argv)
            self.assertEqual((rc, mode, said.replace('\n  Next:  frostline setup --status\n', '\n').count('\n')), (2, '', 1), argv)
            self.assertIn(words, said)

    def test_it_is_a_mode_of_its_own_that_no_install_takes(self):
        self.assertLess(self.at, INSTALL.index('if [ "$MODE" = uninstall ]; then'))   # before every step that writes
        self.assertEqual(INSTALL.count('ADD_RUNTIME'), 9)   # its default, the option and its look at the value, the mode, the three uses, the two of a removal
        self.assertLess(INSTALL.index('if [ -n "$ADD_RUNTIME" ]; then'), INSTALL.index('if [ -z "$MODE" ]; then'))
        self.assertIn('IMPORT_FROM=""; ADD_RUNTIME=""; REMOVE=0;', INSTALL)
        p = subprocess.run(['bash', str(STACK / 'kit/install.sh'), '--runtime'], capture_output=True, text=True, stdin=subprocess.DEVNULL)
        self.assertEqual((p.returncode, p.stderr), (2, 'install.sh: --runtime needs a version, for example 27.2. Nothing was changed.\n  Next:  frostline setup --list\n'))

    def options(self, *argv):
        """(exit code, stderr, the mode) of the installer's own reading of ARGV, up to where the account is looked for"""
        head = INSTALL[:INSTALL.index('# The account: who Frostline is installed for.')]
        p = subprocess.run(['bash', '-c', head + '\necho "MODE $MODE"', 'install.sh', *argv], capture_output=True, text=True, stdin=subprocess.DEVNULL)
        return p.returncode, p.stderr, p.stdout.strip()

    def test_nothing_that_asks_for_something_else_stands_beside_it(self):
        ways = [(x,) for x in re.findall(r'^    (--[a-z-]+)(?:\|-y)?\) [A-Z_]+=[a-z0-9-]+ ;;', INSTALL, re.M)]
        ways += [(x, 'value') for x in re.findall(r'^    (--[a-z-]+)\) [A-Z_]+="\$2"; shift ;;', INSTALL, re.M)] + [('--no-warm',), ('-v',), ('--verbose',)]
        beside = {('--yes',), ('--remove',), ('--force',), ('--no-prewarm',), ('--import-from', 'value'), ('--user', 'value'), ('--prefix', 'value')}
        self.assertLessEqual(beside | {('--uninstall',), ('--check',), ('--devices-check',), ('--team',), ('--kit', 'value'), ('--import', 'value'), ('--state', 'value')}, set(ways))
        self.assertGreater(len(ways), 20)
        for way in ways:
            for argv in ((*way, '--runtime', '27.2'), ('--runtime', '27.2', *way)):
                rc, said, mode = self.options(*argv)
                if way in beside:
                    self.assertEqual((rc, said, mode), (0, '', 'MODE runtime'), argv)
                else:
                    self.assertEqual((rc, mode, said.count('\n')), (2, '', 1), argv)
                    self.assertIn(f'so {way[0]} cannot stand beside it', said)
                    self.assertIn('Nothing was changed.', said)
        self.assertEqual(self.options('--runtime', '27.2', '-y')[2], 'MODE runtime')
        self.assertEqual(self.options('--user', '--check', '--runtime', '27.2')[2], 'MODE runtime')   # a value is no option
        self.assertEqual([self.options(x)[2] for x in ('--uninstall', '--check', '--yes')], ['MODE uninstall', 'MODE check', 'MODE install'])


if __name__ == '__main__':
    unittest.main()
