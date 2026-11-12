import os,shlex,subprocess,tempfile,unittest
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
@unittest.skipUnless(os.environ.get('FLMSL_PLUGIN') and os.environ.get('FL_METAL_IRTIME'),'requires LLVM 19 development tools')
class DiagnosticMergerBuild(unittest.TestCase):
 def test_source_builds_and_clang_loads_merged_warnings(self):
  from serialized_diagnostics import read
  with tempfile.TemporaryDirectory() as td:
   work=Path(td);tool=work/'merge-diagnostics'
   flags=shlex.split(subprocess.check_output(['llvm-config-19','--cxxflags'],text=True));libraries=shlex.split(subprocess.check_output(['llvm-config-19','--ldflags','--libs','support','--system-libs'],text=True))
   result=subprocess.run(['clang++-19',*flags,'-fexceptions',str(ROOT/'merge-diagnostics.cpp'),*libraries,'-o',str(tool)],capture_output=True,text=True)
   self.assertEqual(result.returncode,0,result.stderr)
   diagnostics=[]
   for i in range(2):
    source=work/(str(i)+'.cpp');source.write_text('#warning marker_'+str(i)+'\nint x;\n');dia=work/(str(i)+'.dia');diagnostics.append(str(dia))
    subprocess.run(['clang-19','-E',str(source),'-serialize-diagnostics',str(dia)],capture_output=True,check=True)
   subprocess.run([str(tool),str(work/'combined.dia'),*diagnostics],check=True)
   rows=read(work/'combined.dia');self.assertEqual([r['message'] for r in rows],['marker_0','marker_1']);self.assertEqual([r['file'] for r in rows],[str(work/'0.cpp'),str(work/'1.cpp')])
