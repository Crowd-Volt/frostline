#!/usr/bin/env python3
"""Workloop burst live threads: 300 distinct workloops each run a short block, twice; the Linux task count (/proc/self/task) peaks at most 120 and settles within 1s to at most 40 above baseline; no UI/Hermes credit."""
import importlib.util
from pathlib import Path
HERE=Path(__file__).resolve().parent
s=importlib.util.spec_from_file_location('runner',HERE.parent/'arm-cpu-query/probe.py');r=importlib.util.module_from_spec(s);s.loader.exec_module(r)
def verify(executions):
 for row in executions:
  nonce=row['nonce'];out=row['stdout']
  assert out.count(f'workloop-burst-live-complete nonce={nonce} loops=300 rounds=2 peak-above-baseline-at-most=120 settled-above-baseline-at-most=40\n')==1
  assert out.count(f'workloop-burst-live nonce={nonce} ')==2
 return {'executions':len(executions),'scope':__doc__}
if __name__=='__main__':raise SystemExit(r.main(here=HERE,sources=('workloop_burst_live.c',),entrypoint='workloop_burst_live.py',private=r.LAB/'arm-workqueue',scope=__doc__,verify_executions=verify))
