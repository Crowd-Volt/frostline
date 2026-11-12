import importlib.util,os,subprocess,tempfile,unittest
from pathlib import Path
root=Path(__file__).resolve().parents[1]
spec=importlib.util.spec_from_file_location('flmslc',root/'flmslc.py');m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)
class TextureWrite(unittest.TestCase):
 @classmethod
 def setUpClass(cls):
  cls.work=tempfile.TemporaryDirectory();cls.addClassCleanup(cls.work.cleanup);cls.path=Path(cls.work.name)
  source=(root/'tests/texture-write.metal').read_text()+'\n'+(root/'tests/texture-write-kernels.metal').read_text()
  cls.library,_,_=m.compile_msl(source,keep=str(cls.path/'compile'))
  cls.lib=cls.path/'write.metallib';cls.lib.write_bytes(cls.library)
  cls.ir=(cls.path/'compile/air.ll').read_text()
  cls.check=subprocess.run([os.environ['FL_METAL_IRTIME'],str(cls.lib)],env=dict(os.environ,IRTIME_OUT=str(cls.path/'write.spv')),capture_output=True,text=True)
  if 'functions=0' in cls.check.stdout and 'texture writes are unsupported' not in cls.check.stderr:
   raise AssertionError('unexpected translator failure: '+cls.check.stderr)
 def test_compile_and_air_call(self):
  self.assertIn('air.write_texture_2d.v4f32',self.ir)
  self.assertIn('<2 x i32>',self.ir)
 def test_texture_argument_access_metadata(self):
  self.assertRegex(self.ir,r'!"air.texture",[^\n]*!"air.write"')
  self.assertRegex(self.ir,r'!"air.texture",[^\n]*!"air.read_write"')
 def test_readonly_write_is_rejected(self):
  source=(root/'tests/texture-write.metal').read_text().replace('access::write','access::read')
  with self.assertRaisesRegex(m.CompileError,'write requires write/read_write access'):m.compile_msl(source)
 def test_texture_writes_translate_and_validate(self):
  self.assertIn('functions=5',self.check.stdout,self.check.stderr)
  r=subprocess.run(['spirv-val','--target-env','vulkan1.3',str(self.path/'write.spv')],capture_output=True,text=True)
  self.assertEqual(r.returncode,0,r.stderr)
if __name__=='__main__':unittest.main()
