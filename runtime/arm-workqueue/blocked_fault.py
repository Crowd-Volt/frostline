#!/usr/bin/env python3
"""Direct blocked genuine fault (negative control): the fixture, launched directly by mldr, installs its own SIGSEGV handler, blocks SIGSEGV, prints its armed marker and loads from address 16; it must die by signal 11 without the handler. The probe record keeps the raw fatal exit; blocked_fault_verdict.verify gives the outer verdict. No fork/spawn, mode-off, queued-signal, app, UI or input credit."""
import contextlib,importlib.util,io,json,resource,sys
from pathlib import Path
HERE=Path(__file__).resolve().parent
s=importlib.util.spec_from_file_location('runner',HERE.parent/'arm-cpu-query/probe.py');r=importlib.util.module_from_spec(s);s.loader.exec_module(r)
v=importlib.util.spec_from_file_location('blocked_fault_verdict',HERE/'blocked_fault_verdict.py');verdict=importlib.util.module_from_spec(v);v.loader.exec_module(verdict)
if __name__=='__main__':
    # Only this controller and the processes it starts: the fixture is meant to die by SIGSEGV.
    resource.setrlimit(resource.RLIMIT_CORE,(0,0))
    out=io.StringIO()
    with contextlib.redirect_stdout(out):
        r.main(here=HERE,sources=('blocked_fault.c',),entrypoint='blocked_fault.py',private=r.LAB/'arm-workqueue',scope=__doc__)
    text=out.getvalue();sys.stdout.write(text)
    run=Path(text.splitlines()[0].strip());record=json.loads((run/'result.json').read_text())
    assert record['nonce'] and len(record.get('executions',[]))==1,'fixture did not execute'
    row=record['executions'][0];step=[x for x in record['steps'] if x['name']=='execute'][0]
    outer=verdict.verify(nonce=row['nonce'],returncode=row['exit'],stdout=row['stdout'],timed_out=bool(step.get('timed_out')))
    outer.update(verdict_source_sha256=__import__('hashlib').sha256((HERE/'blocked_fault_verdict.py').read_bytes()).hexdigest(),run=str(run),probe_record_passed=record.get('passed'),fixture_exit=row['exit'],core_record=record['core_record'],core_record_sha256=record['core_record_sha256'],sources=record['sources'])
    (run/'blocked-fault-verdict.json').write_text(json.dumps(outer,indent=2)+'\n')
    print(json.dumps({k:outer[k] for k in ('kind','passed','checks','raw_returncode')}))
    raise SystemExit(0 if outer['passed'] else 1)
