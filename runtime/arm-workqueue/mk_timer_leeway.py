#!/usr/bin/env python3
"""Mach timers armed with leeway: mk_timer_arm_leeway with flags 0, MK_TIMER_CRITICAL and a passed deadline arms the timer and its expiry message arrives no earlier than the deadline; no CA or UI credit."""
import importlib.util
from pathlib import Path
HERE=Path(__file__).resolve().parent
s=importlib.util.spec_from_file_location('runner',HERE.parent/'arm-cpu-query/probe.py');r=importlib.util.module_from_spec(s);s.loader.exec_module(r)
def verify(executions):
 for row in executions:
  nonce=row['nonce'];out=row['stdout']
  for case in ('normal','critical','past'):
   assert out.count(f'mk-timer-leeway nonce={nonce} case={case} armed=1 delivered=1\n')==1
  assert out.count(f'mk-timer-leeway-complete nonce={nonce} cases=3\n')==1
 return {'executions':len(executions),'scope':__doc__}
if __name__=='__main__':raise SystemExit(r.main(here=HERE,sources=('mk_timer_leeway.c',),entrypoint='mk_timer_leeway.py',private=r.LAB/'arm-workqueue',scope=__doc__,verify_executions=verify))
