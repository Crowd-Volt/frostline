import importlib.util,unittest
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
spec=importlib.util.spec_from_file_location("shape_compiler",ROOT/"flmslc.py");m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)
class NamedRefusals(unittest.TestCase):
 def refused(self,source,name,reason):
  with self.assertRaises(m.UnsupportedThreadgroupMemory) as caught:m.compile_msl("#include <metal_stdlib>\nusing namespace metal;\n"+source)
  self.assertEqual(caught.exception.functions,[name]);self.assertIn(name,str(caught.exception));self.assertIn(reason,str(caught.exception))
 def test_namespace_kernel_refuses_by_entry_name(self):
  self.refused("namespace Data{struct Scratch{float value;};kernel void namespaced(device float*out [[buffer(0)]],threadgroup Scratch&scratch){out[0]=scratch.value;}}","namespaced","namespace")
 def test_namespace_type_with_using_refuses_by_entry_name(self):
  self.refused("namespace Data{struct Scratch{float value;};} using namespace Data;kernel void namespaced(device float*out [[buffer(0)]],threadgroup Scratch&scratch){out[0]=scratch.value;}","namespaced","namespace")
 def test_zero_length_array_refuses_by_entry_name(self):
  self.refused("kernel void zero(device float*out [[buffer(0)]],threadgroup array<float,0>&scratch){out[0]=0;}","zero","zero-length")
 def test_zero_constant_array_refuses_by_entry_name(self):
  self.refused("constexpr uint empty=0;kernel void emptyArray(device float*out [[buffer(0)]],threadgroup array<float,empty>&scratch){out[0]=0;}","emptyArray","unsized")
 def test_mixed_slots_refuse_even_when_numbers_do_not_collide(self):
  self.refused("kernel void slots(threadgroup float&a [[threadgroup(3)]],threadgroup float&b){a=1;b=2;}","slots","mixed explicit and implicit")
 def test_duplicate_explicit_slots_refuse_by_entry_name(self):
  self.refused("kernel void slots(threadgroup float&a [[threadgroup(1)]],threadgroup float&b [[threadgroup(1)]]){a=1;b=2;}","slots","duplicate")
