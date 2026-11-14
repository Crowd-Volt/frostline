"""Own inputs; signature strings from sample-compare-air.md (745bf017...f9a).
Apple typed pointer spelling is normalized to LLVM 19 opaque pointers only.
Values model compare_func on reference vs stored depth, not GPU filtering.
"""
from texture_test_support import *
SIGNATURES={
 'cube_array':'declare { float, i8 } @air.sample_compare_depth_cube_array.f32(%struct._depth_cube_array_t addrspace(1)*, %struct._sampler_t addrspace(2)*, i32, <3 x float>, i32, float, i1, float, float, i32)',
 'cube':'declare { float, i8 } @air.sample_compare_depth_cube.f32(%struct._depth_cube_t addrspace(1)*, %struct._sampler_t addrspace(2)*, i32, <3 x float>, float, i1, float, float, i32)',
 'cube_grad':'declare { float, i8 } @air.sample_compare_depth_cube_grad.f32(%struct._depth_cube_t addrspace(1)*, %struct._sampler_t addrspace(2)*, i32, <3 x float>, float, <3 x float>, <3 x float>, float, i32)',
 '2d_array':'declare { float, i8 } @air.sample_compare_depth_2d_array.f32(%struct._depth_2d_array_t addrspace(1)*, %struct._sampler_t addrspace(2)*, i32, <2 x float>, i32, float, i1, <2 x i32>, i1, float, float, i32)',
 '2d_array_grad':'declare { float, i8 } @air.sample_compare_depth_2d_array_grad.f32(%struct._depth_2d_array_t addrspace(1)*, %struct._sampler_t addrspace(2)*, i32, <2 x float>, i32, float, <2 x float>, <2 x float>, float, i1, <2 x i32>, i32)',
}

def compact(text):return re.sub(r'\s+','',text)
def reference_signature(kind):
 s=SIGNATURES[kind];return re.sub(r'%struct\.\w+ addrspace\((\d+)\)\*',r'ptr addrspace(\1)',s)

def comparison_mock(symbol,args,checks,ref_index):
 # Reuse the forwarding oracle; -1 means one of the measured slots was wrong.
 guard=mock('forwarding_is_correct','float',args,checks,1)
 names=','.join(ty+' %'+name for ty,name in args);passed=names
 body='define { float, i8 } @'+symbol+'('+names+') {\n %forward=call float @forwarding_is_correct('+passed+')\n %good=fcmp oeq float %forward,1.0\n'
 body+=' %state=ptrtoint ptr addrspace(2) %a1 to i64\n %shift=lshr i64 %state,16\n %function=and i64 %shift,15\n %le_code=icmp eq i64 %function,2\n %greater_code=icmp eq i64 %function,3\n'
 body+=f' %le=fcmp ole float %a{ref_index},0.625\n %greater=fcmp ogt float %a{ref_index},0.625\n'
 body+=' %le_result=and i1 %le_code,%le\n %greater_result=and i1 %greater_code,%greater\n %either=or i1 %le_result,%greater_result\n %ok=and i1 %good,%either\n %value=select i1 %ok,float 1.0,float 0.0\n %wrong=fcmp olt float %forward,0.0\n %checked=select i1 %wrong,float -1.0,float %value\n %first=insertvalue { float, i8 } poison,float %checked,0\n %pair=insertvalue { float, i8 } %first,i8 -1,1\n ret { float, i8 } %pair\n}\n'
 return guard+'\n'+body

