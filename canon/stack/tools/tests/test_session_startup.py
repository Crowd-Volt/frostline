"""L4-0160: reboot recovery, bounded lock contention and refused-run retention."""
import argparse
import ast
import fcntl
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

SOURCE = Path(__file__).resolve().parents[1] / 'frostline_core.py'


def functions(**extra):
    names = {'Fail', 'read_session', '_boot_id', '_launch_lock', '_unique_sid', '_sessions_reserving'}
    nodes = [n for n in ast.parse(SOURCE.read_text()).body
             if isinstance(n, (ast.FunctionDef, ast.ClassDef)) and n.name in names]
    ns = dict(Path=Path, json=json, fcntl=fcntl, time=time, os=os, DEVICE=None)
    ns.update(extra)
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(SOURCE), 'exec'), ns)
    return ns


class SessionStartupTest(unittest.TestCase):
    def test_reboot_and_legacy_dead_supervisor(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 'session.json'
            ns = functions(SESSION=p, supervisor_alive=lambda s: False)
            for row in ({'state': 'ready', 'supervisor_pid': 123},
                        {'state': 'booting', 'boot_id': 'previous-boot', 't_up': time.time()}):
                p.write_text(json.dumps(row))
                out = ns['read_session']()
                self.assertEqual(out['state'], 'failed')
                self.assertTrue(out['orphaned'])
                self.assertEqual(json.loads(p.read_text()), row)  # do not race a supervisor write

    def test_live_and_pending_session_not_reclassified(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 'session.json'
            ns = functions(SESSION=p, supervisor_alive=lambda s: True)
            for row in ({'state': 'ready', 'supervisor_pid': 123},
                        {'state': 'booting', 't_up': time.time()}, {'state': 'ended'}):
                p.write_text(json.dumps(row))
                self.assertEqual(ns['read_session'](), row)

    def test_previous_boot_pending_launch_does_not_reserve_cpus(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 'session.json'
            p.write_text(json.dumps({'state': 'booting', 'boot_id': 'previous-boot', 't_up': time.time()}))
            ns = functions(session_files=lambda: [p], supervisor_alive=lambda s: False)
            self.assertEqual(ns['_sessions_reserving'](), [])

    def test_lock_releases_and_timeout(self):
        lock = functions()['_launch_lock']
        with tempfile.NamedTemporaryFile() as f:
            fd = os.open(f.name, os.O_RDWR)
            try:
                fcntl.flock(f.fileno(), fcntl.LOCK_EX)
                start = time.monotonic()
                with self.assertRaises(BlockingIOError):
                    lock(fd, fcntl.LOCK_EX, timeout=.05)
                self.assertLess(time.monotonic() - start, .5)
                t = threading.Thread(target=lambda: (time.sleep(.05), fcntl.flock(f.fileno(), fcntl.LOCK_UN)))
                t.start()
                try:
                    lock(fd, fcntl.LOCK_EX, timeout=1)
                finally:
                    t.join()
            finally:
                os.close(fd)

    def test_refused_empty_run_removed_evidence_kept(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 'run'
            sys.path.insert(0, str(SOURCE.parent))
            self.addCleanup(sys.path.remove, str(SOURCE.parent))
            from frostline_commands import up_effects

            def refuse(a, host: up_effects.Host):
                p.mkdir()
                a._pending_run = p
                if a.evidence:
                    (p / 'receipt.json').write_text('{}')
                raise ValueError('refused')
            host = up_effects.Host(functions())
            for evidence in (False, True):
                with patch.object(up_effects, 'launch', refuse), self.assertRaises(ValueError):
                    up_effects.execute(argparse.Namespace(evidence=evidence), host)
                self.assertEqual(p.exists(), evidence)

    def test_names_unique_at_subsecond_resolution(self):
        with tempfile.TemporaryDirectory() as d:
            fn = functions(RUNS=Path(d))['_unique_sid']
            names = [fn() for _ in range(100)]
            self.assertEqual(len(set(names)), 100)


if __name__ == '__main__':
    unittest.main()
