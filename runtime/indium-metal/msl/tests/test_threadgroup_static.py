import importlib.util,os,subprocess,tempfile,unittest
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
s=importlib.util.spec_from_file_location('tg_compiler',ROOT/'flmslc.py');m=importlib.util.module_from_spec(s);s.loader.exec_module(m)
class StaticWorkgroup(unittest.TestCase):
 def test_fixed_struct_reference_translates(self):
  source='#include <metal_stdlib>\nusing namespace metal;\nstruct Scratch{float values[16];};\nkernel void sharedStruct(device float*out [[buffer(0)]],uint lane [[thread_index_in_threadgroup]],threadgroup volatile Scratch&scratch){scratch.values[lane]=float(lane);out[lane]=scratch.values[lane];}\n'
  with tempfile.TemporaryDirectory() as td:
   d=Path(td);data,_,entries=m.compile_msl(source,keep=str(d/'compile'));(d/'out.metallib').write_bytes(data)
   self.assertEqual(entries,[('kernel','sharedStruct')])
   result=subprocess.run([os.environ['FL_METAL_IRTIME'],str(d/'out.metallib')],env=dict(os.environ,IRTIME_OUT=str(d/'out.spv')),capture_output=True,text=True)
   self.assertEqual(result.returncode,0,result.stderr);self.assertIn('functions=1',result.stdout);self.assertIn('out=ok',result.stdout)
   valid=subprocess.run(['spirv-val','--target-env','vulkan1.3',str(d/'out.spv')],capture_output=True,text=True)
   self.assertEqual(valid.returncode,0,valid.stderr)
   text=(d/'compile/air.ll').read_text()
   self.assertRegex(text,r'addrspace\(3\) global %struct.Scratch(?:\.\d+)? undef, align 4')
   self.assertIn('!flmsl.threadgroup',text)
   self.assertNotIn('ptr addrspace(3) %',text.split('define void @sharedStruct(',1)[1].split(')',1)[0])


 def test_scalar_vector_and_fixed_array_reference_translate(self):
  shapes=[('float','', 'scratch=1.0;out[0]=scratch;',4,4),
          ('Single','struct Single{float value;};','scratch.value=1.0;out[0]=scratch.value;',4,4),
          ('float4','', 'scratch=float4(1.0);out[0]=scratch.x;',16,16),
          ('Row','typedef float Row[16];', 'scratch[lane]=1.0;out[lane]=scratch[lane];',64,4)]
  for ty,declaration,body,size,alignment in shapes:
   with self.subTest(type=ty),tempfile.TemporaryDirectory() as td:
    d=Path(td);source='#include <metal_stdlib>\nusing namespace metal;\n'+declaration+'\nkernel void fixedShape(device float*out [[buffer(0)]],uint lane [[thread_index_in_threadgroup]],threadgroup volatile '+ty+'&scratch [[threadgroup(3)]]){'+body+'}\n'
    data,_,entries=m.compile_msl(source,keep=str(d/'compile'));(d/'out.metallib').write_bytes(data)
    result=subprocess.run([os.environ['FL_METAL_IRTIME'],str(d/'out.metallib')],env=dict(os.environ,IRTIME_OUT=str(d/'out.spv')),capture_output=True,text=True)
    self.assertEqual(result.returncode,0,result.stderr);self.assertIn('functions=1',result.stdout,result.stderr);self.assertIn('out=ok',result.stdout)
    valid=subprocess.run(['spirv-val','--target-env','vulkan1.3',str(d/'out.spv')],capture_output=True,text=True)
    self.assertEqual(valid.returncode,0,valid.stderr)
    self.assertIn('i32 2, i32 3, i32 '+str(size)+', i32 '+str(alignment),(d/'compile/air.ll').read_text())

 def test_unknown_array_extent_is_refused_by_function_and_parameter(self):
  for use in ('scratch[lane]','scratch[2]'):
   source='#include <metal_stdlib>\nusing namespace metal;\nkernel void unknownExtent(device float*out [[buffer(0)]],uint lane [[thread_index_in_threadgroup]],threadgroup float scratch[4] [[threadgroup(0)]]){out[lane]='+use+';}'
   with self.assertRaisesRegex(m.UnsupportedThreadgroupMemory,'allocation extent.*scratch.*unknownExtent'):
    m.compile_msl(source)

 def test_flexible_member_even_through_alias_is_refused(self):
  source='#include <metal_stdlib>\nusing namespace metal;\nstruct Scratch{uint count;float values[];};using Alias=Scratch;\nkernel void flexible(device float*out [[buffer(0)]],threadgroup Alias&scratch){out[0]=scratch.values[0];}'
  with self.assertRaisesRegex(m.UnsupportedThreadgroupMemory,'unsized array member values.*scratch.*flexible'):
   m.compile_msl(source)

 def test_pointer_member_is_refused(self):
  source='#include <metal_stdlib>\nusing namespace metal;\nstruct Scratch{device float*values;};\nkernel void indirect(device float*out [[buffer(0)]],threadgroup Scratch&scratch){out[0]=scratch.values[0];}'
  with self.assertRaisesRegex(m.UnsupportedThreadgroupMemory,'pointer/reference member values.*scratch.*indirect'):
   m.compile_msl(source)


 def test_refusal_lists_every_entry_omitted_with_the_source_module(self):
  source='#include <metal_stdlib>\nusing namespace metal;\nkernel void good(device float*out [[buffer(0)]]){out[0]=1;}\nkernel void bad(threadgroup float scratch[4]){scratch[0]=1;}'
  with self.assertRaises(m.UnsupportedThreadgroupMemory) as caught:
   m.compile_msl(source)
  self.assertEqual(caught.exception.functions,['good','bad'])
  self.assertIn('kernel bad',str(caught.exception))


 def test_four_nested_array_globals_have_source_derived_sizes(self):
  source='#include <metal_stdlib>\nusing namespace metal;\nstruct Row{float values[16];};struct Grid{Row rows[16];};\nkernel void fourGrids(device float*out [[buffer(0)]],uint lane [[thread_index_in_threadgroup]],threadgroup volatile Grid&r,threadgroup volatile Grid&g,threadgroup volatile Grid&b,threadgroup volatile Grid&a){uint y=lane/16,x=lane%16;r.rows[y].values[x]=1;g.rows[y].values[x]=2;b.rows[y].values[x]=3;a.rows[y].values[x]=4;out[lane]=r.rows[y].values[x]+g.rows[y].values[x]+b.rows[y].values[x]+a.rows[y].values[x];}'
  with tempfile.TemporaryDirectory() as td:
   d=Path(td);data,_,_=m.compile_msl(source,keep=str(d/'compile'));(d/'out.metallib').write_bytes(data)
   ir=(d/'compile/air.ll').read_text()
   self.assertEqual(ir.count(' = internal addrspace(3) global '),4)
   self.assertEqual(ir.count('i32 1024, i32 4,'),4)
   for slot in range(4):
    self.assertIn('i32 '+str(slot+2)+', i32 '+str(slot)+', i32 1024, i32 4,',ir)
   result=subprocess.run([os.environ['FL_METAL_IRTIME'],str(d/'out.metallib')],env=dict(os.environ,IRTIME_OUT=str(d/'out.spv')),capture_output=True,text=True)
   self.assertEqual(result.returncode,0,result.stderr);self.assertIn('functions=1',result.stdout,result.stderr)
   valid=subprocess.run(['spirv-val','--target-env','vulkan1.3',str(d/'out.spv')],capture_output=True,text=True);self.assertEqual(valid.returncode,0,valid.stderr)
