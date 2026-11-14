import importlib.util, os, re, shutil, struct, subprocess, tempfile, unittest
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
@unittest.skipUnless(os.environ.get('FLMSL_PLUGIN') and os.environ.get('FL_METAL_IRTIME') and shutil.which('spirv-val'),'requires LLVM 19 plugin, Iridium and spirv-val')
class DepthRead(unittest.TestCase):
 def test_scalar_reads_and_four_lane_gathers_forward_values_and_validate(self):
  sp=importlib.util.spec_from_file_location('depth_compiler',ROOT/'flmslc.py');m=importlib.util.module_from_spec(sp);sp.loader.exec_module(m)
  for filename,name,value in [('depth-read.metal','depthRead',60.25),('depth-gather.metal','depthGather',85.0)]:
   with self.subTest(filename=filename),tempfile.TemporaryDirectory() as td:
    p=Path(td);data,_,_=m.compile_msl((ROOT/'tests'/filename).read_text(),keep=str(p/'compile'));(p/'out.metallib').write_bytes(data)
    check=subprocess.run([os.environ['FL_METAL_IRTIME'],str(p/'out.metallib')],env=dict(os.environ,IRTIME_OUT=str(p/'out.spv')),capture_output=True,text=True);self.assertEqual(check.returncode,0,check.stderr);self.assertIn('functions=1',check.stdout);self.assertIn('out=ok',check.stdout)
    subprocess.run(['spirv-val','--target-env','vulkan1.3',str(p/'out.spv')],check=True,capture_output=True)
    ir=(p/'compile/air.ll').read_text();ir=re.sub(r'^target triple = .*$','target triple = "spir64-unknown-unknown"',ir,flags=re.M)
    mocks={
     'air.read_texture_2d.v4f32':'define <4 x float> @air.read_texture_2d.v4f32(ptr addrspace(1) %t, <2 x i32> %coord, i32 %lod) { ret <4 x float> <float 0.25,float 2.0,float 3.0,float 4.0> }',
     'air.get_width_texture_2d':'define i32 @air.get_width_texture_2d(ptr addrspace(1) %t, i32 %lod) {ret i32 37}',
     'air.get_height_texture_2d':'define i32 @air.get_height_texture_2d(ptr addrspace(1) %t, i32 %lod) {ret i32 23}',
     'air.gather_texture_2d.v4f32':'define <4 x float> @air.gather_texture_2d.v4f32(ptr addrspace(1) %t, ptr addrspace(2) %s, <2 x float> %c, i1 %norm, <2 x i32> %offset, i32 %component, i32 %flags) {ret <4 x float> <float 1.0,float 2.0,float 4.0,float 8.0>}'
    }
    for symbol,body in mocks.items():ir=re.sub(r'^declare[^\n]*@'+re.escape(symbol)+r'[^\n]*$',body,ir,flags=re.M)
    ir+='\n@image = internal addrspace(1) global i8 0\n@result = internal addrspace(1) global float 0.0\ndefine i32 @depth_probe() {\n call void @'+name+'(ptr addrspace(1) @image, ptr addrspace(1) @result)\n %r = load float, ptr addrspace(1) @result\n %bits = bitcast float %r to i32\n ret i32 %bits\n}\n'
    (p/'probe.ll').write_text(ir);result=subprocess.run(['opt-19','-S','-passes=default<O2>',str(p/'probe.ll'),'-o','-'],capture_output=True,text=True);self.assertEqual(result.returncode,0,result.stderr)
    expected=struct.unpack('<I',struct.pack('<f',value))[0];self.assertRegex(result.stdout,r'define (?:noundef )?i32 @depth_probe\(\)[^{]*\{[^}]*ret i32 '+str(expected))
 def test_writable_depth_textures_are_rejected(self):
  sp=importlib.util.spec_from_file_location('depth_compiler',ROOT/'flmslc.py');m=importlib.util.module_from_spec(sp);sp.loader.exec_module(m)
  for access in ('write','read_write'):
   with self.subTest(access=access),self.assertRaisesRegex(m.CompileError,'depth textures require sample or read access'):
    m.compile_msl('#include <metal_stdlib>\nusing namespace metal; kernel void badDepth(depth2d<float, access::'+access+'> image [[texture(0)]], device uint*out [[buffer(0)]]) {out[0]=image.get_width();}')
