#!/usr/bin/env python3
"""Workloop idle live threads: 200 workloops each run a block, the Linux task count (/proc/self/task) after the work drains is at most 80 above baseline, twice; no UI/Hermes credit."""
import importlib.util
from pathlib import Path
HERE=Path(__file__).resolve().parent
s=importlib.util.spec_from_file_location('runner',HERE.parent/'arm-cpu-query/probe.py');r=importlib.util.module_from_spec(s);s.loader.exec_module(r)
def verify(executions):
 for row in executions:
  nonce=row['nonce'];out=row['stdout']
  assert out.count(f'workloop-idle-proc-complete nonce={nonce} loops=200 rounds=2 idle-above-baseline-at-most=80\n')==1
  assert out.count(f'workloop-idle-proc nonce={nonce} ')==2
 return {'executions':len(executions),'scope':__doc__}
if __name__=='__main__':raise SystemExit(r.main(here=HERE,sources=('workloop_idle_proc.c',),entrypoint='workloop_idle_proc.py',private=r.LAB/'arm-workqueue',scope=__doc__,verify_executions=verify))
