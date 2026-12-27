"""lab 2 t174: the runner and the supervisor hand their freed heap back once launch preparation is over (release_free_heap).
Host-only; nothing is launched: the functions are read from the sources (ast) and run with a stand-in allocator."""
import ast
import os
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import patch
from _names import RUNNER_PY

HERE = Path(__file__).resolve().parent
RUNNER = HERE.parents[3] / RUNNER_PY
CLI = HERE.parents[1] / 'tools/frostline_core.py'


def load(path, name, extra=None):
    tree = ast.parse(path.read_text())
    fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == name)
    ns = {'os': os, 'sys': sys}
    ns.update(extra or {})
    exec(compile(ast.Module([fn], []), str(path), 'exec'), ns)
    return ns[name], tree


class FakeCtypes(types.SimpleNamespace):
    def __init__(self, result=1, fail=None):
        self.calls = []
        trim = self._trim = types.SimpleNamespace(argtypes=None, restype=None)

        def call(arg):
            self.calls.append(arg)
            return result
        trim.__call__ = call
        self.c_size_t, self.c_int = 'size_t', 'int'

        class Lib:
            def __getattr__(inner, attr):
                if fail:
                    raise fail(attr)
                if attr != 'malloc_trim':
                    raise AttributeError(attr)
                fn = call
                fn.argtypes = fn.restype = None
                return fn
        self.CDLL = lambda name: Lib()


class RunnerTrim(unittest.TestCase):
    def setUp(self):
        if not RUNNER.is_file():
            self.skipTest(RUNNER_PY + ' is outside this buildkit-only copy')
        self.switch = {}
        self.fake = FakeCtypes()
        self.fn, self.tree = load(RUNNER, 'release_free_heap', {
            'ctypes': self.fake, 'fl_switch': lambda name, default='1': self.switch.get(name, default)})

    def test_on_by_default_and_trims_once(self):
        self.assertTrue(self.fn())
        self.assertEqual(self.fake.calls, [0])

    def test_switch_off(self):
        self.switch['FROSTLINE_RUNNER_TRIM'] = '0'
        self.assertFalse(self.fn())
        self.assertEqual(self.fake.calls, [])

    def test_a_libc_without_malloc_trim_is_not_an_error(self):
        self.fn.__globals__['ctypes'] = FakeCtypes(fail=AttributeError)
        self.assertFalse(self.fn())

    def test_a_save_on_a_resting_phone_leaves_pythons_own_round_out(self):
        rounds = []
        with patch('gc.collect', lambda: rounds.append(1)):
            self.assertTrue(self.fn(collect=False))
            self.assertEqual((rounds, self.fake.calls), ([], [0]))
            self.assertTrue(self.fn())
        self.assertEqual((rounds, self.fake.calls), ([1], [0, 0]))

    def test_once_more_when_the_start_is_over_and_after_each_save_at_rest(self):
        """the texts of the launch record stayed in the heap of every phone: 2.4 MiB"""
        loops = [n for n in ast.walk(self.tree) if isinstance(n, ast.While) and 'proc.poll() is None' in ast.unparse(n.test) and 'args.seconds' in ast.unparse(n.test)]
        text = ast.unparse(loops[0])
        self.assertIn("if len(snapshots) >= 4 and 'runner_heap_trim_settled' not in record:\n        record['runner_heap_trim_settled'] = release_free_heap()", text)
        self.assertIn('if shader_inputs_changed():\n            save()\n            release_free_heap(collect=False)', text)
        self.assertEqual(text.count('release_free_heap('), 2)

    def test_called_once_after_preparation(self):
        calls = [n for n in ast.walk(self.tree) if isinstance(n, ast.Call) and getattr(n.func, 'id', '') == 'release_free_heap']
        self.assertEqual(len(calls), 3)   # and the two of the test above
        src = RUNNER.read_text()
        self.assertLess(src.index("preparation_stage('launch-ready')"), src.index("record['runner_heap_trim'] = release_free_heap()"))


class SupervisorTrim(unittest.TestCase):
    def setUp(self):
        self.fn, self.tree = load(CLI, 'release_free_heap')

    def test_off_switch_is_read_from_the_environment(self):
        with patch.dict(os.environ, {'FROSTLINE_RUNNER_TRIM': '0'}):
            self.assertFalse(self.fn())

    def test_default_runs_and_never_raises(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertIn(self.fn(), (True, False))

    def test_first_statement_of_the_wait_loop(self):
        fn = next(n for n in self.tree.body if isinstance(n, ast.FunctionDef) and n.name == 'supervise_tail')
        first = ast.unparse(fn.body[0])
        self.assertEqual(first, 'release_free_heap()')


if __name__ == '__main__':
    unittest.main()
