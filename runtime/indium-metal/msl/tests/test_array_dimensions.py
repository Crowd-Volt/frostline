import importlib.util, os, re, shutil, subprocess, tempfile, unittest
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
@unittest.skipUnless(os.environ.get('FLMSL_PLUGIN') and os.environ.get('FL_METAL_IRTIME') and shutil.which('spirv-val'),'requires LLVM 19 plugin, Iridium and spirv-val')
class ArrayDimensions(unittest.TestCase):
 def test_queries_validate_for_each_access_and_forward_dimensions(self):
  sp=importlib.util.spec_from_file_location('array_compiler',ROOT/'flmslc.py');m=importlib.util.module_from_spec(sp);sp.loader.exec_module(m)
  for access in ('sample','read','write','read_write'):
   with self.subTest(access=access),tempfile.TemporaryDirectory() as td:
    p=Path(td);src=(ROOT/'tests/array-dimensions.metal').read_text().replace('access::write','access::'+access)
    data,_,_=m.compile_msl(src,keep=str(p/'compile'));(p/'out.metallib').write_bytes(data)
    check=subprocess.run([os.environ['FL_METAL_IRTIME'],str(p/'out.metallib')],env=dict(os.environ,IRTIME_OUT=str(p/'out.spv')),capture_output=True,text=True);self.assertEqual(check.returncode,0,check.stderr);self.assertIn('functions=1',check.stdout);self.assertIn('out=ok',check.stdout)
    subprocess.run(['spirv-val','--target-env','vulkan1.3',str(p/'out.spv')],check=True,capture_output=True)
    asm=subprocess.check_output(['spirv-dis',str(p/'out.spv')],text=True);self.assertIn('OpImageQuerySize',asm)
    ir=(p/'compile/air.ll').read_text();ir=re.sub(r'^target triple = .*$','target triple = "spir64-unknown-unknown"',ir,flags=re.M)
    for name,value in [('width',37),('height',23)]:
     ir,n=re.subn(r'^declare[^\n]*@air.get_'+name+r'_texture_2d[^\n]*$',f'define i32 @air.get_{name}_texture_2d(ptr addrspace(1) %tex, i32 %lod) {{ret i32 {value}}}',ir,flags=re.M);self.assertEqual(n,1)
    ir+='\n@image = internal addrspace(1) global i8 0\n@result = internal addrspace(1) global i32 0\ndefine i32 @query_probe() {\n call void @arrayDimensions(ptr addrspace(1) @image, ptr addrspace(1) @result)\n %r = load i32, ptr addrspace(1) @result\n ret i32 %r\n}\n'
    (p/'probe.ll').write_text(ir);result=subprocess.run(['opt-19','-S','-passes=default<O2>',str(p/'probe.ll'),'-o','-'],capture_output=True,text=True);self.assertEqual(result.returncode,0,result.stderr)
    self.assertRegex(result.stdout,r'define (?:noundef )?i32 @query_probe\(\)[^{]*\{[^}]*ret i32 2337')
