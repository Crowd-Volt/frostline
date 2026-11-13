import importlib.util,os,subprocess,tempfile,unittest
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
spec=importlib.util.spec_from_file_location("offset_compiler",ROOT/"flmslc.py");m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)
class ConstantOffsets(unittest.TestCase):
 def check_shader(self, fixture, volatile=False):
  source=(ROOT/"tests"/fixture).read_text()
  if volatile: source=source.replace("threadgroup Pair&","threadgroup volatile Pair&")
  with tempfile.TemporaryDirectory() as td:
   d=Path(td);data,_,_=m.compile_msl(source,keep=str(d/"compile"));(d/"out.metallib").write_bytes(data)
   result=subprocess.run([os.environ["FL_METAL_IRTIME"],str(d/"out.metallib")],env=dict(os.environ,IRTIME_OUT=str(d/"out.spv")),capture_output=True,text=True,timeout=30)
   self.assertRegex(result.stdout,r"\bfunctions=1\b",result.stderr)
   result=subprocess.run(["spirv-val","--target-env","vulkan1.3",str(d/"out.spv")],capture_output=True,text=True,timeout=30);self.assertEqual(result.returncode,0,result.stderr)
   if not volatile and fixture=="workgroup-constant-offset.metal":
    # This source has one output, the known sum 1+2, folded by the compiler.
    self.assertIn("3.000000e+00",(d/"compile/air.ll").read_text())
 def test_original_pair_result_is_three(self): self.check_shader("workgroup-constant-offset.metal")
 def test_nonzero_pair_field_offset(self): self.check_shader("workgroup-constant-offset.metal",volatile=True)
 def test_nonzero_array_of_struct_field_offset(self): self.check_shader("workgroup-array-offset.metal")
