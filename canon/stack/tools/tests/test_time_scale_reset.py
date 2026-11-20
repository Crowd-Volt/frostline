import ast
import os
from pathlib import Path
import unittest
from unittest.mock import patch
from _names import RUNNER_PY

SOURCE = Path(__file__).resolve().parents[4] / RUNNER_PY


class TimeScaleReset(unittest.TestCase):
    def test_previous_device_epochs_cannot_leak_into_plain_up(self):
        tree = ast.parse(SOURCE.read_text())
        node = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == 'reset_device_time_env')
        ctx = {'os': os}
        exec(compile(ast.Module(body=[node], type_ignores=[]), str(SOURCE), 'exec'), ctx)
        keys = ('FROSTLINE_TIME_SCALE', 'FROSTLINE_TIME_EPOCH_NS', 'FROSTLINE_TIME_EPOCH_REAL_NS')
        stale = dict(zip(keys, ('20', '12345', '67890')))
        with patch.dict(os.environ, stale):
            env = dict(stale, UNRELATED='preserved')
            ctx['reset_device_time_env'](env)
            for key in keys:
                self.assertEqual(env[key], '')
                self.assertEqual(os.environ[key], '')
            self.assertEqual(env['UNRELATED'], 'preserved')
            # The later time-scale branch replaces the cleared values for an explicit new scale.
            fresh = dict(zip(keys, ('4', '24680', '13579')))
            env.update(fresh)
            os.environ.update(fresh)
            self.assertEqual(env['FROSTLINE_TIME_SCALE'], '4')
