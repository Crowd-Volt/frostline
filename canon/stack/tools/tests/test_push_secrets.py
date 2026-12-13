"""canon4.26 goal 2: `up --secrets` (fixture secrets as launch environment / arguments: a 0600 file, names only in the session, values
redacted from the runner's record). `push-file` is the Go core's (adapters/appstore/push_test.go).
Run: python3 -m unittest canon/stack/tools/tests/test_push_secrets.py"""
import argparse
import importlib.util
import io
import json
import os
import stat
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from _scratch import scratch_dir

_kit = tempfile.TemporaryDirectory()
os.environ.setdefault('FROSTLINE_HOME', _kit.name)
os.environ.setdefault('FROSTLINE_STATE', _kit.name)
spec = importlib.util.spec_from_file_location('frostline_cli_push', Path(__file__).resolve().parents[1] / 'frostline_core.py')
fl = importlib.util.module_from_spec(spec)
sys.dont_write_bytecode = True
spec.loader.exec_module(fl)


class Secrets(unittest.TestCase):
    def setUp(self):
        self.d = Path(scratch_dir(self.addCleanup))
        self.p = mock.patch.object(fl, 'SECRETS_DIR', self.d / 'secrets')
        self.p.start()
        self.sec = self.d / 'secrets.json'
        self.sec.write_text(json.dumps({'wordpress': {'app_password': 'hunter2-app-pass'}, 'pin': '424242'}))

    def tearDown(self):
        self.p.stop()
        import shutil
        shutil.rmtree(self.d)

    def parse(self, argv):
        ap = argparse.ArgumentParser()
        ap.add_argument('--app-arg', action=fl._OrderedArg, default=[])
        ap.add_argument('--secret-arg', action=fl._OrderedArg, dest='app_arg')
        ap.add_argument('--secret-env', action='append', default=[])
        ap.add_argument('--secrets')
        return ap.parse_args(argv)

    def test_ordered_args_env_and_file(self):
        a = self.parse(['--secrets', str(self.sec), '--app-arg=-ui-test-site-pass', '--secret-arg', 'wordpress.app_password',
                        '--secret-env', 'LAB_PIN=pin', '--app-arg=-x'])
        pending, kept = fl._launch_secrets(a, 'sid1')
        path = Path(pending)
        self.assertFalse(path.exists(), 'named before the supervisor starts')
        pending.publish()
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(path.parent.stat().st_mode), 0o700)
        body = json.loads(path.read_text())
        self.assertEqual(body['args'], ['-ui-test-site-pass', 'hunter2-app-pass', '-x'])
        self.assertEqual(body['env'], {'LAB_PIN': '424242'})
        self.assertEqual(sorted(body['redact']), ['pin', 'wordpress.app_password'])
        self.assertNotIn('hunter2', json.dumps(kept))
        self.assertNotIn('424242', json.dumps(kept))
        self.assertEqual(kept['env'], ['LAB_PIN'])

    def test_loader_names_are_refused_as_secret_env(self) -> None:
        # SEC-2490 INFO-3: --secret-env refuses the loader's reserved __mldr_* names the way exec --env does
        for var in ('__mldr_secret_argv', '__mldr_vchroot', '__mldr_'):
            with self.subTest(var=var):
                a = self.parse(['--secrets', str(self.sec), '--secret-env', f'{var}=pin'])
                with self.assertRaises(fl.Fail) as caught:
                    fl._launch_secrets(a, 'sid-r')
                self.assertIn('reserved', str(caught.exception))
                self.assertNotIn('424242', str(caught.exception))
        self.assertEqual(list((self.d / 'secrets').iterdir()) if (self.d / 'secrets').exists() else [], [])
        a = self.parse(['--secrets', str(self.sec), '--secret-env', '__MLDR_SECRET_ARGV=pin', '--secret-env', 'mldr_x=pin'])
        pending, kept = fl._launch_secrets(a, 'sid-ok')   # the prefix is case-sensitive, as in mldr's strncmp
        self.assertEqual(sorted(kept['env']), ['__MLDR_SECRET_ARGV', 'mldr_x'])
        pending.unlink()

    def test_the_runner_refuses_loader_names_in_a_secrets_file(self) -> None:
        # SEC-2490 INFO-3 backstop: a payload that names __mldr_* (not written by this CLI) fails the launch, value unnamed
        from test_runner_park_state import runner
        m = runner()
        parsed = m.parse_launch_secrets({'env': {'__mldr_secret_argv': 'deadbeef00000000:6869', 'OK': 'v'}})
        with self.assertRaises(RuntimeError) as caught:
            m.check_secret_env_names(parsed)
        self.assertIn('__mldr_secret_argv', str(caught.exception))
        self.assertNotIn('6869', str(caught.exception))
        m.check_secret_env_names(m.parse_launch_secrets({'env': {'__MLDR_X': 'v', 'OK': 'v'}}))
        m.check_secret_env_names(m.parse_launch_secrets({}))

    def test_a_staged_payload_leaves_nothing_when_dropped(self) -> None:
        # REVIEW-1561 P1: a launch killed or failed before its supervisor starts leaves no payload file behind
        a = self.parse(['--secrets', str(self.sec), '--secret-arg', 'pin'])
        pending, _ = fl._launch_secrets(a, 'sid5')
        # staged: the launch's own folder, nothing in it yet
        self.assertEqual([p.name for p in (self.d / 'secrets').iterdir()], ['sid5'])
        self.assertEqual(list((self.d / 'secrets' / 'sid5').iterdir()), [])
        pending.unlink()
        self.assertEqual(list((self.d / 'secrets').iterdir()), [])
        pending, _ = fl._launch_secrets(a, 'sid6')
        pending.publish()
        pending.unlink()   # the supervisor did not start: the named payload goes too
        self.assertEqual(list((self.d / 'secrets').iterdir()), [])

    def test_the_supervisor_starts_only_after_the_payload_is_named(self) -> None:
        from frostline_commands import up_effects

        a = self.parse(['--secrets', str(self.sec), '--secret-arg', 'pin'])
        pending, _ = fl._launch_secrets(a, 'sid8')
        run = self.d / 'run'
        run.mkdir()
        seen = {}

        class Started(Exception):
            pass

        def popen(argv: list[str], *, env: dict[str, str], **_kw: object) -> None:
            seen['named'] = Path(env['FROSTLINE_LAUNCH_SECRETS']).is_file()
            raise Started()

        host = mock.Mock(DEVICE='d1', BG_DEVICE='bg', LS_DEVICE='ls', entry_file=str(self.d / 'frostline.py'))
        host._publish_launch_secrets = fl._publish_launch_secrets
        host.APP_DATA = self.d
        host.app_data_device.return_value = 'd1'
        host._learned_all.return_value = {}
        host._webgl_saved.return_value = ''
        host._bg_processes.return_value = []
        host._bg_freeze.return_value = None
        host._cache_launch_warning.return_value = None
        staged = mock.Mock(session={'id': 'sid8'}, sid='sid8', run=run, launch_secrets_file=pending)
        intent = mock.Mock(overlay_source=None, overlay_expected=None, replayed={})
        reservation = mock.Mock(lock_fd=os.open(os.devnull, os.O_RDONLY), host_fd=None, bg_stopped=None)
        self.addCleanup(lambda: os.close(reservation.lock_fd))
        with mock.patch.object(up_effects.subprocess, 'Popen', popen), self.assertRaises(Started):
            up_effects.start_supervisor(argparse.Namespace(no_wait=True), host, intent, reservation, staged)
        self.assertTrue(seen['named'])
        pending.unlink()

    def test_every_up_and_down_sweeps_stale_payloads(self) -> None:
        secrets = self.d / 'secrets'
        secrets.mkdir()
        stale, fresh = secrets / 'old.json', secrets / 'new.json'
        for p in (stale, fresh):
            p.write_text('{}')
        os.utime(stale, (time.time() - 700, time.time() - 700))
        fl._sweep_launch_secrets()
        self.assertEqual(sorted(p.name for p in secrets.iterdir()), ['new.json'])

    def test_the_runner_can_delete_its_payload_in_its_own_folder(self) -> None:
        # a device's tree is shown only secrets/<sid>/, the payload's own folder, writable, so the runner's delete on read leaves
        # nothing on disk; the empty folder goes with the sweep
        a = self.parse(['--secrets', str(self.sec), '--secret-arg', 'pin'])
        pending, _ = fl._launch_secrets(a, 'sid9')
        pending.publish()
        payload = self.d / 'secrets' / 'sid9' / 'launch.json'
        self.assertEqual(Path(str(pending)), payload)
        self.assertEqual(oct(payload.stat().st_mode & 0o777), '0o600')
        self.assertEqual(oct((self.d / 'secrets' / 'sid9').stat().st_mode & 0o777), '0o700')
        payload.unlink()   # what the runner does once it read it
        self.assertEqual(list((self.d / 'secrets' / 'sid9').iterdir()), [])
        old = time.time() - fl.LAUNCH_SECRETS_MAX_AGE_S - 5
        os.utime(self.d / 'secrets' / 'sid9', (old, old))
        fl._sweep_launch_secrets()
        self.assertEqual(list((self.d / 'secrets').iterdir()), [])

    def test_short_secret_arguments_are_recorded_by_name(self) -> None:
        # REVIEW-1561 P2: a value under 4 characters is not text-replaced, so the runner records the argument by position
        sec = self.d / 'short.json'
        sec.write_text(json.dumps({'pin': '42', 'long': 'hunter2-app'}))
        a = self.parse(['--secrets', str(sec), '--app-arg=-p', '--secret-arg', 'pin', '--app-arg=42', '--secret-arg', 'long'])
        pending, _ = fl._launch_secrets(a, 'sid7')
        pending.publish()
        body = json.loads(Path(pending).read_text())
        from test_runner_park_state import runner
        m = runner()
        parsed = m.parse_launch_secrets(body)
        self.assertEqual(m.recorded_launch_args(parsed), ['-p', '<secret:pin>', '42', '<secret:long>'])
        self.assertEqual(m.launch_secrets_summary(body, parsed)['names'], ['long', 'pin'])
        self.assertEqual(parsed['args'], ['-p', '42', '42', 'hunter2-app'])

    def test_result_json_holds_no_secret_value_at_any_length(self) -> None:
        # REVIEW-1579-r1 B1: launch.argv is a second copy of the app arguments; it is saved masked by position
        sec = self.d / 'short.json'
        sec.write_text(json.dumps({'pin': '42', 'long': 'hunter2-app'}))
        a = self.parse(['--secrets', str(sec), '--app-arg=-p', '--secret-arg', 'pin', '--secret-arg', 'long'])
        pending, _ = fl._launch_secrets(a, 'sid9')
        pending.publish()
        body = json.loads(Path(pending).read_text())
        from test_runner_park_state import runner
        m = runner()
        launch_secrets = m.parse_launch_secrets(body)
        app_arguments = ['-AppleTextDirection', 'NO']
        launch_secrets['app_offset'] = len(app_arguments)
        app_arguments += launch_secrets['args'] + ['-AppleLanguages', '(en)']
        for argv in (['mldr', 'App', *app_arguments],   # plain
                     ['python3', 'guard.py', '--', 'mldr', 'DisplayHost', 'mldr', 'App', 'sock', '/p', *app_arguments],   # guarded
                     # REVIEW-1579r2: a copy of the app arguments earlier in argv; the search from the end finds the app's own
                     ['gdb', '--args', *app_arguments, '--', 'mldr', 'App', *app_arguments]):
            with self.subTest(argv=argv[0]):
                run = self.d / ('run-' + argv[0])
                head = argv[:len(argv) - len(app_arguments)]
                run.mkdir()
                real = list(argv)
                record = {'launch': {'argv': argv, 'env': {}}, 'app_arguments_extra': m.recorded_launch_args(launch_secrets)}
                launch_secrets['argv_mask'] = m.secret_argv_mask(argv, app_arguments, launch_secrets)
                save = m.record_writer(record, argparse.Namespace(full_record=False), run, launch_secrets, lambda: '/p')[3]
                save()
                text = (run / 'result.json').read_text()
                self.assertNotIn('"42"', text)
                self.assertNotIn('hunter2', text)
                saved = json.loads(text)['launch']['argv']
                tail = ['-AppleTextDirection', 'NO', '-p', '<secret:pin>', '<secret:long>', '-AppleLanguages', '(en)']
                if argv[0] == 'gdb':   # the earlier copy is masked too
                    head = ['gdb', '--args', *tail, '--', 'mldr', 'App']
                self.assertEqual(saved, head + tail)
                self.assertEqual(record['launch']['argv'], real, 'the real argv stays in memory for the relaunch')

    def test_a_published_payload_is_young_whatever_staging_took(self) -> None:
        a = self.parse(['--secrets', str(self.sec), '--secret-arg', 'pin'])
        pending, _ = fl._launch_secrets(a, 'sid10')
        os.utime(pending.fd, (time.time() - 3600, time.time() - 3600))   # a launch that staged for an hour
        pending.publish()
        self.assertLess(time.time() - Path(pending).stat().st_mtime, 60)
        fl._sweep_launch_secrets()
        self.assertTrue(Path(pending).exists())
        pending.unlink()

    def test_missing_name_does_not_print_values(self):
        a = self.parse(['--secrets', str(self.sec), '--secret-env', 'X=nope'])
        with self.assertRaises(fl.Fail) as cm:
            fl._launch_secrets(a, 'sid2')
        self.assertNotIn('hunter2', str(cm.exception.__dict__))

    def test_no_secrets_no_file(self):
        self.assertEqual(fl._launch_secrets(self.parse(['--app-arg', 'a']), 'sid3'), (None, None))
        with self.assertRaises(fl.Fail):
            fl._launch_secrets(self.parse(['--secret-arg', 'pin']), 'sid4')   # needs --secrets


if __name__ == '__main__':
    unittest.main()


class LaunchSecretPolicy(unittest.TestCase):

    def test_legacy_launch_env_rejects_line_separators(self) -> None:
        args = argparse.Namespace(secret_env=["TOKEN=key"], secrets="-")
        for sep in ("\t", "\n", "\r"):
            with (
                self.subTest(sep=sep),
                mock.patch.object(sys, "stdin", io.StringIO(json.dumps({"key": "a" + sep + "b"}))),
                self.assertRaisesRegex(fl.Fail, "cannot contain tabs or line breaks"),
            ):
                fl._launch_secrets(args, "fixture")
