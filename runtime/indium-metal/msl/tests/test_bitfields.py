import importlib.util,os,subprocess,tempfile,unittest
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
spec=importlib.util.spec_from_file_location("bit_compiler",ROOT/"flmslc.py");m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)
class Bitfields(unittest.TestCase):
 def test_bitfields_translate_with_signed_extension(self):
  with tempfile.TemporaryDirectory() as td:
   d=Path(td);data,_,_=m.compile_msl((ROOT/"tests/bitfields.metal").read_text(),keep=str(d/"compile"));(d/"out.metallib").write_bytes(data)
   result=subprocess.run([os.environ["FL_METAL_IRTIME"],str(d/"out.metallib")],env=dict(os.environ,IRTIME_OUT=str(d/"out.spv")),capture_output=True,text=True,timeout=30)
   self.assertIn("functions=1",result.stdout,result.stderr)
   result=subprocess.run(["spirv-val","--target-env","vulkan1.3",str(d/"out.spv")],capture_output=True,text=True,timeout=30);self.assertEqual(result.returncode,0,result.stderr)
 def test_bitfield_values(self):
  with tempfile.TemporaryDirectory() as td:
   binary=Path(td)/"values"
   result=subprocess.run(["clang++-19","-std=c++20","-O2",str(ROOT/"tests/bitfield-values.cpp"),"-o",str(binary)],capture_output=True,text=True,timeout=30);self.assertEqual(result.returncode,0,result.stderr)
   result=subprocess.run([str(binary)],capture_output=True,text=True,timeout=30);self.assertEqual(result.returncode,0,result.stderr)
