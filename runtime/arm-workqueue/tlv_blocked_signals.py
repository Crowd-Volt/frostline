#!/usr/bin/env python3
"""TLV with signals blocked: a thread-local read succeeds and the thread's own signal mask reads back unchanged with all signals blocked on the main thread, in a thread created blocked, and in a handler with a full sa_mask; a genuine fault while SIGSEGV is blocked ends a spawned child of the same executable by SIGSEGV without its handler; no UI/Hermes credit."""
import importlib.util
from pathlib import Path
HERE=Path(__file__).resolve().parent
s=importlib.util.spec_from_file_location('runner',HERE.parent/'arm-cpu-query/probe.py');r=importlib.util.module_from_spec(s);s.loader.exec_module(r)
def verify(executions):
 for row in executions:
  nonce=row['nonce'];out=row['stdout']
  assert out.count(f'tlv-blocked-complete nonce={nonce} cases=5 mask-preserved=1 blocked-fault-default=1\n')==1
  assert out.count(f'tlv-blocked-begin nonce={nonce} ')==5
  assert out.count(f'tlv-blocked-fault-child nonce={nonce} begin\n')==1
  assert out.count(f'tlv-blocked-fault-child nonce={nonce} armed-handler=1 blocked=1 address=16\n')==1
  assert out.count(f'tlv-blocked-child nonce={nonce} signaled=1 signal=11 exited=-1\n')==1
  assert 'tlv-blocked-child-handler-ran' not in out
  assert f'tlv-blocked-fault-child nonce={nonce} survived' not in out
 return {'executions':len(executions),'scope':__doc__}
if __name__=='__main__':raise SystemExit(r.main(here=HERE,sources=('tlv_blocked_signals.c',),entrypoint='tlv_blocked_signals.py',private=r.LAB/'arm-workqueue',scope=__doc__,verify_executions=verify))
