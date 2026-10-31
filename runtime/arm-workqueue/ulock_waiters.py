#!/usr/bin/env python3
"""__ulock_wait returns the waiters still on the address (pinned sys_ulock.c ulock_wait_cleanup): unfair-lock single waiter 0, two compare-and-wait waiters 1 then 0, stale value 0, timeout -ETIMEDOUT under ULF_NO_ERRNO; no UI/QoS/turnstile-parity credit."""
import importlib.util
from pathlib import Path
HERE=Path(__file__).resolve().parent
s=importlib.util.spec_from_file_location('runner',HERE.parent/'arm-cpu-query/probe.py');r=importlib.util.module_from_spec(s);s.loader.exec_module(r)
def verify(executions):
 for row in executions:
  nonce=row['nonce'];out=row['stdout']
  assert out.count(f'ulock-waiters-complete nonce={nonce} cases=4 unfair-single=0 two-waiters=1,0 stale=0 timeout=-ETIMEDOUT\n')==1
  assert out.count(f'ulock-waiters-case nonce={nonce} ')==4
 return {'executions':len(executions),'scope':__doc__}
if __name__=='__main__':raise SystemExit(r.main(here=HERE,sources=('ulock_waiters.c',),entrypoint='ulock_waiters.py',private=r.LAB/'arm-workqueue',scope=__doc__,verify_executions=verify))
