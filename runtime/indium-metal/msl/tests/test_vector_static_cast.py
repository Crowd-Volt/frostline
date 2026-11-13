import importlib.util, os, subprocess, tempfile, unittest
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
spec=importlib.util.spec_from_file_location("cast_compiler",ROOT/"flmslc.py");m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)
class VectorCast(unittest.TestCase):
 def test_numeric_vector_static_cast_is_componentwise(self):
  with tempfile.TemporaryDirectory() as td:
   d=Path(td);data,_,_=m.compile_msl((ROOT/"tests/vector-static-cast.metal").read_text(),keep=str(d/"compile"));(d/"out.metallib").write_bytes(data)
   ir=(d/"compile/air.ll").read_text()
   self.assertIn("uitofp <4 x i32>",ir)
   self.assertIn("1.150000e+02",ir)
   result=subprocess.run([os.environ["FL_METAL_IRTIME"],str(d/"out.metallib")],env=dict(os.environ,IRTIME_OUT=str(d/"out.spv")),capture_output=True,text=True,timeout=30)
   self.assertIn("functions=1",result.stdout,result.stderr)
   result=subprocess.run(["spirv-val","--target-env","vulkan1.3",str(d/"out.spv")],capture_output=True,text=True,timeout=30);self.assertEqual(result.returncode,0,result.stderr)
