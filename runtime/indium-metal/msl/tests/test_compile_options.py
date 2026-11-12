import importlib.util,os,subprocess,tempfile,unittest
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
@unittest.skipUnless(os.environ.get('FLMSL_PLUGIN') and os.environ.get('FL_METAL_IRTIME'),'needs built plugin, Iridium checker and spirv-val')
class CompileOptionsTests(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.root=Path(self.tmp.name)
  spec=importlib.util.spec_from_file_location('compiler',ROOT/'flmslc.py');self.m=importlib.util.module_from_spec(spec);spec.loader.exec_module(self.m)
 def check_library(self,data):
  lib=self.root/'out.metallib';lib.write_bytes(data);spv=self.root/'out.spv'
  r=subprocess.run([os.environ['FL_METAL_IRTIME'],str(lib)],env={**os.environ,'IRTIME_OUT':str(spv)},capture_output=True,text=True)
  self.assertEqual(r.returncode,0,r.stderr);self.assertIn('functions=1',r.stdout)
  r=subprocess.run(['spirv-val','--target-env','vulkan1.3',str(spv)],capture_output=True,text=True);self.assertEqual(r.returncode,0,r.stderr)
 def test_user_include_order_language_and_single_diagnostics_output(self):
  source=self.root/'source';source.mkdir();user=self.root/'user';user.mkdir()
  (source/'choice.h').write_text('#define CHOICE 1\n');(user/'choice.h').write_text('#define CHOICE 2\n')
  shader=source/'shader.metal';shader.write_text((ROOT/'tests/options/include-and-version.metal').read_text())
  dia=self.root/'user.dia';opts=self.m.CompileOptions(source_path=str(shader),preprocessor_flags=['-I',str(user)],language_version='240',warnings=['-Wall','-Wextra','-Werror'],diagnostics=str(dia),line_markers=True)
  data,timing,entries=self.m.compile_msl(shader.read_text(),options=opts);self.check_library(data);self.assertEqual(len(entries),1);self.assertGreater(dia.stat().st_size,0)
 def test_warning_error_is_owned_by_user_source(self):
  shader=self.root/'shader.metal';shader.write_text((ROOT/'tests/options/unused-position.metal').read_text())
  opts=self.m.CompileOptions(source_path=str(shader),warnings=['-Werror','-Wunused-parameter'],line_markers=True)
  with self.assertRaises(self.m.CompileError) as caught:self.m.compile_msl(shader.read_text(),options=opts)
  self.assertIn('unused parameter',str(caught.exception));self.assertIn(str(shader)+':3:',str(caught.exception))
 def test_preprocessing_error_publishes_diagnostics(self):
  shader=self.root/'bad.metal';shader.write_text((ROOT/'tests/options/preprocessor-error.metal').read_text());dia=self.root/'error.dia'
  opts=self.m.CompileOptions(source_path=str(shader),diagnostics=str(dia),line_markers=True)
  with self.assertRaises(self.m.CompileError) as caught:self.m.compile_msl(shader.read_text(),options=opts)
  self.assertIn('option_test_message',str(caught.exception));self.assertGreater(dia.stat().st_size,0)
