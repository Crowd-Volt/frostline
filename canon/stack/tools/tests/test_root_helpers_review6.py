import ast
import io
import contextlib
import os
from pathlib import Path
import signal
import types
import unittest
from unittest import mock
from tests.test_root_helpers_review5 import load, TOOLS


class Review6(unittest.TestCase):
    def test_sensitive_read_has_no_root_fallback(self):
        ss = load('stallsnap_r6', TOOLS / 'stallsnap.py')
        with mock.patch.object(ss, 'as_user', contextlib.nullcontext), \
                mock.patch.object(ss.os, 'open', side_effect=[PermissionError(), 123]) as opened:
            self.assertIsNone(ss.rd_at(42, 'maps', user=True))
            self.assertEqual(opened.call_count, 1)

    def test_signal_drops_all_ids_before_pidfd_signal(self):
        src = TOOLS / 'killrun.py'
        nodes = [n for n in ast.parse(src.read_text()).body
                 if isinstance(n, ast.FunctionDef) and n.name == 'send_as_owner']
        calls = []
        fake_os = types.SimpleNamespace(fork=lambda: 0, getuid=lambda: 1001, geteuid=lambda: 0,
            getresuid=lambda: (1001,) * 3, environ={'SUDO_GID': '1002'},
            setgroups=lambda x: calls.append(('groups', x)),
            setresgid=lambda *x: calls.append(('gid', x)),
            setresuid=lambda *x: calls.append(('uid', x)),
            _exit=lambda x: (_ for _ in ()).throw(SystemExit(x)))
        ns = dict(open=lambda *a: io.StringIO('CapPrm: 0\nCapEff: 0\nCapInh: 0\nCapAmb: 0\n'), os=fake_os, OWNER=1001, signal=types.SimpleNamespace(
            pidfd_send_signal=lambda *x: calls.append(('signal', x))),
            pwd=types.SimpleNamespace(getpwuid=lambda u: types.SimpleNamespace(pw_gid=1002)))
        exec(compile(ast.Module(body=nodes, type_ignores=[]), str(src), 'exec'), ns)
        with self.assertRaises(SystemExit) as ended:
            ns['send_as_owner'](42, signal.SIGTERM)
        self.assertEqual(ended.exception.code, 0)
        self.assertEqual(calls, [('groups', []), ('gid', (1002,)*3),
            ('uid', (1001,)*3), ('signal', (42, signal.SIGTERM))])

    def test_sensitive_read_keeps_member_credentials_through_read(self):
        ss = load('stallsnap_read_r6', TOOLS / 'stallsnap.py')
        active = []
        @contextlib.contextmanager
        def member():
            active.append(True)
            try:
                yield
            finally:
                active.pop()
        stream = mock.MagicMock()
        stream.__enter__.return_value = stream
        def read(*args):
            self.assertTrue(active, 'sensitive bytes read after restoring root credentials')
            return b'safe'
        stream.read.side_effect = read
        with mock.patch.object(ss, 'as_user', member), \
                mock.patch.object(ss.os, 'open', return_value=123), \
                mock.patch.object(ss.os, 'close'), mock.patch.object(ss.os, 'fdopen', return_value=stream):
            self.assertEqual(ss.rd_at(42, 'syscall', user=True), 'safe')
