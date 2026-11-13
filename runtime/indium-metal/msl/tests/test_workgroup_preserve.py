"""A source-valid address view must remain valid LLVM when Iridium cannot handle it."""
import importlib.util, os, subprocess, tempfile, unittest
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
spec=importlib.util.spec_from_file_location("preserve_compiler",ROOT/"flmslc.py");m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)
class PreserveWorkgroup(unittest.TestCase):
 def test_unrepresentable_logical_view_preserves_the_original_llvm(self):
  with tempfile.TemporaryDirectory() as td:
   d=Path(td)
   source=(ROOT/"tests/iridium-repros/scratch-vector-store.metal").read_text()
   data,_,entries=m.compile_msl(source,keep=str(d/"compile"))
   self.assertEqual(entries,[("kernel","scratchVectorStore")]);self.assertTrue(data.startswith(b"MTLB"))
   result=subprocess.run(["opt-19","-mtriple=aarch64-unknown-linux-gnu","-passes=verify","-disable-output",str(d/"compile/out.air")],capture_output=True,text=True,timeout=30)
   self.assertEqual(result.returncode,0,result.stderr)
