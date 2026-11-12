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
 def test_host_warning_policy_keeps_source_warnings_out_of_error_set(self):
  shader=self.root/'shader.metal';shader.write_text((ROOT/'tests/options/unused-position.metal').read_text())
  opts=self.m.CompileOptions(source_path=str(shader),warnings=['-Werror','-Wunused-parameter'],line_markers=True,source_warning_errors=False)
  data,_,_=self.m.compile_msl(shader.read_text(),options=opts);self.check_library(data)
  shader.write_text('#warning preprocessing_marker\n'+shader.read_text())
  with self.assertRaises(self.m.CompileError):self.m.compile_msl(shader.read_text(),options=opts)
 def test_serialized_diagnostics_keep_preprocessing_warnings(self):
  shader=self.root/'warning.metal';shader.write_text('#warning preprocessing_marker\n'+(ROOT/'tests/options/unused-position.metal').read_text());dia=self.root/'combined.dia'
  opts=self.m.CompileOptions(source_path=str(shader),warnings=['-Wunused-parameter'],diagnostics=str(dia),line_markers=True)
  data,_,_=self.m.compile_msl(shader.read_text(),options=opts);self.check_library(data)
  dumped=subprocess.check_output(['llvm-bcanalyzer-19','-dump',str(dia)],text=True)
  self.assertIn('preprocessing_marker',dumped);self.assertIn('unused parameter',dumped)
  from serialized_diagnostics import read
  rows=read(dia);self.assertEqual(len(rows),2);self.assertEqual(rows[0]['line'],1);self.assertEqual(rows[0]['file'],str(shader));self.assertIn('unused parameter',rows[1]['message'])
 def test_serialized_diagnostics_keep_preprocessing_before_source_error(self):
  shader=self.root/'error.metal';shader.write_text('#warning preprocessing_marker\n#include <metal_stdlib>\nusing namespace metal; fragment float4 bad(){return not_declared;}\n');dia=self.root/'combined.dia'
  opts=self.m.CompileOptions(source_path=str(shader),diagnostics=str(dia),line_markers=True)
  with self.assertRaises(self.m.CompileError):self.m.compile_msl(shader.read_text(),options=opts)
  dumped=subprocess.check_output(['llvm-bcanalyzer-19','-dump',str(dia)],text=True)
  self.assertIn('preprocessing_marker',dumped);self.assertIn('not_declared',dumped)
  from serialized_diagnostics import read
  rows=read(dia);self.assertEqual([r['severity'] for r in rows],[2,3]);self.assertEqual([r['file'] for r in rows],[str(shader)]*2)
