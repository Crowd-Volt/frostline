#!/usr/bin/env python3
"""Compile supplied private baselines locally; never embed source inputs in this runner."""
import argparse,concurrent.futures,hashlib,json,os,re,shlex,subprocess
from pathlib import Path
p=argparse.ArgumentParser();p.add_argument('--baseline',type=Path);p.add_argument('--output',type=Path,required=True);p.add_argument('--checker',type=Path,required=True);a=p.parse_args()
root=Path(__file__).resolve().parents[1];a.output.mkdir(parents=True,exist_ok=True)
flags=shlex.split(subprocess.check_output(['llvm-config-19','--cxxflags'],text=True))
plugin=a.output/'flmsl-plugin.so'
subprocess.run(['clang++-19','-shared','-fPIC','-O2',*flags,str(root/'flmsl-plugin.cpp'),'-o',str(plugin)],check=True)
env=dict(os.environ,FLMSL_PLUGIN=str(plugin))
def compile_one(pair):
 index,row=pair;dest=a.output/str(index);dest.mkdir(exist_ok=True)
 r=subprocess.run(['python3','-B',str(root/'flmslc.py'),'compile',row['source'],str(dest/'output.metallib')],env=env,capture_output=True,text=True,timeout=120)
 (dest/'compile.log').write_text(r.stdout+r.stderr)
 sha=hashlib.sha256((dest/'output.metallib').read_bytes()).hexdigest() if r.returncode==0 else None
 text=r.stdout+r.stderr
 diagnostic=next((line.rsplit('error:',1)[-1].strip() for line in text.splitlines() if 'error:' in line),next((line.strip() for line in reversed(text.splitlines()) if 'CompileError:' in line),''))
 diagnostic=re.sub(r'/tmp/[^/\s]+/','WORK/',diagnostic)
 identical=sha==row.get('sha256') and (sha is not None or diagnostic==row.get('diagnostic'))
 result=dict(index=index,identical=identical,compiled=r.returncode==0,sha256=sha,diagnostic=diagnostic)
 if r.returncode==0 and (row.get('fixture') or not identical):
  spv=dest/'output.spv'
  check=subprocess.run([str(a.checker),str(dest/'output.metallib')],env=dict(env,IRTIME_OUT=str(spv)),capture_output=True,text=True,timeout=120)
  (dest/'translate.log').write_text(check.stdout+check.stderr)
  count=re.search(r'functions=(\d+)',check.stdout)
  info=json.loads(r.stdout.strip().splitlines()[-1]);expected=len(info['entries'])
  result['translated']=int(count[1]) if count else 0;result['expected']=expected
  val=subprocess.run(['spirv-val','--target-env','vulkan1.3',str(spv)],capture_output=True,text=True,timeout=120)
  (dest/'validate.log').write_text(val.stdout+val.stderr)
  result['valid']=val.returncode==0 and result['translated']==expected
 return result
baseline=json.loads(a.baseline.read_text()) if a.baseline else []
with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:rows=list(pool.map(compile_one,enumerate(baseline)))
fixtures=[dict(source=str(f),fixture=True) for f in sorted(root.joinpath('tests').glob('*.metal'))]
with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:tests=list(pool.map(compile_one,enumerate(fixtures,start=10000)))
(a.output/'results.json').write_text(json.dumps(dict(baseline=rows,fixtures=tests),indent=2)+'\n')
summary=dict(baseline=len(rows),identical=sum(r['identical'] for r in rows),changed=sum(not r['identical'] for r in rows),fixtures=len(tests),fixtures_valid=sum(r.get('valid',False) for r in tests))
print(json.dumps(summary))
raise SystemExit(0 if summary['changed']==0 and summary['fixtures']==summary['fixtures_valid'] else 1)
