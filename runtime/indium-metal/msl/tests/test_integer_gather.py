from texture_test_support import *
@unittest.skipUnless(os.environ.get('FLMSL_PLUGIN') and shutil.which('opt-19'),'requires LLVM 19 plugin and opt-19')
class IntegerGather(unittest.TestCase):
 def compiler(self):
  sp=importlib.util.spec_from_file_location('texture_compiler',ROOT/'flmslc.py');m=importlib.util.module_from_spec(sp);sp.loader.exec_module(m);return m
 def test_integer_gather_signed_unsigned_channels_and_offsets_by_number(self):
  m=self.compiler()
  for ty in ('int','uint'):
   for channel in range(4):
    for offset in (False,True):
     with self.subTest(type=ty,channel=channel,offset=offset),tempfile.TemporaryDirectory() as td:
      p=Path(td);x,y=(1,-1) if offset else (0,0)
      source=(ROOT/'tests/iridium-repros/integer-gather.metal').read_text().replace('uint4',ty+'4').replace('texture2d<uint>','texture2d<'+ty+'>').replace('int2(1,-1)',f'int2({x},{y})').replace('component::z','component::'+'xyzw'[channel])
      m.compile_msl(source,keep=str(p/'compile'));ir=(p/'compile/air.ll').read_text();self.assertIn('texture2d<'+ty+', sample>',ir)
      args=[('ptr addrspace(1)','image'),('ptr addrspace(2)','sampler'),('<2 x float>','coord'),('i1','norm'),('<2 x i32>','offset'),('i32','channel'),('i32','flags')]
      checks=[('coord','float',0,'0.25'),('coord','float',1,'0.5'),('norm','i1',None,'true'),('offset','i32',0,str(x)),('offset','i32',1,str(y)),('channel','i32',None,str(channel)),('flags','i32',None,str(channel))]
      value=(-37-channel) if ty=='int' else 4000000001+channel
      ir=re.sub(r'^target triple = .*$', 'target triple = "spir64-unknown-unknown"',ir,flags=re.M)
      ir,n=re.subn(r'^declare[^\n]*@air\.gather_texture_2d\.v4i32[^\n]*$',lambda _:mock('air.gather_texture_2d.v4i32','<4 x i32>',args,checks,value),ir,flags=re.M);self.assertEqual(n,1)
      ir+='\n@image=internal addrspace(1) global i8 0\ndefine i32 @gather_probe(){ %v=call <4 x i32> @integerGather(ptr addrspace(1) @image,ptr addrspace(2) null)\n %r=extractelement <4 x i32> %v,i32 0\n ret i32 %r\n}\n';(p/'probe.ll').write_text(ir)
      r=subprocess.run(['opt-19','-S','-passes=default<O2>',str(p/'probe.ll'),'-o','-'],capture_output=True,text=True);self.assertEqual(r.returncode,0,r.stderr);expected=value if value<1<<31 else value-(1<<32);self.assertRegex(r.stdout,r'define (?:noundef )?i32 @gather_probe\(\)[^{]*\{[^}]*ret i32 '+str(expected))
