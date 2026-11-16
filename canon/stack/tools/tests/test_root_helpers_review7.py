import ast
import io
import os
import signal
import types
import unittest
from pathlib import Path
from unittest import mock


class KillrunChild(unittest.TestCase):
    def setup_child(self, **extra):
        source = Path(__file__).resolve().parents[1] / 'killrun.py'
        node = next(n for n in ast.parse(source.read_text()).body if isinstance(n, ast.FunctionDef) and n.name == 'send_as_owner')
        fake = mock.Mock(fork=lambda: 0, geteuid=lambda: 0, getuid=lambda: 1001,
                         getresuid=lambda: (1001,)*3, environ={'SUDO_GID': '1234'})
        fake._exit.side_effect = lambda code: (_ for _ in ()).throw(SystemExit(code))
        ns = dict(os=fake, OWNER=1001, signal=mock.Mock(),
                  open=lambda *a: io.StringIO('CapPrm: 0\nCapEff: 0\nCapInh: 0\nCapAmb: 0\n'))
        ns.update(extra)
        exec(compile(ast.Module(body=[node], type_ignores=[]), str(source), 'exec'), ns)
        return ns, fake

    def call(self, ns):
        with self.assertRaises(SystemExit) as exit:
            ns['send_as_owner'](42, signal.SIGTERM)
        return exit.exception.code

    def test_effective_root_drops_to_sudo_gid(self):
        ns, fake = self.setup_child()
        self.assertEqual(self.call(ns), 0)
        fake.setresgid.assert_called_once_with(1234, 1234, 1234)
        fake.setresuid.assert_called_once_with(1001, 1001, 1001)

    def test_child_catches_non_os_errors(self):
        ns, fake = self.setup_child()
        fake.setresgid.side_effect = KeyError('account disappeared')
        self.assertEqual(self.call(ns), 1)
        ns['signal'].pidfd_send_signal.assert_not_called()

    def test_uid_and_capabilities_verified(self):
        for bad_uid in (True, False):
            ns, fake = self.setup_child()
            if bad_uid:
                fake.getresuid = lambda: (1001, 0, 0)
            else:
                ns['open'] = lambda *a: io.StringIO('CapPrm: 20\nCapEff: 20\nCapInh: 0\nCapAmb: 0\n')
            self.assertEqual(self.call(ns), 1)
            ns['signal'].pidfd_send_signal.assert_not_called()

    def test_esrch_is_success_in_parent(self):
        ns, fake = self.setup_child()
        ns['signal'].pidfd_send_signal.side_effect = ProcessLookupError()
        self.assertEqual(self.call(ns), 2)
        fake.fork = lambda: 123
        fake.waitpid.return_value = (123, 2 << 8)
        fake.waitstatus_to_exitcode = os.waitstatus_to_exitcode
        self.assertTrue(ns['send_as_owner'](42, signal.SIGTERM))
