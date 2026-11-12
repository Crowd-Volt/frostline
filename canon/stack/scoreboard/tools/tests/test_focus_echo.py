"""L4-0165: a focus step must not retype an uncertain echo delivery."""
import ast
import time
import unittest
from pathlib import Path
from unittest.mock import Mock

class FocusEcho(unittest.TestCase):
    def test_uncertain_echo_is_not_replayed(self):
        path = Path(__file__).resolve().parents[2]/'run.py'
        fn = next(n for n in ast.parse(path.read_text()).body if isinstance(n, ast.FunctionDef) and n.name == 'run_step')
        clock = Mock(); clock.time.return_value = time.time()
        run = Mock(return_value={'ok': False, 'confirmed_chars': 0})
        ns = {'time':clock, 'fl':Mock(return_value={'ok':True}), '_run_step':run}
        exec(compile(ast.Module(body=[fn],type_ignores=[]), str(path),'exec'),ns)
        result=ns['run_step']('d1', {'type':{'secret':'fixture.key'}, 'focus':'Password'}, Path('/unused'),60)
        self.assertFalse(result['ok'])
        self.assertEqual(run.call_count,1)

if __name__=='__main__':unittest.main()
