#!/usr/bin/env python3
"""Workloop slots: three waves of 360 workloops (1080, beyond the shim's 1024 records) each complete and idle while all stay alive (distinct ids); no UI/Hermes credit."""
import importlib.util
from pathlib import Path
HERE=Path(__file__).resolve().parent
s=importlib.util.spec_from_file_location('runner',HERE.parent/'arm-cpu-query/probe.py');r=importlib.util.module_from_spec(s);s.loader.exec_module(r)
def verify(executions):
 for row in executions:
  nonce=row['nonce'];out=row['stdout']
  assert out.count(f'workloop-slots-complete nonce={nonce} waves=3 workloops=1080\n')==1
  assert out.count(f'workloop-slots-wave nonce={nonce} ')==3
 return {'executions':len(executions),'scope':__doc__}
if __name__=='__main__':raise SystemExit(r.main(here=HERE,sources=('workloop_slots.c',),entrypoint='workloop_slots.py',private=r.LAB/'arm-workqueue',scope=__doc__,verify_executions=verify))
