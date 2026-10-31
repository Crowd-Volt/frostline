#!/usr/bin/env python3
"""TLV with signals blocked: a thread-local read succeeds and the thread's own signal mask reads back unchanged with all signals blocked on the main thread, in a thread created blocked, and in a handler with a full sa_mask; no UI/Hermes credit."""
import importlib.util
from pathlib import Path
HERE=Path(__file__).resolve().parent
s=importlib.util.spec_from_file_location('runner',HERE.parent/'arm-cpu-query/probe.py');r=importlib.util.module_from_spec(s);s.loader.exec_module(r)
def verify(executions):
 for row in executions:
  nonce=row['nonce'];out=row['stdout']
  assert out.count(f'tlv-blocked-complete nonce={nonce} cases=4 mask-preserved=1\n')==1
  assert out.count(f'tlv-blocked-begin nonce={nonce} ')==4
 return {'executions':len(executions),'scope':__doc__}
if __name__=='__main__':raise SystemExit(r.main(here=HERE,sources=('tlv_blocked_signals.c',),entrypoint='tlv_blocked_signals.py',private=r.LAB/'arm-workqueue',scope=__doc__,verify_executions=verify))
