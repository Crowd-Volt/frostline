#!/usr/bin/env python3
"""Bounded owned Linux tests of exact production semaphore functions; no Apple execution."""
import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import platform
import resource
import secrets
import shutil
import subprocess
import time

HERE=Path(__file__).resolve().parent
def sha(path):return hashlib.sha256(Path(path).read_bytes()).hexdigest()

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--production-source',type=Path,required=True)
    args=parser.parse_args()
    assert platform.system()=='Linux' and platform.machine()=='aarch64'
    resource.setrlimit(resource.RLIMIT_CORE,(0,0))
    resource.setrlimit(resource.RLIMIT_AS,(1073741824,1073741824))
    os.sched_setaffinity(0,{4,5});os.umask(0o077)
    spec=importlib.util.spec_from_file_location('workspace',HERE.parent/'arm-cpu-query/workspace.py')
    workspace=importlib.util.module_from_spec(spec);spec.loader.exec_module(workspace)
    run=workspace.output_root()/'arm-workqueue/diagnostics'/('semaphore-'+time.strftime('%Y%m%dT%H%M%SZ',time.gmtime())+'-'+secrets.token_hex(3))
    run.mkdir(parents=True);print(run,flush=True)
    record={'kind':'owned-Linux-production-semaphore-tests','passed':False,'Apple_execution':False}
    try:
        inputs=json.loads((HERE/'inputs.json').read_text())
        expected=next(x['after_sha256']for x in inputs['source_headers']if x['path'].endswith('/workq_kernreturn.c'))
        assert sha(args.production_source)==expected,'production source hash differs'
        text=args.production_source.read_text();parts=[]
        for name in ('int sem_down','void sem_up'):
            start=text.index(name);end=text.index('\n}',start)+2;parts.append(text[start:end])
        include=run/'production-semaphore.inc';include.write_text('\n'.join(parts)+'\n')
        source=HERE/'semaphore_stress.c';cc=Path(shutil.which('cc')).resolve()
        record.update(production_source={'path':str(args.production_source),'sha256':expected},
                      extracted_sha256=sha(include),helper_sha256=sha(source),
                      compiler={'path':str(cc),'sha256':sha(cc)},
                      scope='Exact production functions with explicit ordinary Linux syscall shims; algorithm checks, not Darwin ABI or app qualification.')
        commands=[('compile',[str(cc),'-std=gnu11','-O2','-pthread','-Wall','-Wextra','-Wno-unused-function','-I',str(run),str(source),'-o',str(run/'probe')],90),
                  ('execute',[str(run/'probe')],25)]
        record['steps']=[]
        for name,argv,timeout in commands:
            start=time.monotonic()
            with(run/(name+'.stdout')).open('xb')as out,(run/(name+'.stderr')).open('xb')as err:
                result=subprocess.run(argv,stdout=out,stderr=err,timeout=timeout)
            record['steps'].append({'name':name,'argv':argv,'exit':result.returncode,'seconds':time.monotonic()-start})
            assert result.returncode==0,name+' failed'
        record['passed']='semaphore-complete checks=15 handoffs=1000000' in (run/'execute.stdout').read_text()
        assert sha(args.production_source)==expected,'production source changed'
    except Exception as error:record['error']=repr(error)
    (run/'receipt.json').write_text(json.dumps(record,indent=2)+'\n')
    print(json.dumps(record),flush=True);return 0 if record['passed']else 1
if __name__=='__main__':raise SystemExit(main())
