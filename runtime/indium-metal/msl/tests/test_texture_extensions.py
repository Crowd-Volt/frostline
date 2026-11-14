from texture_test_support import *
@unittest.skipUnless(os.environ.get('FLMSL_PLUGIN') and shutil.which('opt-19'),'requires LLVM 19 plugin and opt-19')
class TextureExtensions(unittest.TestCase):
 def compiler(self):
  sp=importlib.util.spec_from_file_location('texture_compiler',ROOT/'flmslc.py');m=importlib.util.module_from_spec(sp);sp.loader.exec_module(m);return m
 def test_three_axis_and_depth_sample_values_and_reflection(self):
  ptr=('ptr addrspace(1)','image');sampler=('ptr addrspace(2)','sampler')
  cases=[
   ('texture3d-read.metal','volumeRead','texture3d<float, read>','air.read_texture_3d.v4f32','<4 x float>',[ptr,('<3 x i32>','coord'),('i32','lod')],[('coord','i32',0,'2'),('coord','i32',1,'3'),('coord','i32',2,'4'),('lod','i32',None,'1')],1432.0,False),
   ('texture3d-sample.metal','volumeSample','texture3d<float, sample>','air.sample_texture_3d.v4f32','<4 x float>',[ptr,sampler,('<3 x float>','coord'),('i1','norm'),('<3 x i32>','offset'),('i1','explicit'),('float','lod'),('float','bias'),('i32','flags')],[('coord','float',0,'0.25'),('coord','float',1,'0.5'),('coord','float',2,'0.75'),('norm','i1',None,'true'),('offset','i32',2,'0'),('explicit','i1',None,'true'),('lod','float',None,'2.0')],12080.25,True),
   ('depth-array-sample.metal','depthArraySample','depth2d_array<float, sample>','air.sample_depth_2d_array.f32','float',[ptr,sampler,('i32','depthmode'),('<2 x float>','coord'),('i32','layer'),('i1','norm'),('<2 x i32>','offset'),('i1','explicit'),('float','lod'),('float','bias'),('i32','flags')],[('coord','float',0,'0.25'),('coord','float',1,'0.5'),('layer','i32',None,'3'),('norm','i1',None,'true'),('offset','i32',0,'0'),('explicit','i1',None,'true'),('lod','float',None,'2.0')],13205.25,True),
   ('depth-cube-sample.metal','depthCubeSample','depthcube<float, sample>','air.sample_depth_cube.f32','float',[ptr,sampler,('i32','depthmode'),('<3 x float>','coord'),('i1','explicit'),('float','lod'),('float','bias'),('i32','flags')],[('coord','float',0,'0.25'),('coord','float',1,'0.5'),('coord','float',2,'0.75'),('explicit','i1',None,'true'),('lod','float',None,'2.0')],280.25,True),
  ]
  for ty,dim,arrayed in [('depth2d_array','2d_array',True),('depthcube','cube',False)]:
   name='depthArray' if arrayed else 'depthCube';prefix='depth-array' if arrayed else 'depth-cube'
   cases.append((prefix+'-read.metal',name+'Read',ty+'<float, read>','air.read_texture_'+dim+'.v4f32','<4 x float>',[ptr,('<2 x i32>','coord'),('i32','layer'),('i32','lod')],[('coord','i32',0,'2'),('coord','i32',1,'3'),('layer','i32',None,'4'),('lod','i32',None,'1')],7.25,False))
   args=[ptr,sampler,(('<2 x float>' if arrayed else '<3 x float>'),'coord')]+([('i32','layer'),('i1','norm'),('<2 x i32>','offset')] if arrayed else [])+[('i32','component'),('i32','flags')]
   checks=[('coord','float',0,'0.25'),('coord','float',1,'0.5')]+([('layer','i32',None,'3'),('offset','i32',0,'1'),('offset','i32',1,'-1')] if arrayed else [('coord','float',2,'0.75')])+[('component','i32',None,'0'),('flags','i32',None,'0')]
   cases.append((prefix+'-gather.metal',name+'Gather',ty+'<float, sample>','air.gather_texture_'+dim+'.v4f32','<4 x float>',args,checks,1.0,True))
  m=self.compiler()
  for filename,entry,typename,symbol,ret,args,checks,value,fragment in cases:
   with self.subTest(filename=filename), tempfile.TemporaryDirectory() as td:
    p=Path(td);data,_,_=m.compile_msl(((ROOT/'tests'/filename) if (ROOT/'tests'/filename).is_file() else (ROOT/'tests/iridium-repros'/filename)).read_text(),keep=str(p/'compile'));(p/'lib').write_bytes(data)
    ir=(p/'compile/air.ll').read_text();self.assertIn(typename,ir);self.assertIn('air.location_index',ir)
    if filename not in ('depth-cube-read.metal','depth-array-gather.metal','depth-cube-gather.metal') and os.environ.get('FL_METAL_IRTIME') and shutil.which('spirv-val'):
     check=subprocess.run([os.environ['FL_METAL_IRTIME'],str(p/'lib')],env=dict(os.environ,IRTIME_OUT=str(p/'out.spv')),capture_output=True,text=True);self.assertIn('functions=1',check.stdout,check.stderr);self.assertIn('out=ok',check.stdout)
     subprocess.run(['spirv-val','--target-env','vulkan1.3',str(p/'out.spv')],capture_output=True,check=True)
    ir=re.sub(r'^target triple = .*$', 'target triple = "spir64-unknown-unknown"',ir,flags=re.M)
    ir,n=re.subn(r'^declare[^\n]*@'+re.escape(symbol)+r'\([^\n]*$',lambda _:mock(symbol,ret,args,checks,value),ir,flags=re.M);self.assertEqual(n,1)
    if fragment:
     body=' %v=call <4 x float> @'+entry+'(ptr addrspace(1) @image,ptr addrspace(2) null)\n %r=extractelement <4 x float> %v,i32 0'
    else:
     body=' call void @'+entry+'(ptr addrspace(1) @image,ptr addrspace(1) @result)\n %r=load float,ptr addrspace(1) @result'
    expected=value
    if filename.endswith('-gather.metal'):
     body=' %v=call <4 x float> @'+entry+'(ptr addrspace(1) @image,ptr addrspace(2) null)\n'
     for lane in range(4):body+=f' %lane{lane}=extractelement <4 x float> %v,i32 {lane}\n %term{lane}=fmul float %lane{lane}, {float(10**lane)}\n'
     body+=' %sum1=fadd float %term0,%term1\n %sum2=fadd float %sum1,%term2\n %r=fadd float %sum2,%term3'
     expected=4321.0
    ir+='\n@image=internal addrspace(1) global i8 0\n@result=internal addrspace(1) global float 0.0\ndefine i32 @texture_probe(){\n'+body+'\n %bits=bitcast float %r to i32\n ret i32 %bits\n}\n';(p/'probe.ll').write_text(ir)
    r=subprocess.run(['opt-19','-S','-passes=default<O2>',str(p/'probe.ll'),'-o','-'],capture_output=True,text=True);self.assertEqual(r.returncode,0,r.stderr);bits=struct.unpack('<I',struct.pack('<f',expected))[0];self.assertRegex(r.stdout,r'define (?:noundef )?i32 @texture_probe\(\)[^{]*\{[^}]*ret i32 '+str(bits))
 def test_dimension_and_array_queries_forward_lod_and_return_numbers(self):
  m=self.compiler()
  cases=[('texture3d',['width','height','depth'],False,606),('depth2d_array',['width','height'],True,310),('depthcube',['width','height'],False,303)]
  for ty,axes,array_size,expected in cases:
   with self.subTest(texture=ty),tempfile.TemporaryDirectory() as td:
    p=Path(td);terms=[f'image.get_{axis}({i+1})' for i,axis in enumerate(axes)]+(['image.get_array_size()'] if array_size else [])
    source='#include <metal_stdlib>\nusing namespace metal; kernel void dimensions('+ty+'<float> image [[texture(7)]],device uint*out [[buffer(2)]]) {out[0]='+'+'.join(terms)+';}'
    m.compile_msl(source,keep=str(p/'compile'));ir=(p/'compile/air.ll').read_text();self.assertIn(ty+'<float, sample>',ir);self.assertRegex(ir,r'!"air.texture", !"air.location_index", i32 7, i32 1');ir=re.sub(r'^target triple = .*$', 'target triple = "spir64-unknown-unknown"',ir,flags=re.M)
    dim={'texture3d':'3d','depth2d_array':'2d_array','depthcube':'cube'}[ty]
    for i,axis in enumerate(axes):
     symbol='air.get_'+axis+'_texture_'+dim;body=mock(symbol,'i32',[('ptr addrspace(1)','image'),('i32','lod')],[('lod','i32',None,str(i+1))],101*(i+1));ir,n=re.subn(r'^declare[^\n]*@'+re.escape(symbol)+r'[^\n]*$',lambda _:body,ir,flags=re.M);self.assertEqual(n,1)
    if array_size:
     symbol='air.get_array_size_texture_2d_array';body=mock(symbol,'i32',[('ptr addrspace(1)','image')],[('image','ptr addrspace(1)',None,'%image')],7);ir,n=re.subn(r'^declare[^\n]*@'+re.escape(symbol)+r'[^\n]*$',lambda _:body,ir,flags=re.M);self.assertEqual(n,1)
    ir+='\n@image=internal addrspace(1) global i8 0\n@result=internal addrspace(1) global i32 0\ndefine i32 @query_probe(){call void @dimensions(ptr addrspace(1) @image,ptr addrspace(1) @result)\n %r=load i32,ptr addrspace(1) @result\n ret i32 %r\n}\n';(p/'probe.ll').write_text(ir)
    result=subprocess.run(['opt-19','-S','-passes=default<O2>',str(p/'probe.ll'),'-o','-'],capture_output=True,text=True);self.assertEqual(result.returncode,0,result.stderr);self.assertRegex(result.stdout,r'define (?:noundef )?i32 @query_probe\(\)[^{]*\{[^}]*ret i32 '+str(expected))
 def test_three_axis_write_forwards_coordinates_lod_and_texel_by_number(self):
  m=self.compiler()
  with tempfile.TemporaryDirectory() as td:
   p=Path(td);data,_,_=m.compile_msl((ROOT/'tests/texture3d-write.metal').read_text(),keep=str(p/'compile'));(p/'lib').write_bytes(data);ir=(p/'compile/air.ll').read_text();self.assertIn('texture3d<float, write>',ir)
   if os.environ.get('FL_METAL_IRTIME') and shutil.which('spirv-val'):
    result=subprocess.run([os.environ['FL_METAL_IRTIME'],str(p/'lib')],env=dict(os.environ,IRTIME_OUT=str(p/'out.spv')),capture_output=True,text=True);self.assertIn('functions=1',result.stdout,result.stderr);subprocess.run(['spirv-val','--target-env','vulkan1.3',str(p/'out.spv')],check=True,capture_output=True)
   ir=re.sub(r'^target triple = .*$', 'target triple = "spir64-unknown-unknown"',ir,flags=re.M)
   args=[('ptr addrspace(1)','image'),('<3 x i32>','coord'),('<4 x float>','value'),('i32','lod')]
   checks=[('coord','i32',i,str(i+2)) for i in range(3)]+[('value','float',i,str(float(i+1))) for i in range(4)]+[('lod','i32',None,'0')]
   helper=mock('write_forwarded','float',args,checks,50)
   body='define void @air.write_texture_3d.v4f32(ptr addrspace(1) %image,<3 x i32> %coord,<4 x float> %value,i32 %lod) { %v=call float @write_forwarded(ptr addrspace(1) %image,<3 x i32> %coord,<4 x float> %value,i32 %lod)\n store float %v,ptr addrspace(1) @write_result\n ret void\n}'
   ir,n=re.subn(r'^declare[^\n]*@air\.write_texture_3d\.v4f32[^\n]*$',body,ir,flags=re.M);self.assertEqual(n,1)
   ir+='\n'+helper+'\n@image=internal addrspace(1) global i8 0\n@write_result=internal addrspace(1) global float 0.0\ndefine i32 @write_probe(){call void @volumeWrite(ptr addrspace(1) @image)\n %v=load float,ptr addrspace(1) @write_result\n %bits=bitcast float %v to i32\n ret i32 %bits\n}\n';(p/'probe.ll').write_text(ir)
   result=subprocess.run(['opt-19','-S','-passes=default<O2>',str(p/'probe.ll'),'-o','-'],capture_output=True,text=True);self.assertEqual(result.returncode,0,result.stderr);self.assertRegex(result.stdout,r'define (?:noundef )?i32 @write_probe\(\)[^{]*\{[^}]*ret i32 1112014848')
 def test_unreferenced_gather_comparisons_refused_without_guessed_calls(self):
  m=self.compiler()
  for ty in ('depthcube','depth2d_array'):
   for method in ('gather_compare',):
    coord='float3(1,0,0)' if ty=='depthcube' else 'float2(0.5),0'
    source='#include <metal_stdlib>\nusing namespace metal; fragment float4 refused('+ty+'<float> image [[texture(0)]],sampler s [[sampler(0)]]) {return float4(image.'+method+'(s,'+coord+',0.5));}'
    with self.subTest(texture=ty,method=method), self.assertRaisesRegex(m.CompileError,method+' on '+ty+' is not supported: awaiting reference AIR signature'):m.compile_msl(source)
