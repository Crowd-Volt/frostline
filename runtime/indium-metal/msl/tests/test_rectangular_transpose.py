import importlib.util, os, re, shutil, struct, subprocess, tempfile, unittest
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
@unittest.skipUnless(os.environ.get('FLMSL_PLUGIN') and os.environ.get('FL_METAL_IRTIME') and shutil.which('spirv-val'),'requires LLVM 19 plugin, Iridium and spirv-val')
class RectangularTranspose(unittest.TestCase):
 def test_six_rectangular_shapes_have_correct_values_and_validate(self):
  sp=importlib.util.spec_from_file_location('matrix_compiler',ROOT/'flmslc.py');m=importlib.util.module_from_spec(sp);sp.loader.exec_module(m)
  for c,r in [(c,r) for c in (2,3,4) for r in (2,3,4) if c!=r]:
   with self.subTest(columns=c,rows=r),tempfile.TemporaryDirectory() as td:
    p=Path(td);values=','.join(str(i) for i in range(1,c*r+1))
    src=f'#include <metal_stdlib>\nusing namespace metal; kernel void transposeValue(device float*out [[buffer(0)]]) {{float{c}x{r} a=float{c}x{r}({values});float{r}x{c} b=transpose(a);out[0]=b[0][1]+10.0f*b[{r-2}][{c-1}];}}'
    data,_,_=m.compile_msl(src,keep=str(p/'compile'));(p/'out.metallib').write_bytes(data)
    check=subprocess.run([os.environ['FL_METAL_IRTIME'],str(p/'out.metallib')],env=dict(os.environ,IRTIME_OUT=str(p/'out.spv')),capture_output=True,text=True);self.assertEqual(check.returncode,0,check.stderr);self.assertIn('functions=1',check.stdout);self.assertIn('out=ok',check.stdout)
    subprocess.run(['spirv-val','--target-env','vulkan1.3',str(p/'out.spv')],check=True,capture_output=True)
    ir=(p/'compile/air.ll').read_text();ir=re.sub(r'^target triple = .*$','target triple = "spir64-unknown-unknown"',ir,flags=re.M)
    ir+='\n@result = internal addrspace(1) global float 0.0\ndefine i32 @transpose_probe() {\n call void @transposeValue(ptr addrspace(1) @result)\n %r = load float, ptr addrspace(1) @result\n %bits = bitcast float %r to i32\n ret i32 %bits\n}\n'
    (p/'probe.ll').write_text(ir);result=subprocess.run(['opt-19','-S','-passes=default<O2>',str(p/'probe.ll'),'-o','-'],capture_output=True,text=True);self.assertEqual(result.returncode,0,result.stderr)
    expected=struct.unpack('<I',struct.pack('<f',(r+1)+10*(c*r-1)))[0]
    self.assertRegex(result.stdout,r'define (?:noundef )?i32 @transpose_probe\(\)[^{]*\{[^}]*ret i32 '+str(expected))
