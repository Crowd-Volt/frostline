import importlib.util,os,subprocess,tempfile,unittest
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
s=importlib.util.spec_from_file_location('barrier_compiler',ROOT/'flmslc.py');m=importlib.util.module_from_spec(s);s.loader.exec_module(m)
class WorkgroupBarrier(unittest.TestCase):
 def test_shared_scratch_barrier_translates_with_workgroup_semantics(self):
  source='#include <metal_stdlib>\nusing namespace metal;\nstruct Scratch{uint values[16];};\nkernel void neighbour(device uint*out [[buffer(0)]],uint lane [[thread_index_in_threadgroup]],threadgroup Scratch&scratch){scratch.values[lane]=lane;metal::threadgroup_barrier(metal::mem_flags::mem_threadgroup);out[lane]=scratch.values[(lane+1)%16];}\n'
  with tempfile.TemporaryDirectory() as td:
   d=Path(td);data,_,_=m.compile_msl(source,keep=str(d/'compile'));(d/'out.metallib').write_bytes(data)
   r=subprocess.run([os.environ['FL_METAL_IRTIME'],str(d/'out.metallib')],env=dict(os.environ,IRTIME_OUT=str(d/'out.spv')),capture_output=True,text=True)
   self.assertEqual(r.returncode,0,r.stderr);self.assertIn('functions=1',r.stdout,r.stderr);self.assertIn('out=ok',r.stdout)
   v=subprocess.run(['spirv-val','--target-env','vulkan1.3',str(d/'out.spv')],capture_output=True,text=True);self.assertEqual(v.returncode,0,v.stderr)
   ir=(d/'compile/air.ll').read_text();self.assertIn('call void @air.wg.barrier(i32',ir);self.assertIn('convergent',ir)
   asm=subprocess.check_output(['spirv-dis',str(d/'out.spv')],text=True)
   self.assertIn('OpControlBarrier',asm);self.assertIn('264',asm)
