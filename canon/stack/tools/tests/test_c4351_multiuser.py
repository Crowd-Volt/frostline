"""canon4.35.1 (build stream, team box: several frostline-users share the service user): FROSTLINE_DEVICE reaches the
service user as --device even with an old sudoers drop-in, and a busy default device points the caller at their own device."""
import importlib.util
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
import frostline_client as FCL  # noqa: E402

_kit = tempfile.TemporaryDirectory()
os.environ.setdefault('FROSTLINE_HOME', _kit.name)
os.environ.setdefault('FROSTLINE_STATE', _kit.name)
sys.dont_write_bytecode = True
_argv, sys.argv = sys.argv, ['frostline.py']
_spec = importlib.util.spec_from_file_location('frostline_t4351', TOOLS / 'frostline_core.py')
F = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(F)
sys.argv = _argv


class Client(unittest.TestCase):
    def test_env_device_becomes_argument(self):
        with mock.patch.dict(os.environ, {'FROSTLINE_DEVICE': 'alice'}):
            argv = FCL.dispatch_argv(['up', 'settings'], False)
        self.assertEqual(argv[-4:], ['--device', 'alice', 'up', 'settings'])

    def test_explicit_device_wins(self):
        with mock.patch.dict(os.environ, {'FROSTLINE_DEVICE': 'alice'}):
            for args in (['--device', 'bob', 'up', 'x'], ['up', 'x', '--device=bob']):
                self.assertEqual(FCL.device_args(args), [])

    def test_no_env_no_device(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop('FROSTLINE_DEVICE', None)
            self.assertEqual(FCL.device_args(['up', 'x']), [])


class OutputsWithDevice(unittest.TestCase):
    """build stream (team box): `screenshot PATH --device NAME` and `--device NAME screenshot PATH` write the file as the
    caller (the PNG streams back like `screenshot -`); record/report/audio still take the caller-output route."""
    def run_main(self, args, **patches):
        with mock.patch.object(sys, 'argv', ['frostline'] + args), mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop('FROSTLINE_DEVICE', None)
            with self.assertRaises(SystemExit):
                FCL.main()
            return os.environ.get('FROSTLINE_DEVICE')

    def test_screenshot_path_device_either_side(self):
        for args in (['screenshot', '/tmp/x.png', '--device', 'alice'], ['--device', 'alice', 'screenshot', '/tmp/x.png'],
                     ['--device=alice', 'screenshot', '/tmp/x.png', '--json']):
            seen = {}

            def fake_fetch(interactive, dest, device=None, extra=()):   # canon4.37.5: #656 passes the options after PATH
                seen['dest'] = str(dest)
                seen['extra'] = list(extra)
                seen['argv'] = FCL.dispatch_argv(['screenshot', '-'], interactive)
                return str(dest), None
            with mock.patch.object(FCL, 'fetch_png', fake_fetch), mock.patch('builtins.print'):
                dev = self.run_main(args)
            self.assertEqual(seen.get('dest'), '/tmp/x.png', args)
            self.assertEqual(seen.get('extra'), [], args)   # --json is the client's, never the service's
            self.assertEqual(dev, 'alice')
            self.assertEqual(seen['argv'][-4:], ['--device', 'alice', 'screenshot', '-'], args)

    def test_record_with_device_first_takes_the_caller_route(self):
        seen = {}

        def fake_out(raw, cmd, json_out, interactive):
            seen['raw'], seen['cmd'] = raw, cmd
            return 0
        with mock.patch.object(FCL, 'outputs_as_caller', fake_out):
            dev = self.run_main(['--device', 'alice', 'record', '/tmp/take', '--seconds', '2'])
        self.assertEqual(seen.get('cmd'), 'record')
        self.assertNotIn('--device', seen['raw'])
        self.assertEqual(dev, 'alice')


class PlainUpBesideTools(unittest.TestCase):
    """canon4.35.1 (root): a plain up beside only tool devices takes a free device; beside a person's session it stays busy"""
    def free(self, sessions, dev_arg=None, device=None):
        with mock.patch.object(F, 'live_sessions', lambda: [(None, x) for x in sessions]), \
                mock.patch.object(F, '_DEV_ARG', dev_arg), mock.patch.object(F, 'DEVICE', device):
            return F._up_free_device()

    def test_exec_host_and_test_devices_only(self):
        self.assertTrue(self.free([{'device': 'd1', 'exec_host': {'idle_s': 1800}}, {'device': 't1', 'xct': {}}]))

    def test_background_cache_alone_keeps_solo(self):
        self.assertFalse(self.free([{'device': 'bgcache'}]))
        self.assertFalse(self.free([]))

    def test_an_app_session_keeps_busy(self):
        self.assertFalse(self.free([{'device': 'd1', 'exec_host': {'idle_s': 1}}, {'device': None, 'app': {}}]))
        self.assertFalse(self.free([{'device': 'alice', 'app': {}}]))

    def test_solo_exec_host_keeps_busy(self):
        self.assertFalse(self.free([{'device': None, 'exec_host': {'idle_s': 1800}}]))

    def test_explicit_device_untouched(self):
        self.assertFalse(self.free([{'device': 'd1', 'exec_host': {}}], dev_arg='d3'))


class BusyNext(unittest.TestCase):
    def test_other_caller_gets_own_device(self):
        with mock.patch.dict(os.environ, {'FROSTLINE_CALLER': 'alice', 'USER': 'frostline'}), mock.patch.object(F, 'DEVICE', None):
            n = F.busy_next()
            self.assertIn('FROSTLINE_DEVICE=alice', n)
            self.assertIn('whole host', n)

    def test_service_user_or_odd_name_gets_d2(self):
        for caller in ('frostline', 'a.b@c', ''):
            with mock.patch.dict(os.environ, {'FROSTLINE_CALLER': caller, 'USER': 'frostline'}), mock.patch.object(F, 'DEVICE', None):
                self.assertIn('frostline down', F.busy_next())

    def test_host_busy_names_own_device(self):
        with mock.patch.dict(os.environ, {'FROSTLINE_CALLER': 'alice', 'USER': 'frostline'}):
            self.assertIn('FROSTLINE_DEVICE=alice', F.host_busy_next())
        with mock.patch.dict(os.environ, {'FROSTLINE_CALLER': 'a.b', 'USER': 'frostline'}):
            self.assertIn('FROSTLINE_DEVICE=NAME', F.host_busy_next())

    def test_named_device_busy(self):
        with mock.patch.dict(os.environ, {'FROSTLINE_CALLER': 'alice', 'USER': 'frostline'}), mock.patch.object(F, 'DEVICE', 'alice'):
            self.assertIn('--device alice down', F.busy_next())


if __name__ == '__main__':
    unittest.main()
