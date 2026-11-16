"""Own reductions: resource copies must preserve logical descriptor provenance."""
from texture_test_support import *

SOURCES = {
 'record': '''struct Pair { texture2d<float> image; sampler state; };
 __attribute__((noinline)) float4 helper(Pair p) { return p.image.sample(p.state,float2(0.25,0.5)); }
 __attribute__((noinline)) float4 relay(thread Pair& p) {return helper(p);}
 __attribute__((noinline)) fragment float4 probe(texture2d<float> image [[texture(0)]],sampler state [[sampler(0)]]) {Pair p{image,state};return relay(p);}''',
 'compare': '''__attribute__((noinline)) float helper(depthcube<float> image,sampler state) {return image.sample_compare(state,float3(0.25,0.5,0.75),0.5);}
 fragment float probe(depthcube<float> image [[texture(0)]],sampler state [[sampler(0)]]) {return helper(image,state);}''',
 'nested': '''struct Pair { texture2d<float> image; sampler state; }; struct Outer { Pair pair; float gain; };
 __attribute__((noinline)) float4 helper(Outer p) {return p.pair.image.sample(p.pair.state,float2(0.25,0.5))*p.gain;}
 fragment float4 probe(texture2d<float> image [[texture(0)]],sampler state [[sampler(0)]]) {return helper(Outer{Pair{image,state},2.0});}''',
 'skia_shape': '''struct TextureAndSampler { texture2d<float> texture; sampler sampler_state; };
 __attribute__((noinline)) float4 helper(TextureAndSampler pair) {return pair.texture.sample(pair.sampler_state,float2(0.25,0.5),level(0));}
 vertex float4 probe(texture2d<float> image [[texture(0)]],sampler state [[sampler(0)]]) [[position]] {return helper(TextureAndSampler{image,state});}''',
 'runtime': '''fragment float4 probe(texture2d<float> image [[texture(0)]],sampler state [[sampler(0)]]) {return image.sample(state,float2(0.25,0.5));}''',
 'constant': '''fragment float4 probe(texture2d<float> image [[texture(0)]]) {constexpr sampler state(filter::linear);return image.sample(state,float2(0.25,0.5));}''',
 'constant_helper': '''__attribute__((noinline)) float4 helper(texture2d<float> image,sampler state) {return image.sample(state,float2(0.25,0.5));}
 fragment float4 probe(texture2d<float> image [[texture(0)]]) {constexpr sampler state(filter::linear);return helper(image,state);}''',
}

