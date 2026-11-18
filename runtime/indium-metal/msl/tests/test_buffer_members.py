import importlib.util,os,re,subprocess,tempfile,unittest
from pathlib import Path
root=Path(__file__).resolve().parents[1]
spec=importlib.util.spec_from_file_location('flmslc',root/'flmslc.py');m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)
class BufferMembers(unittest.TestCase):
 def test_named_buffer_layout_and_translation(self):
  with tempfile.TemporaryDirectory() as td:
   work=Path(td);lib,_,_=m.compile_msl((root/'tests/buffer-members.metal').read_text(),keep=td)
   ir=(work/'air.ll').read_text();self.assertIn('air.struct_type_info',ir)
   self.assertRegex(ir,r'i32 0, i32 4, i32 0, !"float", !"threshold"')
   self.assertRegex(ir,r'i32 4, i32 4, i32 0, !"float", !"quantizationLevels"')
   self.assertRegex(ir,r'i32 8, i32 4, i32 3, !"float", !"weights"')
   self.assertRegex(ir,r'i32 32, i32 16, i32 0, !"float4", !"tint"')
   self.assertRegex(ir,r'i32 48, i32 12, i32 0, !"packed_float3", !"tight"')
   self.assertRegex(ir,r'i32 60, i32 4, i32 0, !"float", !"tail"')
   self.assertRegex(ir,r'i32 64, i32 16, i32 0, !"Nested", !"nested"')
   self.assertRegex(ir,r'i32 0, i32 4, i32 0, !"float", !"gain"')
   path=work/'out.metallib';path.write_bytes(lib);spv=work/'out.spv'
   r=subprocess.run([os.environ['FL_METAL_IRTIME'],str(path)],env=dict(os.environ,IRTIME_OUT=str(spv)),capture_output=True,text=True,timeout=60)
   self.assertEqual(r.returncode,0,r.stderr);self.assertIn('functions=1',r.stdout,r.stderr)
   r=subprocess.run(['spirv-val','--target-env','vulkan1.3',str(spv)],capture_output=True,text=True,timeout=30);self.assertEqual(r.returncode,0,r.stderr)
 def test_arrays_matrices_multiple_declarators_and_physical_precision(self):
  cases=[('shapes', '''#include <metal_stdlib>
using namespace metal;
struct Shapes { float4x4 matrix; array<float4, 2> colors; float a, b[2]; };
fragment float4 shapes(constant Shapes &p [[buffer(0)]]) { return p.colors[0] + float4(p.matrix[0].x + p.a + p.b[1]); }
''',[(0,64,0,'float4x4','matrix'),(64,16,2,'float4','colors'),(96,4,0,'float','a'),(100,4,2,'float','b')]),
 ('precision','''#include <metal_stdlib>
using namespace metal;
struct Precision { half value; short small; float2 uv; float3 normal; };
fragment float4 precision(constant Precision &p [[buffer(0)]]) { return float4(p.value, float(p.small), p.uv.x, p.normal.x); }
''',[(0,2,0,'half','value'),(2,2,0,'short','small'),(8,8,0,'float2','uv'),(16,16,0,'float3','normal')])]
  for name,source,expected in cases:
   with self.subTest(name=name),tempfile.TemporaryDirectory() as td:
    work=Path(td);lib,_,_=m.compile_msl(source,keep=td);ir=(work/'air.ll').read_text()
    for offset,size,count,ty,member in expected:self.assertIn(f'i32 {offset}, i32 {size}, i32 {count}, !"{ty}", !"{member}"',ir)
    path=work/'out.metallib';path.write_bytes(lib);spv=work/'out.spv'
    r=subprocess.run([os.environ['FL_METAL_IRTIME'],str(path)],env=dict(os.environ,IRTIME_OUT=str(spv)),capture_output=True,text=True,timeout=60)
    self.assertEqual(r.returncode,0,r.stderr);self.assertIn('functions=1',r.stdout,r.stderr)
    r=subprocess.run(['spirv-val','--target-env','vulkan1.3',str(spv)],capture_output=True,text=True,timeout=30);self.assertEqual(r.returncode,0,r.stderr)
 def test_unsized_trailing_array(self):
  source='#include <metal_stdlib>\nusing namespace metal;\nstruct Buf { uint count; float data[]; };\nfragment float4 trailingArray(constant Buf &p [[buffer(0)]]) {return float4(float(p.count));}\n'
  with tempfile.TemporaryDirectory() as td:
   work=Path(td);lib,_,_=m.compile_msl(source,keep=td);ir=(work/'air.ll').read_text()
   self.assertIn('i32 4, i32 4, i32 0, !"float", !"data"',ir)
   path=work/'out.metallib';path.write_bytes(lib);spv=work/'out.spv'
   r=subprocess.run([os.environ['FL_METAL_IRTIME'],str(path)],env=dict(os.environ,IRTIME_OUT=str(spv)),capture_output=True,text=True,timeout=60)
   self.assertEqual(r.returncode,0,r.stderr);self.assertIn('functions=1',r.stdout,r.stderr)
   r=subprocess.run(['spirv-val','--target-env','vulkan1.3',str(spv)],capture_output=True,text=True);self.assertEqual(r.returncode,0,r.stderr)
