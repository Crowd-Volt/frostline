"""Public down must not turn a rejected cleanup inspection into safe-stop success."""
import ast
import contextlib
import json
import os
import re
import subprocess
import sys
import time
import types
import unittest
from pathlib import Path
from unittest.mock import Mock

SOURCE = Path(__file__).resolve().parents[1] / 'frostline_core.py'


DOWN_BY_SESSION = {'stop_requester', '_proc_ppid_uid', '_proc_comm', '_why_text', 'note_stop', 'session_started', '_epoch_text', 'down_mismatch', '_down_addressed', '_standby_claim_held', '_down_ask', 'STOP_REQUESTS', 'STOP_REQUESTS_MAX_BYTES'}   # the stop record helpers _cmd_down calls


def harness(results):
    names = {'Fail', 'killrun', 'reap_leftovers', 'reap_dead_session'} | DOWN_BY_SESSION
    nodes = [n for n in ast.parse(SOURCE.read_text()).body
             if (isinstance(n, (ast.FunctionDef, ast.ClassDef)) and n.name in names)
             or (isinstance(n, ast.Assign) and getattr(n.targets[0], 'id', None) in names)]
    session = dict(id='test-session', state='ended', prefix='/isolated/dn-test/p')
    run = Mock(side_effect=results)
    ns: dict = dict(Path=Path, CANON=Path('/kit'), R=Path('/isolated'), INSTALLED=True,
              subprocess=types.SimpleNamespace(run=run),
              roots=lambda s: [s['prefix']], read_session=lambda: session,
              supervisor_alive=lambda s: False,
              shutdown_resources=lambda s, left: {'cleanup_verified': not left},
              release_dead_mounts=Mock(),
              stop_execs=lambda **k: [], json=json, os=os, re=re, time=time, contextlib=contextlib, CALLER=None, sys=sys, math=__import__('math'), stat=__import__('stat'), fcntl=__import__('fcntl'), DEVICE=None, BG_DEVICE='bgcache',
              write_session=lambda *a, **k: None, _pool_down_cancel=lambda *_: (session, None), _bg_release_if_due=lambda: None, _bg_hold=lambda: None)
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(SOURCE), 'exec'), ns)
    from frostline_commands.host import Host
    from frostline_commands.lifecycle import down

    ns['cmd_down'] = lambda args: down(args, Host(ns, entry_file=str(SOURCE)))
    return ns, run


def result(rc=0, stdout='', stderr=''):
    return subprocess.CompletedProcess([], rc, stdout, stderr)


class DownInspectionTest(unittest.TestCase):
    def test_an_ended_sessions_mounts_are_released_only_when_nothing_of_it_runs(self) -> None:
        ns, _ = harness([result()])
        ns['cmd_down'](None)
        ns['release_dead_mounts'].assert_called_once()
        left = result(stdout='owned 123 runtime')
        ns, _ = harness([left, result(), left])   # a process survives the kill: nothing is unmounted under it
        with contextlib.suppress(SystemExit, ns['Fail']):
            ns['cmd_down'](None)
        ns['release_dead_mounts'].assert_not_called()

    def test_rejected_inspection_cannot_report_success(self):
        ns, run = harness([result(1, stderr='sudo: a password is required')])
        with self.assertRaises(ns['Fail']) as raised:
            ns['cmd_down'](None)
        self.assertEqual(raised.exception.kind, 'cleanup-failed')
        self.assertEqual(raised.exception.extra['returncode'], 1)
        self.assertEqual(run.call_count, 1)

    def test_failed_signal_or_final_inspection_cannot_report_success(self):
        for replies in ([result(stdout='owned 123 runtime'), result(1), result()],
                        [result(stdout='owned 123 runtime'), result(), result(1)]):
            with self.subTest(replies=replies):
                ns, _ = harness(replies)
                with self.assertRaises(ns['Fail']):
                    ns['cmd_down'](None)

    def test_verified_empty_and_successful_reap(self):
        for replies in ([result()], [result(stdout='owned 123 runtime'), result(), result()]):
            ns, _ = harness(replies)
            out = ns['cmd_down'](None)
            self.assertTrue(out['ok'])
            self.assertEqual(out['leftover'], [])

    def test_verified_survivor_is_not_success(self):
        ns, _ = harness([result(stdout='owned 123 runtime'), result(),
                         result(stdout='owned 123 runtime')])
        self.assertFalse(ns['cmd_down'](None)['ok'])


if __name__ == '__main__':
    unittest.main()
