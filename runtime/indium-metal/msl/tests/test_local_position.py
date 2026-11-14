import importlib.util, os, re, shutil, subprocess, tempfile, unittest
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
@unittest.skipUnless(os.environ.get('FLMSL_PLUGIN') and os.environ.get('FL_METAL_IRTIME') and shutil.which('spirv-val'), 'requires LLVM 19 plugin, Iridium and spirv-val')
class LocalPosition(unittest.TestCase):
    def test_local_coordinates_reach_the_output(self):
        sp = importlib.util.spec_from_file_location('local_compiler', ROOT/'flmslc.py')
        m = importlib.util.module_from_spec(sp); sp.loader.exec_module(m)
        with tempfile.TemporaryDirectory() as td:
            p=Path(td); data,_,_=m.compile_msl((ROOT/'tests/local-position.metal').read_text(),keep=str(p/'compile'))
            (p/'out.metallib').write_bytes(data)
            check=subprocess.run([os.environ['FL_METAL_IRTIME'],str(p/'out.metallib')],env=dict(os.environ,IRTIME_OUT=str(p/'out.spv')),capture_output=True,text=True)
            self.assertEqual(check.returncode,0,check.stderr);self.assertIn('out=ok',check.stdout);self.assertIn('functions=1',check.stdout)
            subprocess.run(['spirv-val','--target-env','vulkan1.3',str(p/'out.spv')],check=True,capture_output=True)
            asm=subprocess.check_output(['spirv-dis',str(p/'out.spv')],text=True);self.assertIn('LocalInvocationId',asm)
            ir=(p/'compile/air.ll').read_text();self.assertIn('!"air.thread_position_in_threadgroup"',ir)
            ir=re.sub(r'^target triple = .*$', 'target triple = "spir64-unknown-unknown"',ir,flags=re.M)
            ir+='\n@local_result = internal addrspace(1) global i32 0\ndefine i32 @value_probe() {\n call void @localPosition(ptr addrspace(1) @local_result, <3 x i32> <i32 3, i32 5, i32 7>)\n %r = load i32, ptr addrspace(1) @local_result\n ret i32 %r\n}\n'
            (p/'probe.ll').write_text(ir)
            result=subprocess.run(['opt-19','-S','-passes=default<O2>',str(p/'probe.ll'),'-o','-'],capture_output=True,text=True)
            self.assertEqual(result.returncode,0,result.stderr)
            self.assertRegex(result.stdout,r'define (?:noundef )?i32 @value_probe\(\)[^{]*\{[^}]*ret i32 1887')
