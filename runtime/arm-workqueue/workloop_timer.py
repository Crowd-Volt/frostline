#!/usr/bin/env python3
"""Actual public dispatch timer deadlines/rearm/cancellation on a workloop; no suspend, power policy or UI parity claim."""
import importlib.util
from pathlib import Path
HERE=Path(__file__).resolve().parent
s=importlib.util.spec_from_file_location('runner',HERE.parent/'arm-cpu-query/probe.py');r=importlib.util.module_from_spec(s);s.loader.exec_module(r)
def verify(executions):
 for row in executions:
  nonce=row['nonce'];out=row['stdout']
  assert f'workloop-timer-complete nonce={nonce} callbacks=2 rearm=1 cancellation=1 pending-cancel=1 no-early-delivery=1' in out
  assert out.count(f'workloop-timer-callback nonce={nonce} ')==2
  assert f'workloop-timer-arm nonce={nonce} index=2 delay_ns=200000000' in out
 return {'callbacks':2,'rearm':True,'cancellation':True,'pending_cancel':True,'scope':__doc__}
if __name__=='__main__':raise SystemExit(r.main(here=HERE,sources=('workloop_timer.c',),entrypoint='workloop_timer.py',private=r.LAB/'arm-workqueue',scope=__doc__,verify_executions=verify))
