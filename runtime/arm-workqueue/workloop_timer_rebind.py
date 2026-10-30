#!/usr/bin/env python3
"""Real ordinary timer udata replacement and expiry/reuse, with bounded refusal."""
import importlib.util
from pathlib import Path
HERE=Path(__file__).resolve().parent
s=importlib.util.spec_from_file_location('runner',HERE.parent/'arm-cpu-query/probe.py');r=importlib.util.module_from_spec(s);s.loader.exec_module(r)
def verify(executions):
 for row in executions:
  nonce=row['nonce'];out=row['stdout']
  assert f'timer-rebind-complete nonce={nonce} actual-expiries=2 current-udata=1 expired-reuse=1 specific-refused=1 cancellation=1 arena-unchanged=1' in out
  assert out.count(f'timer-rebind-delivery nonce={nonce} ')==2
  for line in out.splitlines():
   if line.startswith(f'timer-rebind-delivery nonce={nonce} '):
    assert ' xflags=0 ' in line and ' fflags=198 ' in line
    assert not (int(line.split(' flags=')[1].split()[0],16)&0xc000)
 return {'real_expiries':2,'ordinary_udata_replacement':True,'specific_multiplexing_refused':True,'scope':__doc__}
if __name__=='__main__':raise SystemExit(r.main(here=HERE,sources=('workloop_timer_rebind.c',),entrypoint='workloop_timer_rebind.py',private=r.LAB/'arm-workqueue',scope=__doc__,verify_executions=verify))
