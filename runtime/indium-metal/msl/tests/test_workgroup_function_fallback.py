import importlib.util,os,subprocess,tempfile,unittest
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
spec=importlib.util.spec_from_file_location("function_compiler",ROOT/"flmslc.py");m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)
class FunctionFallback(unittest.TestCase):
 def test_one_unsupported_view_does_not_drop_the_simple_function(self):
  with tempfile.TemporaryDirectory() as td:
   d=Path(td);data,_,entries=m.compile_msl((ROOT/"tests/iridium-repros/workgroup-mixed-views.metal").read_text(),keep=str(d/"compile"));(d/"out.metallib").write_bytes(data)
   self.assertEqual(entries,[("kernel","needsOriginal"),("kernel","simple")])
   result=subprocess.run([os.environ["FL_METAL_IRTIME"],str(d/"out.metallib")],env=dict(os.environ,IRTIME_OUT=str(d/"out.spv")),capture_output=True,text=True,timeout=30)
   self.assertRegex(result.stdout,r"\bfunctions=1\b",result.stderr)
   self.assertIn("leaving out needsOriginal",result.stderr);self.assertNotIn("leaving out simple",result.stderr)
   result=subprocess.run(["spirv-val","--target-env","vulkan1.3",str(d/"out.spv")],capture_output=True,text=True,timeout=30);self.assertEqual(result.returncode,0,result.stderr)