@unittest.skipUnless(os.environ.get('FLMSL_PLUGIN') and shutil.which('opt-19'),'requires LLVM 19 plugin and opt-19')
class DepthComparisons(unittest.TestCase):
 def compiler(self):
  sp=importlib.util.spec_from_file_location('comparison_compiler',ROOT/'flmslc.py');m=importlib.util.module_from_spec(sp);sp.loader.exec_module(m);return m
 def cases(self):
  for arrayed in (False,True):
   kinds=['plain','level','bias','gradient','gradient_min']+(['offset','level_offset'] if arrayed else ['min'])
   for kind in kinds:yield arrayed,kind
  for kind in ('plain','level'):yield 'cube_array',kind
 def source(self,arrayed,kind,function,ref):
  ty='depthcube_array' if arrayed=='cube_array' else 'depth2d_array' if arrayed else 'depthcube';coord='float2(0.25,0.5)' if arrayed is True else 'float3(0.25,0.5,0.75)';gradient='gradient2d(float2(0.125,0),float2(0,0.25))' if arrayed is True else 'gradientcube(float3(0.125,0,0),float3(0,0.25,0))'
  option={'plain':'','level':',level(2)','bias':',bias(-0.5)','gradient':','+gradient,'gradient_min':','+gradient+',min_lod_clamp(0.25)','min':',min_lod_clamp(0.25)','offset':',int2(1,-1)','level_offset':',level(2),int2(1,-1)'}[kind]
  sampler='constexpr sampler s;' if function=='default' else 'constexpr sampler s(compare_func::'+function+');'
  return '#include <metal_stdlib>\nusing namespace metal; fragment float comparison('+ty+'<float> image [[texture(5)]]) {'+sampler+'return image.sample_compare(s,'+coord+(',3' if arrayed else '')+','+str(ref)+option+');}'
 def test_every_measured_variant_signature_slots_and_two_compare_functions_by_value(self):
  m=self.compiler()
  for arrayed,kind in self.cases():
   gradient=kind.startswith('gradient');sigkind=('cube_array' if arrayed=='cube_array' else '2d_array' if arrayed else 'cube')+('_grad' if gradient else '');reference=reference_signature(sigkind);symbol='air.sample_compare_depth_'+sigkind+'.f32'
   types=reference[reference.index('(',reference.index('@'))+1:-1].split(',');types=[x.strip() for x in types]
   for function in ('less_equal','greater'):
    for ref in (0.5,0.75):
     with self.subTest(array=arrayed,variant=kind,function=function,reference=ref),tempfile.TemporaryDirectory() as td:
      p=Path(td);m.compile_msl(self.source(arrayed,kind,function,ref),keep=str(p/'compile'));ir=(p/'compile/air.ll').read_text();line=next(x for x in ir.splitlines() if x.startswith('declare ') and '@'+symbol+'(' in x);line=line.replace('dso_local ','').replace(' local_unnamed_addr','');self.assertEqual(compact(line),compact(reference))
      call=next(line for line in ir.splitlines() if 'call { float, i8 } @'+symbol+'(' in line);self.assertRegex(call,r'@'+re.escape(symbol)+r'\(ptr addrspace\(1\) %a0, ptr addrspace\(2\) (?:nonnull )?inttoptr \(i64 [0-9]+ to ptr addrspace\(2\)\), i32 1, <[23] x float>')
      self.assertIn('extractvalue { float, i8 }',ir);self.assertRegex(ir,r'extractvalue \{ float, i8 \} [^\n]+, 0')
      code=2 if function=='less_equal' else 3;state=(0x7bff<<40)|0x49|(code<<16);self.assertIn('inttoptr (i64 '+str(state)+' to ptr addrspace(2))',ir)
      checks=[('a2','i32',None,'1')]+[('a3','float',lane,str(v)) for lane,v in enumerate((0.25,0.5) if arrayed is True else (0.25,0.5,0.75))];ri=5 if arrayed else 4
      if arrayed:checks.append(('a4','i32',None,'3'))
      if gradient:
       for delta,values in [(1,(0.125,0.0) if arrayed else (0.125,0.0,0.0)),(2,(0.0,0.25) if arrayed else (0.0,0.25,0.0))]:
        checks += [('a'+str(ri+delta),'float',lane,str(v)) for lane,v in enumerate(values)]
       checks.append(('a'+str(ri+3),'float',None,'0.25' if kind=='gradient_min' else '0.0'))
       if arrayed:checks += [('a9','i1',None,'true'),('a10','i32',0,'0'),('a10','i32',1,'0')]
      else:
       flag=ri+1
       if arrayed is True:
        checks += [('a6','i1',None,'true'),('a7','i32',0,'1' if 'offset' in kind else '0'),('a7','i32',1,'-1' if 'offset' in kind else '0')];flag=8
       checks += [('a'+str(flag),'i1',None,'true' if kind.startswith('level') else 'false'),('a'+str(flag+1),'float',None,'2.0' if kind.startswith('level') else '-0.5' if kind=='bias' else '0.0'),('a'+str(flag+2),'float',None,'0.25' if kind=='min' else '0.0')]
      checks += [('a'+str(len(types)-1),'i32',None,'0')]
      args=[(ty,'a'+str(i)) for i,ty in enumerate(types)];ir=re.sub(r'^target triple = .*$', 'target triple = "spir64-unknown-unknown"',ir,flags=re.M)
      # The helper accepts a list of (type,name) pairs too.
      body=comparison_mock(symbol,args,checks,ri)
      ir=re.sub(r'^declare[^\n]*@'+re.escape(symbol)+r'[^\n]*$',lambda _:body,ir,flags=re.M)
      ir+='\n@image=internal addrspace(1) global i8 0\ndefine i32 @compare_probe(){ %r=call float @comparison(ptr addrspace(1) @image)\n %bits=bitcast float %r to i32\n ret i32 %bits\n}\n';(p/'probe.ll').write_text(ir)
      result=subprocess.run(['opt-19','-S','-passes=default<O2>',str(p/'probe.ll'),'-o','-'],capture_output=True,text=True);self.assertEqual(result.returncode,0,result.stderr);expected=1065353216 if ((ref<=0.625) if function=='less_equal' else (ref>0.625)) else 0;self.assertRegex(result.stdout,r'define (?:noundef )?i32 @compare_probe\(\)[^{]*\{[^}]*ret i32 '+str(expected))
 def test_all_declared_compare_functions_match_measured_sampler_bits(self):
  m=self.compiler()
  for function,code in [('less',1),('less_equal',2),('greater',3),('greater_equal',4),('equal',5),('not_equal',6),('always',7),('never',8),('default',8)]:
   with self.subTest(function=function),tempfile.TemporaryDirectory() as td:
    p=Path(td);m.compile_msl(self.source(False,'plain',function,0.5),keep=td);ir=(p/'air.ll').read_text();state=(0x7bff<<40)|0x49|(code<<16);self.assertIn('inttoptr (i64 '+str(state)+' to ptr addrspace(2))',ir)
 def test_app_sampler_is_an_unchanged_binding_not_a_shader_compare_constant(self):
  source='#include <metal_stdlib>\nusing namespace metal; fragment float comparison(depthcube<float> image [[texture(5)]],sampler s [[sampler(3)]]) {return image.sample_compare(s,float3(0.25,0.5,0.75),0.5);}'
  with tempfile.TemporaryDirectory() as td:
   self.compiler().compile_msl(source,keep=td);ir=(Path(td)/'air.ll').read_text();line=next(x for x in ir.splitlines() if 'call { float, i8 } @air.sample_compare_depth_cube.f32' in x);self.assertRegex(line,r'ptr addrspace\(2\) (?:nonnull )?%a1');self.assertNotIn('inttoptr',line);self.assertRegex(ir,r'!"air.sampler", !"air.location_index", i32 3, i32 1')
 def test_unmeasured_variants_and_nonfloat_channels_are_refused_by_name(self):
  m=self.compiler()
  for source in [self.source(False,'level','less_equal',0.5).replace('level(2)','level(2),int3(1,0,0)'),self.source('cube_array','bias','less_equal',0.5),self.source('cube_array','gradient','less_equal',0.5)]:
   with self.subTest(source_form=source[:50]),self.assertRaisesRegex(m.CompileError,'sample_compare'):m.compile_msl(source)
  for arrayed in (False,True,'cube_array'):
   for channel in ('half','int','uint'):
    source=self.source(arrayed,'plain','less_equal',0.5).replace('<float>','<'+channel+'>')
    with self.subTest(texture=arrayed,channel=channel),self.assertRaisesRegex(m.CompileError,'channel '+channel+' is not supported; requires float'):m.compile_msl(source)
   source=self.source(arrayed,'plain','less_equal',0.5).replace('sample_compare','gather_compare')
   with self.subTest(texture=arrayed,method='gather_compare'),self.assertRaisesRegex(m.CompileError,'gather_compare.*not supported'):m.compile_msl(source)
