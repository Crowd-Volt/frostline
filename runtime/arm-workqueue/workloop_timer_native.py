#!/usr/bin/env python3
"""Actual app-shaped one-shot continuous-time workloop timers, data arena, rearm and cancellation; suspend/power parity unpassed."""
import importlib.util
from pathlib import Path
HERE=Path(__file__).resolve().parent
s=importlib.util.spec_from_file_location('runner',HERE.parent/'arm-cpu-query/probe.py');r=importlib.util.module_from_spec(s);s.loader.exec_module(r)
def verify(executions):
 for row in executions:
  nonce=row['nonce'];out=row['stdout']
  assert f'native-timer-complete nonce={nonce} real-expiries=3 rearm=1 unknown-modifier-refused=1 cancel-no-event=1 data-arena-unchanged=1' in out
  assert out.count(f'native-timer-delivery nonce={nonce} ')==3
  for line in out.splitlines():
   if line.startswith(f'native-timer-delivery nonce={nonce} '):
    assert ' xflags=0 ' in line and ' fflags=198 ' in line
    assert not (int(line.split(' flags=')[1].split()[0],16)&0xc000)
 return {'real_expiries':3,'scope':__doc__}
if __name__=='__main__':raise SystemExit(r.main(here=HERE,sources=('workloop_timer_native.c',),entrypoint='workloop_timer_native.py',private=r.LAB/'arm-workqueue',scope=__doc__,verify_executions=verify))
