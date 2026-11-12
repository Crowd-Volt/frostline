import importlib.util,os,subprocess,tempfile,unittest
from pathlib import Path
root=Path(__file__).resolve().parents[1]
spec=importlib.util.spec_from_file_location('declarator_compiler',root/'flmslc.py');m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)
class Declarators(unittest.TestCase):
 def validate(self,source):
  with tempfile.TemporaryDirectory() as td:
   path=Path(td);lib,_,_=m.compile_msl(source,keep=td);(path/'out.metallib').write_bytes(lib)
   r=subprocess.run([os.environ['FL_METAL_IRTIME'],str(path/'out.metallib')],env=dict(os.environ,IRTIME_OUT=str(path/'out.spv')),capture_output=True,text=True,timeout=60)
   self.assertEqual(r.returncode,0,r.stderr);self.assertIn('functions=1',r.stdout)
   r=subprocess.run(['spirv-val','--target-env','vulkan1.3',str(path/'out.spv')],capture_output=True,text=True);self.assertEqual(r.returncode,0,r.stderr)
   return (path/'air.ll').read_text()
 def test_later_initializers_and_qualifiers(self):
  source=(root/'tests/declarator-initializers.metal').read_text()
  fields=m.find_structs(source)['Initialized'];self.assertEqual(len(fields),8)
  self.assertIn('const',fields[3]['quals'])
  ir=self.validate(source)
  for offset,name in enumerate('abcdefgh'):
   self.assertIn(f'i32 {offset*4}, i32 4, i32 0, !"float", !"{name}"',ir)
 def test_later_half_array_is_not_a_scalar_read(self):
  source='#include <metal_stdlib>\nusing namespace metal;\nstruct Halves { half a, b[2]; };\nfragment float4 halfArray(constant Halves &p [[buffer(0)]]) {return float4(float(p.a),float(p.b[0]),float(p.b[1]),1.0);}\n'
  fields=m.find_structs(source)['Halves'];self.assertEqual(fields[1]['name'],'b');self.assertEqual(fields[1]['array'],'[2]')
  rewritten=m.half_storage('struct Halves { half a, b[2]; }; float read(Halves p) {return p.b[2];}',m.find_structs(source))
  self.assertNotIn('b[2].__f()',rewritten)
  ir=self.validate(source);self.assertIn('i32 2, i32 2, i32 2, !"half", !"b"',ir)

 def test_first_declarator_member_initializers(self):
  for fixture,names in [('single',['a']),('list',['a','b']),('vector',['v','w'])]:
   with self.subTest(fixture=fixture):
    source=(root/('tests/first-declarator-'+fixture+'.metal')).read_text()
    self.assertEqual([f['name'] for f in m.find_structs(source)['First']],names)
    ir=self.validate(source)
    for name in names:self.assertIn('!"'+name+'"',ir)
