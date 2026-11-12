import importlib.util,unittest
from pathlib import Path
root=Path(__file__).resolve().parents[1]
spec=importlib.util.spec_from_file_location('refusal_driver',root/'flmslc.py');m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)
class ThreadgroupRefusal(unittest.TestCase):
 def test_no_guessed_threadgroup_abi(self):
  with self.assertRaisesRegex(m.UnsupportedThreadgroupMemory,'threadgroup memory parameters are not supported yet: sharedScratch') as caught:
   m.compile_msl((root/'tests/repros/threadgroup-memory.metal').read_text())
  self.assertEqual(caught.exception.functions,['sharedScratch'])
