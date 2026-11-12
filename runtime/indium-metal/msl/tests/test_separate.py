import importlib.util,os,subprocess,tempfile,unittest
from pathlib import Path
root=Path(__file__).resolve().parents[1]
spec=importlib.util.spec_from_file_location('flmslc',root/'flmslc.py');m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)
class Separate(unittest.TestCase):
 def test_cross_source_function(self):
  modules=[];entries=[]
  for name in ['helper','caller']:
   data,t,functions=m.compile_msl((root/'tests/separate'/(name+'.metal')).read_text(),object_only=True)
   modules.append(data);entries.extend(functions)
  result=m.link_msl_objects(modules,entries)
  with tempfile.TemporaryDirectory() as td:
   lib=Path(td)/'linked.metallib';spv=Path(td)/'linked.spv';lib.write_bytes(result)
   checker=os.environ['FL_METAL_IRTIME'];r=subprocess.run([checker,str(lib)],env=dict(os.environ,IRTIME_OUT=str(spv)),capture_output=True,text=True,check=True)
   self.assertIn('functions=1',r.stdout,r.stderr)
   r=subprocess.run(['spirv-val','--target-env','vulkan1.3',str(spv)],capture_output=True,text=True)
   self.assertEqual(r.returncode,0,r.stderr)
  with self.assertRaisesRegex(m.CompileError,'unresolved external'):
   m.link_msl_objects(modules[1:],entries)
 def test_static_helpers_and_distinct_same_named_structs(self):
  modules=[];entries=[]
  for name,field,value in [('first','float','1.0'),('second','float2','float2(2.0)')]:
   source='#include <metal_stdlib>\nusing namespace metal;\nstruct Data { '+field+' value; };\nstatic '+field+' local_helper() { return '+value+'; }\nkernel void '+name+'(device Data *out [[buffer(0)]]) { out[0].value=local_helper(); }\n'
   data,_,functions=m.compile_msl(source,object_only=True);modules.append(data);entries.extend(functions)
  result=m.link_msl_objects(modules,entries)
  with tempfile.TemporaryDirectory() as td:
   lib=Path(td)/'same-names.metallib';spv=Path(td)/'same-names.spv';lib.write_bytes(result)
   r=subprocess.run([os.environ['FL_METAL_IRTIME'],str(lib)],env=dict(os.environ,IRTIME_OUT=str(spv)),capture_output=True,text=True,check=True)
   self.assertIn('functions=2',r.stdout,r.stderr)
   r=subprocess.run(['spirv-val','--target-env','vulkan1.3',str(spv)],capture_output=True,text=True)
   self.assertEqual(r.returncode,0,r.stderr)
 def test_header_constants_remain_source_local(self):
  modules=[];entries=[]
  for name,value in [('left',3),('right',4)]:
   source='#include <metal_stdlib>\nusing namespace metal;\nconstant float shared_constant = '+str(value)+'.0;\nkernel void '+name+'(device float *out [[buffer(0)]]) { out[0]=shared_constant; }\n'
   data,_,functions=m.compile_msl(source,object_only=True);modules.append(data);entries.extend(functions)
  result=m.link_msl_objects(modules,entries)
  with tempfile.TemporaryDirectory() as td:
   lib=Path(td)/'constants.metallib';spv=Path(td)/'constants.spv';lib.write_bytes(result)
   r=subprocess.run([os.environ['FL_METAL_IRTIME'],str(lib)],env=dict(os.environ,IRTIME_OUT=str(spv)),capture_output=True,text=True,check=True)
   self.assertIn('functions=2',r.stdout,r.stderr)
   r=subprocess.run(['spirv-val','--target-env','vulkan1.3',str(spv)],capture_output=True,text=True)
   self.assertEqual(r.returncode,0,r.stderr)
 def test_resource_wrapper_arguments_are_lowered_before_calls(self):
  source=(root/'tests/separate/resource-helper.metal').read_text()
  data,_,entries=m.compile_msl(source,object_only=True)
  result=m.link_msl_objects([data],entries)
  with tempfile.TemporaryDirectory() as td:
   lib=Path(td)/'resource-helper.metallib';spv=Path(td)/'resource-helper.spv';lib.write_bytes(result)
   r=subprocess.run([os.environ['FL_METAL_IRTIME'],str(lib)],env=dict(os.environ,IRTIME_OUT=str(spv)),capture_output=True,text=True,check=True)
   self.assertIn('functions=1',r.stdout,r.stderr)
   r=subprocess.run(['spirv-val','--target-env','vulkan1.3',str(spv)],capture_output=True,text=True)
   self.assertEqual(r.returncode,0,r.stderr)
if __name__=='__main__':unittest.main()