@unittest.skipUnless(os.environ.get('FLMSL_PLUGIN') and shutil.which('opt-19'),'requires LLVM 19 plugin and opt-19')
class ResourceHandles(unittest.TestCase):
 def compiler(self):
  spec=importlib.util.spec_from_file_location('handles_compiler',ROOT/'flmslc.py');m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m);return m
 def test_resource_paths_stay_pointers_after_helper_copy_and_inline(self):
  for name,body in SOURCES.items():
   with self.subTest(shape=name),tempfile.TemporaryDirectory() as td:
    self.compiler().compile_msl('#include <metal_stdlib>\nusing namespace metal;\n'+body,keep=td)
    ir=(Path(td)/'air.ll').read_text()
    self.assertNotIn('ptrtoint',ir)
    calls=[x for x in ir.splitlines() if 'call ' in x and '@air.sample' in x]
    self.assertEqual(len(calls),1)
    self.assertRegex(calls[0],r'\(ptr addrspace\(1\) (?:[^,%]* )?%a0, ptr addrspace\(2\) ')
    if name.startswith('constant'):
     # Retain the released scalar encoding until a sealed runtime supports
     # both it and Apple's array initializer. There is no dynamic state here.
     self.assertIn('inttoptr (i64 34901797600496201 to ptr addrspace(2))',calls[0])
    else:
     self.assertNotIn('inttoptr',ir)
     self.assertRegex(calls[0],r'ptr addrspace\(2\) [^,()%]*%a1')
     self.assertNotIn('icmp eq ptr addrspace(2)',ir)
 def test_sampling_through_copies_preserves_numeric_result(self):
  # A deterministic sampling oracle checks descriptor identity and coordinates,
  # then returns (5,6,7,8). This exercises actual optimized helper IR, not GPU
  # filtering. The nested copy also has an ordinary numeric member (gain=2).
  args=[('ptr addrspace(1)','image'),('ptr addrspace(2)','state'),('<2 x float>','coord'),('i1','offset_present'),('<2 x i32>','offset'),('i1','is_level'),('float','lod'),('float','min_lod'),('i32','flags')]
  for name,body in SOURCES.items():
   if name=='compare': continue
   with self.subTest(shape=name),tempfile.TemporaryDirectory() as td:
    p=Path(td);self.compiler().compile_msl('#include <metal_stdlib>\nusing namespace metal;\n'+body,keep=td)
    ir=(p/'air.ll').read_text();symbol='air.sample_texture_2d.v4f32'
    ir=re.sub(r'^target triple = .*$', 'target triple = "spir64-unknown-unknown"',ir,flags=re.M)
    checks=[('image','ptr addrspace(1)',None,'@image'),('coord','float',0,'0.25'),('coord','float',1,'0.5')]
    if not name.startswith('constant'): checks += [('state','ptr addrspace(2)',None,'@state')]
    oracle=mock(symbol,'<4 x float>',args,checks,5)
    ir=re.sub(r'^declare[^\n]*@'+re.escape(symbol)+r'[^\n]*$',lambda _:oracle,ir,flags=re.M)
    ir+='\n@image=internal addrspace(1) global i8 0\n@state=internal addrspace(2) constant [2 x i64] [i64 0,i64 0]\n'
    ir+='define i32 @numeric_probe(){ %r=call <4 x float> @probe(ptr addrspace(1) @image'+('' if name.startswith('constant') else ',ptr addrspace(2) @state')+')\n %v=extractelement <4 x float> %r,i32 2\n %bits=bitcast float %v to i32\n ret i32 %bits\n}\n'
    (p/'numeric.ll').write_text(ir)
    result=subprocess.run(['opt-19','-S','-passes=default<O2>',str(p/'numeric.ll'),'-o','-'],capture_output=True,text=True)
    self.assertEqual(result.returncode,0,result.stderr)
    expected=14.0 if name=='nested' else 7.0
    bits=struct.unpack('I',struct.pack('f',expected))[0]
    self.assertRegex(result.stdout,r'define (?:noundef )?i32 @numeric_probe\(\)[^{]*\{[^}]*ret i32 '+str(bits))
 def test_released_translator_accepts_noncomparison_descriptor_paths(self):
  checker=os.environ.get('FL_METAL_IRTIME')
  if not checker or not Path(checker).is_file() or not shutil.which('spirv-val'):self.skipTest('requires released Iridium checker and spirv-val')
  for name,body in SOURCES.items():
   if name=='compare':continue # Cube comparison is still refused by this release.
   with self.subTest(shape=name),tempfile.TemporaryDirectory() as td:
    p=Path(td);data,_,entries=self.compiler().compile_msl('#include <metal_stdlib>\nusing namespace metal;\n'+body,keep=td)
    (p/'library.metallib').write_bytes(data)
    result=subprocess.run([checker,str(p/'library.metallib')],env=dict(os.environ,IRTIME_OUT=str(p/'library.spv')),capture_output=True,text=True,timeout=120)
    self.assertEqual(result.returncode,0,result.stdout+result.stderr)
    self.assertRegex(result.stdout,r'functions=1\b');self.assertEqual(len(entries),1)
    result=subprocess.run(['spirv-val','--target-env','vulkan1.3',str(p/'library.spv')],capture_output=True,text=True)
    self.assertEqual(result.returncode,0,result.stderr)
 def test_comparison_helper_uses_runtime_sampler_function_by_value(self):
  from test_depth_comparisons import comparison_mock
  args=[('ptr addrspace(1)','a0'),('ptr addrspace(2)','a1'),('i32','a2'),('<3 x float>','a3'),('float','a4'),('i1','a5'),('float','a6'),('float','a7'),('i32','a8')]
  for code in (2,3):
   for reference in (0.5,0.75):
    with self.subTest(function=code,reference=reference),tempfile.TemporaryDirectory() as td:
     p=Path(td);body=SOURCES['compare'].replace('),0.5);}', '),'+str(reference)+');}')
     self.compiler().compile_msl('#include <metal_stdlib>\nusing namespace metal;\n'+body,keep=td)
     ir=(p/'air.ll').read_text();self.assertNotIn('inttoptr',ir);self.assertNotIn('ptrtoint',ir)
     ir=re.sub(r'^target triple = .*$', 'target triple = "spir64-unknown-unknown"',ir,flags=re.M)
     symbol='air.sample_compare_depth_cube.f32'
     checks=[('a2','i32',None,'1'),('a3','float',0,'0.25'),('a3','float',1,'0.5'),('a3','float',2,'0.75'),('a5','i1',None,'false'),('a6','float',None,'0.0'),('a7','float',None,'0.0'),('a8','i32',None,'0')]
     oracle=comparison_mock(symbol,args,checks,4)
     ir=re.sub(r'^declare[^\n]*@'+re.escape(symbol)+r'[^\n]*$',lambda _:oracle,ir,flags=re.M)
     state=(0x7bff<<40)|0x49|(code<<16)
     ir+='\n@image=internal addrspace(1) global i8 0\ndefine i32 @numeric_probe(){ %v=call float @probe(ptr addrspace(1) @image,ptr addrspace(2) inttoptr(i64 '+str(state)+' to ptr addrspace(2)))\n %bits=bitcast float %v to i32\n ret i32 %bits\n}\n'
     (p/'numeric.ll').write_text(ir)
     result=subprocess.run(['opt-19','-S','-passes=default<O2>',str(p/'numeric.ll'),'-o','-'],capture_output=True,text=True)
     self.assertEqual(result.returncode,0,result.stderr)
     expected=1065353216 if ((reference<=0.625) if code==2 else (reference>0.625)) else 0
     self.assertRegex(result.stdout,r'define (?:noundef )?i32 @numeric_probe\(\)[^{]*\{[^}]*ret i32 '+str(expected))

if __name__=='__main__':unittest.main()
