import importlib.util,os,subprocess,tempfile,unittest
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
spec=importlib.util.spec_from_file_location("array_compiler",ROOT/"flmslc.py");m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)
class ArrayAccess(unittest.TestCase):
 def test_spatial_coordinates_and_layer_translate_separately(self):
  with tempfile.TemporaryDirectory() as td:
   d=Path(td);data,_,_=m.compile_msl((ROOT/"tests/texture-array-read-write.metal").read_text(),keep=str(d/"compile"));(d/"out.metallib").write_bytes(data)
   ir=(d/"compile/air.ll").read_text()
   self.assertIn("air.read_texture_2d_array.v4f32",ir);self.assertIn("air.write_texture_2d_array.v4f32",ir)
   result=subprocess.run([os.environ["FL_METAL_IRTIME"],str(d/"out.metallib")],env=dict(os.environ,IRTIME_OUT=str(d/"out.spv")),capture_output=True,text=True,timeout=30)
   self.assertIn("functions=1",result.stdout,result.stderr)
   result=subprocess.run(["spirv-val","--target-env","vulkan1.3",str(d/"out.spv")],capture_output=True,text=True,timeout=30);self.assertEqual(result.returncode,0,result.stderr)
 def test_readonly_write_fails_in_the_compiler(self):
  source="#include <metal_stdlib>\nusing namespace metal;\nkernel void invalid(texture2d_array<float,access::read> t [[texture(0)]]){t.write(float4(1),uint2(0),0);}"
  with self.assertRaisesRegex(m.CompileError,"write requires write/read_write access"): m.compile_msl(source)
 def test_writeonly_read_fails_in_the_compiler(self):
  source="#include <metal_stdlib>\nusing namespace metal;\nkernel void invalid(texture2d_array<float,access::write> t [[texture(0)]],device float4*out [[buffer(0)]]){out[0]=t.read(uint2(0),0);}"
  with self.assertRaisesRegex(m.CompileError,"read requires sample/read/read_write access"): m.compile_msl(source)
