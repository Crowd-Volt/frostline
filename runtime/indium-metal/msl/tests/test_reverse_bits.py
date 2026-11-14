import importlib.util, os, re, shutil, subprocess, tempfile, unittest
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
@unittest.skipUnless(os.environ.get('FLMSL_PLUGIN') and os.environ.get('FL_METAL_IRTIME') and shutil.which('spirv-val'), 'requires LLVM 19 plugin, Iridium and spirv-val')
class ReverseBits(unittest.TestCase):
 def compiler(self):
  sp=importlib.util.spec_from_file_location('reverse_compiler',ROOT/'flmslc.py');m=importlib.util.module_from_spec(sp);sp.loader.exec_module(m);return m
 def test_each_supported_width_and_vector_lane_by_number(self):
  m=self.compiler()
  for ty,width in [('char',8),('uchar',8),('int',32),('uint',32),('long',64),('ulong',64)]:
   for lanes in (1,2,3,4):
    with self.subTest(type=ty,lanes=lanes), tempfile.TemporaryDirectory() as td:
     p=Path(td);typ=ty+(str(lanes) if lanes>1 else '');items=', '.join(str(1+i) for i in range(lanes));init=f'{typ}({items})' if lanes>1 else f'{typ}(1)';reads='+'.join(f'(ulong)r[{i}]' for i in range(lanes)) if lanes>1 else '(ulong)r'
     src='#include <metal_stdlib>\nusing namespace metal; kernel void reverseValue(device ulong*out [[buffer(0)]]) {'+f'{typ} r=reverse_bits({init}); out[0]={reads};'+'}'
     data,_,_=m.compile_msl(src,keep=str(p/'compile'));(p/'lib').write_bytes(data)
     result=subprocess.run([os.environ['FL_METAL_IRTIME'],str(p/'lib')],env=dict(os.environ,IRTIME_OUT=str(p/'out.spv')),text=True,capture_output=True);self.assertIn('out=ok',result.stdout,result.stderr);self.assertIn('functions=1',result.stdout)
     subprocess.run(['spirv-val','--target-env','vulkan1.3',str(p/'out.spv')],check=True,capture_output=True)
     expected=0
     for i in range(lanes):
      v=int(f'{1+i:0{width}b}'[::-1],2)
      if ty in ('char','int','long') and v>>(width-1):v-=1<<width
      expected=(expected+v) % (1<<64)
     ir=re.sub(r'^target triple = .*$', 'target triple = "spir64-unknown-unknown"', (p/'compile/air.ll').read_text(), flags=re.M);ir+='\n@reverse_output=internal addrspace(1) global i64 0\ndefine i64 @reverse_probe(){ call void @reverseValue(ptr addrspace(1) @reverse_output)\n %r=load i64,ptr addrspace(1) @reverse_output\n ret i64 %r\n}\n';(p/'probe.ll').write_text(ir)
     r=subprocess.run(['opt-19','-S','-passes=default<O2>',str(p/'probe.ll'),'-o','-'],capture_output=True,text=True);self.assertEqual(r.returncode,0,r.stderr)
     signed=expected if expected<1<<63 else expected-(1<<64);self.assertRegex(r.stdout,r'define (?:noundef )?i64 @reverse_probe\(\)[^{]*\{[^}]*ret i64 '+str(signed))
 def test_runtime_uint_argument_translates_and_validates(self):
  m=self.compiler()
  with tempfile.TemporaryDirectory() as td:
   p=Path(td);data,_,_=m.compile_msl('#include <metal_stdlib>\nusing namespace metal; kernel void dynamicReverse(constant uint* in [[buffer(0)]], device uint* out [[buffer(1)]]) {out[0]=reverse_bits(in[0]);}',keep=str(p/'compile'));(p/'lib').write_bytes(data)
   result=subprocess.run([os.environ['FL_METAL_IRTIME'],str(p/'lib')],env=dict(os.environ,IRTIME_OUT=str(p/'out.spv')),text=True,capture_output=True);self.assertIn('out=ok',result.stdout,result.stderr);self.assertIn('functions=1',result.stdout)
   subprocess.run(['spirv-val','--target-env','vulkan1.3',str(p/'out.spv')],check=True,capture_output=True)
 def test_native_width_check_refuses_short_scalars_vectors_and_typedefs(self):
  m=self.compiler()
  for base in ('short','ushort'):
   for lanes in (1,2,3,4):
    for alias in (False,True):
     for parentheses in (False,True):
      ty=base+(str(lanes) if lanes>1 else '');decl=f'typedef {ty} Word;' if alias else '';ty='Word' if alias else ty
      callee='(metal::reverse_bits)' if parentheses else 'metal::reverse_bits'
      src='#include <metal_stdlib>\nusing namespace metal; '+decl+' kernel void badWidth(device uint*out [[buffer(0)]]) {'+ty+' x='+ty+'(1); auto y='+callee+'(x); out[0]=0;}'
      with self.subTest(base=base,lanes=lanes,alias=alias,parentheses=parentheses),tempfile.TemporaryDirectory() as td:
       with self.assertRaisesRegex(m.CompileError,'reverse_bits: 16-bit source arguments are not supported'):
        m.compile_msl(src,keep=td)
       self.assertFalse((Path(td)/'impl.ll').exists(),'a rejected width must not reach normal code generation')
       self.assertFalse((Path(td)/'out.metallib').exists(),'a rejected width must not produce a library')
