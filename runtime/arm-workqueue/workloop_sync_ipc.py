#!/usr/bin/env python3
"""Genuine workloop sync-IPC handoff registration in libdispatch's exact shape: validation, debounce, real special-reply chain, touch/soft-delete lifecycle, no delivery; no turnstile/QoS, UI or Darwin-parity credit."""
import importlib.util
from pathlib import Path
import re
HERE=Path(__file__).resolve().parent
s=importlib.util.spec_from_file_location('runner',HERE.parent/'arm-cpu-query/probe.py');r=importlib.util.module_from_spec(s);s.loader.exec_module(r)
def verify(executions):
 outcomes=[]
 for row in executions:
  nonce=row['nonce'];out=row['stdout']
  assert out.count(f'workloop-sync-ipc-complete nonce={nonce} validation=3 debounce=6 refused-rights=5 chain-attach=1 touch=1 '
                   'reply-before-end=1 soft-delete=1 ignored-stale-no-knote=1 repeat=1 deliveries=0\n')==1
  assert f'workloop-sync-ipc-delivery nonce={nonce} ' not in out and 'workloop-sync-ipc-mismatch' not in out
  cases=re.findall(rf'^workloop-sync-ipc-change nonce={re.escape(nonce)} case=(\S+) .* n=(\d+) errno=\d+ event_error=(\d+) ',out,re.MULTILINE)
  assert len(cases)==24,len(cases)
  outcomes.append({name:int(error) for name,_,error in cases})
 return {'executions':outcomes,'scope':__doc__}
if __name__=='__main__':raise SystemExit(r.main(here=HERE,sources=('workloop_sync_ipc.c',),entrypoint='workloop_sync_ipc.py',private=r.LAB/'arm-workqueue',scope=__doc__,verify_executions=verify))
