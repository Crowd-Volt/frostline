import importlib.util, os, re, shutil, subprocess, tempfile, unittest
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
@unittest.skipUnless(os.environ.get('FLMSL_PLUGIN') and os.environ.get('FL_METAL_IRTIME') and shutil.which('spirv-val'),'requires LLVM 19 plugin, Iridium and spirv-val')
class RecordCopy(unittest.TestCase):
 def test_constant_then_thread_copies_preserve_values_layout_and_aggregate_status(self):
  sp=importlib.util.spec_from_file_location('record_compiler',ROOT/'flmslc.py');m=importlib.util.module_from_spec(sp);sp.loader.exec_module(m)
  with tempfile.TemporaryDirectory() as td:
   p=Path(td);data,_,_=m.compile_msl((ROOT/'tests/constant-record-copy.metal').read_text(),keep=str(p/'compile'));(p/'out.metallib').write_bytes(data)
   check=subprocess.run([os.environ['FL_METAL_IRTIME'],str(p/'out.metallib')],env=dict(os.environ,IRTIME_OUT=str(p/'out.spv')),capture_output=True,text=True);self.assertEqual(check.returncode,0,check.stderr);self.assertIn('out=ok',check.stdout);self.assertIn('functions=1',check.stdout)
   subprocess.run(['spirv-val','--target-env','vulkan1.3',str(p/'out.spv')],check=True,capture_output=True)
   ir=(p/'compile/air.ll').read_text();ir=re.sub(r'^target triple = .*$','target triple = "spir64-unknown-unknown"',ir,flags=re.M)
   ir+='\n@input_value = internal addrspace(2) constant {float,i32} {float 3.500000e+00,i32 7}\n@output_value = internal addrspace(1) global float 0.0\ndefine i32 @copy_probe() {\n call void @recordCopy(ptr addrspace(1) @output_value, ptr addrspace(2) @input_value)\n %r = load float, ptr addrspace(1) @output_value\n %bits = bitcast float %r to i32\n ret i32 %bits\n}\n'
   (p/'probe.ll').write_text(ir);result=subprocess.run(['opt-19','-S','-passes=default<O2>',str(p/'probe.ll'),'-o','-'],capture_output=True,text=True);self.assertEqual(result.returncode,0,result.stderr)
   self.assertRegex(result.stdout,r'define (?:noundef )?i32 @copy_probe\(\)[^{]*\{[^}]*ret i32 1093140480')
 def test_record_with_an_anonymous_union_copies_from_constant_storage_without_a_byte_loop(self):
  # metal-batch 12-06: SceneKit's scn_light shape. The copy from constant storage was a byte loop that Iridium refused
  # ("getelementptr steps past a local or constant object"); it is one memcpy now. Values read back from element 1.
  sp=importlib.util.spec_from_file_location('record_compiler',ROOT/'flmslc.py');m=importlib.util.module_from_spec(sp);sp.loader.exec_module(m)
  with tempfile.TemporaryDirectory() as td:
   p=Path(td);data,_,_=m.compile_msl((ROOT/'tests/record-copy-anonymous.metal').read_text(),keep=str(p/'compile'));(p/'out.metallib').write_bytes(data)
   check=subprocess.run([os.environ['FL_METAL_IRTIME'],str(p/'out.metallib')],env=dict(os.environ,IRTIME_OUT=str(p/'out.spv')),capture_output=True,text=True);self.assertEqual(check.returncode,0,check.stderr);self.assertIn('functions=1',check.stdout)
   subprocess.run(['spirv-val','--target-env','vulkan1.3',str(p/'out.spv')],check=True,capture_output=True)
   ir=(p/'compile/air.ll').read_text();self.assertNotRegex(ir,r'getelementptr inbounds i8, ptr %\w+, i64 %')
   ir=re.sub(r'^target triple = .*$','target triple = "spir64-unknown-unknown"',ir,flags=re.M)
   words=['i32 0']*52;words[1]='i32 1073741824';words[6]='i32 1077936128';words[8]='i32 1082130432';words[9]='i32 5'
   ir+='\n@input_lights = internal addrspace(2) constant [2 x [52 x i32]] [[52 x i32] zeroinitializer, [52 x i32] ['+', '.join(words)+']]\n'
   ir+='@input_index = internal addrspace(2) constant i32 1\n@output_light = internal addrspace(1) global float 0.0\n'
   ir+='define i32 @light_probe() {\n call void @anonymousRecordCopy(ptr addrspace(1) @output_light, ptr addrspace(2) @input_lights, ptr addrspace(2) @input_index)\n'
   ir+=' %v = load float, ptr addrspace(1) @output_light\n %bits = bitcast float %v to i32\n ret i32 %bits\n}\n'
   (p/'probe.ll').write_text(ir);result=subprocess.run(['opt-19','-S','-passes=default<O2>',str(p/'probe.ll'),'-o','-'],capture_output=True,text=True);self.assertEqual(result.returncode,0,result.stderr)
   self.assertRegex(result.stdout,r'define (?:noundef )?i32 @light_probe\(\)[^{]*\{[^}]*ret i32 1096810496')   # 2 + 3 + 4 + 5 = 14.0
 def test_records_with_methods_keep_their_own_copy_contract(self):
  sp=importlib.util.spec_from_file_location('record_compiler',ROOT/'flmslc.py');m=importlib.util.module_from_spec(sp);sp.loader.exec_module(m)
  for text in ['struct Value { float x; Value(float v):x(v){} };','struct Value {float x; float get() const{return x;} };']:
   self.assertEqual(m.record_copy_declarations(text),text)
 def test_typedef_of_an_unnamed_record_gets_its_name(self):
  sp=importlib.util.spec_from_file_location('record_compiler',ROOT/'flmslc.py');m=importlib.util.module_from_spec(sp);sp.loader.exec_module(m)
  self.assertEqual(m.name_typedef_records('typedef struct { float a; } Light;'),'typedef struct Light { float a; } Light;')
  self.assertEqual(m.name_typedef_records('typedef struct alignas(16) { int x; } A;'),'typedef struct alignas(16) A { int x; } A;')
  for text in ['typedef struct Named { int y; } Named;','typedef struct { int z; } *Ptr;','typedef struct { int w; } B, *BPtr;']:
   self.assertEqual(m.name_typedef_records(text),text)
 def test_generated_default_constructor_does_not_warn_on_const_aggregate(self):
  sp=importlib.util.spec_from_file_location('record_compiler',ROOT/'flmslc.py');m=importlib.util.module_from_spec(sp);sp.loader.exec_module(m)
  src='#include <metal_stdlib>\nusing namespace metal; struct Value{const float x;}; kernel void keepConst(device float*out [[buffer(0)]]){Value v{2.0f};out[0]=v.x;}'
  with tempfile.TemporaryDirectory() as td:
   p=Path(td);data,_,_=m.compile_msl(src,options=m.CompileOptions(warnings=['-Werror','-Wall']),keep=str(p/'compile'));(p/'out.metallib').write_bytes(data)
   self.assertIn('store float 2.000000e+00',(p/'compile/air.ll').read_text())
   check=subprocess.run([os.environ['FL_METAL_IRTIME'],str(p/'out.metallib')],env=dict(os.environ,IRTIME_OUT=str(p/'out.spv')),capture_output=True,text=True);self.assertEqual(check.returncode,0,check.stderr);self.assertIn('functions=1',check.stdout)
   subprocess.run(['spirv-val','--target-env','vulkan1.3',str(p/'out.spv')],check=True,capture_output=True)
 def test_nested_array_and_flexible_records_copy_values_from_constant_storage(self):
  sp=importlib.util.spec_from_file_location('record_compiler',ROOT/'flmslc.py');m=importlib.util.module_from_spec(sp);sp.loader.exec_module(m)
  # The flexible record copies the fixed header only, not storage beyond sizeof(T).
  cases=[('record-copy-nested.metal','nestedRecordCopy','{ { float, i32 }, float }','{ { float, i32 } {float 3.5, i32 7}, float 2.0 }',1095237632,True),
         ('record-copy-array.metal','arrayRecordCopy','{ [3 x float], i32 }','{ [3 x float] [float 1.0,float 2.0,float 3.0], i32 4 }',1134723072,True),
         ('record-copy-flexible.metal','flexibleRecordCopy','{ i32, [2 x float] }','{ i32 9, [2 x float] [float 11.0,float 17.0] }',9,False),
         ('record-copy-typedef.metal','typedefRecordCopy','{ float, i32 }','{ float 3.5, i32 7 }',1093140480,True)]
  for filename,name,backing,initializer,expected,is_float in cases:
   with self.subTest(filename=filename),tempfile.TemporaryDirectory() as td:
    p=Path(td);data,_,_=m.compile_msl((ROOT/'tests'/filename).read_text(),keep=str(p/'compile'));(p/'out.metallib').write_bytes(data)
    check=subprocess.run([os.environ['FL_METAL_IRTIME'],str(p/'out.metallib')],env=dict(os.environ,IRTIME_OUT=str(p/'out.spv')),capture_output=True,text=True);self.assertEqual(check.returncode,0,check.stderr);self.assertIn('out=ok',check.stdout);self.assertIn('functions=1',check.stdout)
    subprocess.run(['spirv-val','--target-env','vulkan1.3',str(p/'out.spv')],check=True,capture_output=True)
    ir=(p/'compile/air.ll').read_text();ir=re.sub(r'^target triple = .*$','target triple = "spir64-unknown-unknown"',ir,flags=re.M)
    output='float' if is_float else 'i32';zero='0.0' if is_float else '0'
    ir+='\n@input_record = internal addrspace(2) constant '+backing+' '+initializer+'\n@output_record = internal addrspace(1) global '+output+' '+zero+'\ndefine i32 @record_probe() {\n call void @'+name+'(ptr addrspace(1) @output_record, ptr addrspace(2) @input_record)\n %v = load '+output+', ptr addrspace(1) @output_record\n'
    ir+=(' %bits = bitcast float %v to i32\n ret i32 %bits\n}\n' if is_float else ' ret i32 %v\n}\n')
    (p/'probe.ll').write_text(ir);result=subprocess.run(['opt-19','-S','-passes=default<O2>',str(p/'probe.ll'),'-o','-'],capture_output=True,text=True);self.assertEqual(result.returncode,0,result.stderr)
    self.assertRegex(result.stdout,r'define (?:noundef )?i32 @record_probe\(\)[^{]*\{[^}]*ret i32 '+str(expected))
