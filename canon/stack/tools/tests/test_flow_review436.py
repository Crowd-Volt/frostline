"""lab 4 L4-0253 (4.36 integration review, #426): flow includes and expressions fail one step, never the run.

- Two files that name each other through ${FILE} runFlow includes recursed to RecursionError (each dynamic include started a
  fresh stack). Now one execution stack covers every include: the cycle is a failed step.
- One flow run executes at most FLOW_MAX_STEPS steps; a YAML alias that contains itself is a FlowSpecError at load.
- ${true} / ${false} / ${null} are literals (they looked up environment variables), and "x".includes() is an ExprError
  (it raised IndexError and aborted the report).
"""
import os
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path
from unittest import mock

from _scratch import scratch_dir

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
os.environ['FROSTLINE_HOME'] = str(HERE.parent)
os.environ['FROSTLINE_STATE'] = scratch_dir(prefix='lab-l4-0253-')
sys.argv = ['frostline']
import frostline_core as F  # noqa: E402
import frostline_maestro as M  # noqa: E402


def write(d, name, text):
    p = Path(d) / name
    p.write_text(textwrap.dedent(text))
    return p


def run(path, cli=None):
    header, steps = F.flow_load(path)
    runner = F._FlowRun(lambda: None, M.Env(cli or {}))
    try:
        runner.run(steps, runner.cli_env.child(header.get('env') or {}))
    except F._FlowStop:
        pass
    return runner


class DynamicIncludes(unittest.TestCase):
    def test_dynamic_cycle_is_a_failed_step(self):
        old = sys.getrecursionlimit()
        sys.setrecursionlimit(400)   # the review's reduced limit: before the fix this ended in RecursionError
        self.addCleanup(sys.setrecursionlimit, old)
        with tempfile.TemporaryDirectory() as d:
            a = write(d, 'a.yaml', """\
                env:
                  NEXT: b.yaml
                ---
                - runFlow: ${NEXT}
                """)
            write(d, 'b.yaml', """\
                env:
                  BACK: a.yaml
                ---
                - runFlow: ${BACK}
                """)
            r = run(a)
            failed = [x for x in r.rows if x.get('status') == 'failed']
            self.assertTrue(any('cycle' in (x.get('error') or '') for x in failed), r.rows)
            self.assertLess(len(r.rows), 10)
            self.assertEqual(r.files, [])   # the stack unwinds

    def test_step_budget(self):
        with tempfile.TemporaryDirectory() as d:
            p = write(d, 'many.yaml', 'appId: x\n---\n' + ''.join('- assertTrue: true\n' for _ in range(8)))
            saved = F.FLOW_MAX_STEPS
            F.FLOW_MAX_STEPS = 5
            self.addCleanup(setattr, F, 'FLOW_MAX_STEPS', saved)
            patch = mock.patch.object(F, 'read_session', lambda: {'app': {'bundle_id': 'x'}})   # restores the real one
            patch.start()
            self.addCleanup(patch.stop)
            r = run(p)
            self.assertEqual([x['status'] for x in r.rows], ['passed'] * 5 + ['failed'])
            self.assertIn('more than 5 steps', r.rows[-1]['error'])

    def test_self_containing_alias_refused_at_load(self):
        with tempfile.TemporaryDirectory() as d:
            p = write(d, 'alias.yaml', """\
                ---
                - retry: &r
                    maxRetries: 1
                    commands:
                      - retry: *r
                """)
            with self.assertRaises(F.FlowSpecError) as e:
                F.flow_load(p)
            self.assertIn('nesting too deep or cyclic', str(e.exception))


class Expressions(unittest.TestCase):
    def test_literals_need_no_variable(self):
        env = M.Env({}, process={})
        self.assertEqual([M.evaluate(x, env) for x in ('true', 'false', 'null', ' true ')], [True, False, None, True])
        self.assertIs(M.substitute('${true}', env), True)

    def test_bad_calls_are_expr_errors(self):
        env = M.Env({}, process={})
        for expr in ('"x".includes()', '"x".startsWith()', '"x".replace()', '"a".slice("q")'):
            with self.subTest(expr=expr):
                try:
                    M.evaluate(expr, env)
                except M.ExprError:
                    pass
                else:
                    if expr != '"a".slice("q")':
                        self.fail('%s did not raise ExprError' % expr)

    def test_bad_expression_fails_its_step_only(self):
        with tempfile.TemporaryDirectory() as d:
            p = write(d, 'expr.yaml', 'appId: x\n---\n- assertTrue: ${"x".includes()}\n- assertTrue: true\n')
            patch = mock.patch.object(F, 'read_session', lambda: {'app': {'bundle_id': 'x'}})   # restores the real one
            patch.start()
            self.addCleanup(patch.stop)
            r = run(p)
            self.assertEqual(r.rows[0]['status'], 'failed')
            self.assertIn('includes() needs 1 argument', r.rows[0]['error'])


if __name__ == '__main__':
    unittest.main()
