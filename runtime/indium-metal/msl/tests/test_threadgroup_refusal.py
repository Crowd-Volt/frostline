import importlib.util,unittest
from pathlib import Path
root=Path(__file__).resolve().parents[1]
spec=importlib.util.spec_from_file_location('refusal_driver',root/'flmslc.py');m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)
class ThreadgroupRefusal(unittest.TestCase):
 def test_no_guessed_threadgroup_abi(self):
  with self.assertRaisesRegex(m.UnsupportedThreadgroupMemory,'allocation extent.*scratch.*sharedScratch') as caught:
   m.compile_msl("#include <metal_stdlib>\nusing namespace metal;\nkernel void sharedScratch(device float*out [[buffer(0)]],threadgroup float scratch[4]){out[0]=scratch[0];}")
  self.assertEqual(caught.exception.functions,['sharedScratch'])
