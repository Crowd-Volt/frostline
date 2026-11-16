"""Exact cancellation and native admission race regressions (host-compiled real helper)."""
import ctypes
import json
import shutil
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock
from tests.test_view import V

class ExpiryProtocol(unittest.TestCase):
    def test_cancel_vs_claim_and_mixed_cli(self):
        if not shutil.which('cc'):
            self.skipTest('cc required')
        source = Path(__file__).resolve().parents[4] / 'runtime/arm-iohid-transport/iohid_touch_injector.m'
        text = source.read_text()
        start = text.index('static int claim_plan(')
        helper = text[start:text.index('\n}\n', start) + 3].replace('static int', 'int', 1)
        with tempfile.TemporaryDirectory() as d:
            fr = Path(d)
            c = fr / 'probe.c'
            c.write_text('#include <errno.h>\n#include <limits.h>\n#include <stdio.h>\n#include <unistd.h>\n#define CV_PLAN_DIR ' + json.dumps(d) + '\n' + helper)
            subprocess.run(['cc', '-shared', '-fPIC', '-Wall', '-Werror', str(c), '-o', str(fr/'probe.so')], check=True, capture_output=True)
            claim = ctypes.CDLL(str(fr/'probe.so')).claim_plan
            with mock.patch.object(V, 'F', return_value=mock.Mock(PLAN_MAGIC=123)), mock.patch.object(V.PlanWriter, '_ctx', return_value=1), mock.patch.object(threading.Thread, 'start'):
                w = V.PlanWriter(fr, {'id':'s', 'frames': d})
            def path(n, ext):
                return fr / ('frostline-input-plan-%d.%s' % (n, ext))
            (fr/'context-s.n').write_text('1')
            # CLI plan 1 has a 60s wait and is absent from the viewer's owned set.
            path(1, 'bin').write_bytes(b'cli-long-gesture')
            (fr/'plan-s.n').write_text('2')
            with mock.patch.object(V.time, 'monotonic', return_value=0):
                viewer = w.write([b'x'])
            with mock.patch.object(V.time, 'monotonic', return_value=17):
                w._prune_budget()
            self.assertEqual(claim(1), 0)
            self.assertEqual(path(1,'taken').read_bytes(), b'cli-long-gesture')
            self.assertEqual(claim(viewer), 125) # Linux ECANCELED
            # Both deterministic orders, plus concurrent fuzz against the actual C helper.
            for n in range(3, 1003):
                path(n,'bin').write_bytes(b'payload')
                if n == 3:
                    self.assertEqual(claim(n), 0)
                    self.assertFalse(w._cancel_plan(n))
                elif n == 4:
                    self.assertTrue(w._cancel_plan(n))
                    self.assertEqual(claim(n), 125)
                else:
                    barrier = threading.Barrier(2)
                    result = []
                    def reader():
                        barrier.wait()
                        result.append(claim(n))
                    t = threading.Thread(target=reader); t.start()
                    barrier.wait(); cancelled = w._cancel_plan(n); t.join()
                    self.assertEqual(result, [125 if cancelled else 0])
                self.assertNotEqual(path(n,'taken').exists(), path(n,'cancel').exists())
                path(n,'taken').unlink(missing_ok=True); path(n,'cancel').unlink(missing_ok=True)
            # A claimed, expired plan remains in the budget until completion.
            V.PlanWriter._device_pending[d][1] = 0
            with mock.patch.object(V.time, 'monotonic', return_value=17):
                self.assertIn(1, w._prune_budget())
            (fr/'frostline-plan-result-1.json').write_text('{"status":"done"}')
            self.assertNotIn(1, w._prune_budget())
            for n in (0, 2147483647, 2147483648):
                (fr/'plan-s.n').write_text(str(n))
                with self.assertRaisesRegex(OSError, 'sequence exhausted'):
                    w._write([b'x'])
            self.assertEqual(claim(2147483647), 22)
            V.PlanWriter._device_pending.pop(d, None)

    def test_reaper_releases_budget_before_unlinking_result(self):
        with tempfile.TemporaryDirectory() as d:
            fr = Path(d)
            w = V.PlanWriter.__new__(V.PlanWriter)
            w.fr = fr
            w.pending = [(1, 0)]
            w.lock = threading.Lock()
            w.closed = True
            w.done = w.aborts = 0
            V.PlanWriter._device_pending[d] = {1: 0}
            (fr/'frostline-plan-result-1.json').write_text('{"status":"cancelled"}')
            # Result arrives after the prune pass, before the per-writer read.
            with mock.patch.object(w, '_prune_budget'), mock.patch.object(V.time, 'sleep'):
                w._reap()
            self.assertEqual(V.PlanWriter._device_pending.pop(d), {})
            self.assertEqual((w.done, w.aborts), (1, 1))
