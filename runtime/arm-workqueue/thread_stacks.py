#!/usr/bin/env python3
"""Thread stacks: pthread_get_stackaddr_np/stacksize_np ranges are mapped (mincore), requested attribute sizes honoured, and every thread kind (main, pthread default/2MiB/8MiB, dispatch worker) has the alternate signal stack Darling sigexc needs; no UI/Hermes credit."""
import importlib.util
from pathlib import Path
HERE=Path(__file__).resolve().parent
s=importlib.util.spec_from_file_location('runner',HERE.parent/'arm-cpu-query/probe.py');r=importlib.util.module_from_spec(s);s.loader.exec_module(r)
def verify(executions):
 for row in executions:
  nonce=row['nonce'];out=row['stdout']
  assert out.count(f'thread-stacks-complete nonce={nonce} cases=5 reported-ranges-mapped=5 requested-sizes-honoured=2 altstacks=5\n')==1
  assert out.count(f'thread-stacks-case nonce={nonce} ')==5
 return {'executions':len(executions),'scope':__doc__}
if __name__=='__main__':raise SystemExit(r.main(here=HERE,sources=('thread_stacks.c',),entrypoint='thread_stacks.py',private=r.LAB/'arm-workqueue',scope=__doc__,verify_executions=verify))
