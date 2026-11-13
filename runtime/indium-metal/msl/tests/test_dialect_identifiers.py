import importlib.util,json,os,subprocess,tempfile,unittest
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
s=importlib.util.spec_from_file_location('keyword_compiler',ROOT/'flmslc.py');m=importlib.util.module_from_spec(s);s.loader.exec_module(m)
class DialectIdentifiers(unittest.TestCase):
 def test_local_in_all_identifier_roles(self):
  source='#include <metal_stdlib>\nusing namespace metal;\nstruct Data{int local;};\nint local(int local){return local+1;}\nkernel void identifiers(device int*out [[buffer(0)]]){Data item;item.local=2;int global=local(item.local);int local=global+1;out[0]=local;}\n'
  with tempfile.TemporaryDirectory() as td:
   d=Path(td);data,_,entries=m.compile_msl(source);(d/'out.metallib').write_bytes(data)
   result=subprocess.run([os.environ['FL_METAL_IRTIME'],str(d/'out.metallib')],env=dict(os.environ,IRTIME_OUT=str(d/'out.spv')),capture_output=True,text=True)
   self.assertEqual(result.returncode,0,result.stderr);self.assertIn('functions=1',result.stdout,result.stderr)
   val=subprocess.run(['spirv-val','--target-env','vulkan1.3',str(d/'out.spv')],capture_output=True,text=True);self.assertEqual(val.returncode,0,val.stderr)


 def test_every_dialect_word_in_variable_parameter_member_and_function_roles(self):
  manifest=json.loads((ROOT/'dialect-keywords.json').read_text());words=[word for word in manifest['opencl']+manifest['ms_extensions'] if word not in manifest['unsupported']]
  parts=['#include <metal_stdlib>','using namespace metal;']
  for i,word in enumerate(words):
   parts.append('namespace case'+str(i)+'{struct Item{int '+word+';};constexpr int '+word+'(int '+word+'){return '+word+'+1;}constexpr int run(){Item item{};item.'+word+'=2;int value='+word+'(item.'+word+');int '+word+'=value+1;return '+word+';}static_assert(run()==4,"identifier scope changed");}')
  parts.append('kernel void allWords(device int*out [[buffer(0)]]){out[0]=case0::run();}')
  with tempfile.TemporaryDirectory() as td:
   d=Path(td);data,_,_=m.compile_msl('\n'.join(parts));(d/'out.metallib').write_bytes(data)
   r=subprocess.run([os.environ['FL_METAL_IRTIME'],str(d/'out.metallib')],env=dict(os.environ,IRTIME_OUT=str(d/'out.spv')),capture_output=True,text=True)
   self.assertEqual(r.returncode,0,r.stderr);self.assertIn('functions=1',r.stdout,r.stderr)
   v=subprocess.run(['spirv-val','--target-env','vulkan1.3',str(d/'out.spv')],capture_output=True,text=True);self.assertEqual(v.returncode,0,v.stderr)

 def test_original_spelling_in_error_and_serialized_diagnostic(self):
  with tempfile.TemporaryDirectory() as td:
   d=Path(td);source='#include <metal_stdlib>\nusing namespace metal;\nkernel void diagnose(device int*out [[buffer(0)]]){out[0]=local;}\n'
   options=m.CompileOptions(diagnostics=str(d/'error.dia'),line_markers=True)
   with self.assertRaisesRegex(m.CompileError,"undeclared identifier 'local'") as error:
    m.compile_msl(source,options=options)
   self.assertIn('in.metal:3:',str(error.exception))
   dump=subprocess.run(['llvm-bcanalyzer-19','-dump',str(d/'error.dia')],capture_output=True,text=True)
   self.assertEqual(dump.returncode,0,dump.stderr);self.assertIn("undeclared identifier 'local'",dump.stdout)

 def test_macro_generated_word_and_existing_user_names_do_not_collide(self):
  source='#include <metal_stdlib>\nusing namespace metal;\n#define JOIN(a,b) a##b\nkernel void collide(device int*out [[buffer(0)]]){int JOIN(lo,cal)=3;int __flmsl_identifier_local=4;out[0]=local+__flmsl_identifier_local;}\n'
  data,_,entries=m.compile_msl(source);self.assertTrue(data);self.assertEqual(entries,[('kernel','collide')])

 def test_metal_and_cpp_reserved_words_remain_reserved(self):
  for word in ('constant','kernel','private','half'):
   source='#include <metal_stdlib>\nusing namespace metal;\nkernel void reserved(device int*out [[buffer(0)]]){int '+word+'=2;out[0]='+word+';}'
   with self.subTest(word=word),self.assertRaises(m.CompileError) as error:
    m.compile_msl(source)
   self.assertIn(word,str(error.exception))


 def test_unsupported_escape_operator_is_refused_by_name_in_each_role(self):
  roles=['struct Item{int __identifier;};','int __identifier(int x){return x;}','int helper(int __identifier){return __identifier;}','int helper(){int __identifier=2;return __identifier;}']
  for role in roles:
   source='#include <metal_stdlib>\nusing namespace metal;\n'+role+'\nkernel void unsupported(device int*out [[buffer(0)]]){out[0]=2;}'
   with self.subTest(role=role),self.assertRaisesRegex(m.CompileError,"Metal identifier '__identifier' cannot"):
    m.compile_msl(source)


 def test_unicode_identifier_keyword_substrings_are_not_rewritten(self):
  source='#include <metal_stdlib>\nusing namespace metal;\nint élocal(int x){return x+1;}int 変global(int x){return x+1;}int é__identifier(int x){return x+1;}\nkernel void unicodeNames(device int*out [[buffer(0)]]){out[0]=élocal(1)+変global(2)+é__identifier(3);}'
  with tempfile.TemporaryDirectory() as td:
   d=Path(td);data,_,_=m.compile_msl(source);(d/'out.metallib').write_bytes(data)
   result=subprocess.run([os.environ['FL_METAL_IRTIME'],str(d/'out.metallib')],env=dict(os.environ,IRTIME_OUT=str(d/'out.spv')),capture_output=True,text=True)
   self.assertEqual(result.returncode,0,result.stderr);self.assertIn('functions=1',result.stdout,result.stderr)
   valid=subprocess.run(['spirv-val','--target-env','vulkan1.3',str(d/'out.spv')],capture_output=True,text=True);self.assertEqual(valid.returncode,0,valid.stderr)


 def test_entry_and_buffer_member_retain_the_name_local(self):
  with tempfile.TemporaryDirectory() as td:
   d=Path(td);source=(ROOT/'tests/dialect-local-entry.metal').read_text()
   data,_,entries=m.compile_msl(source,keep=str(d/'compile'));(d/'out.metallib').write_bytes(data)
   self.assertEqual(entries,[('kernel','local')])
   self.assertIn('!"float", !"local"',(d/'compile/air.ll').read_text())
   result=subprocess.run([os.environ['FL_METAL_IRTIME'],str(d/'out.metallib')],env=dict(os.environ,IRTIME_OUT=str(d/'out.spv')),capture_output=True,text=True,timeout=30)
   self.assertRegex(result.stdout,r'\bfunctions=1\b',result.stderr)
   dis=subprocess.run(['spirv-dis',str(d/'out.spv')],capture_output=True,text=True,timeout=30)
   self.assertRegex(dis.stdout,r'OpEntryPoint GLCompute \S+ "local"')
   valid=subprocess.run(['spirv-val','--target-env','vulkan1.3',str(d/'out.spv')],capture_output=True,text=True,timeout=30)
   self.assertEqual(valid.returncode,0,valid.stderr)
