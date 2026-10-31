#!/usr/bin/env python3
"""libdispatch dispatch_mach reply registration shape on a workloop: delivered exactly once, no EV_VANISHED on a live port, delete after delivery ENOENT, message stays queued; idle, captured-while-active and port destroyed after delivery; no UI/QoS/Darwin-parity credit."""
import importlib.util
from pathlib import Path
HERE=Path(__file__).resolve().parent
s=importlib.util.spec_from_file_location('runner',HERE.parent/'arm-cpu-query/probe.py');r=importlib.util.module_from_spec(s);s.loader.exec_module(r)
def verify(executions):
 for row in executions:
  nonce=row['nonce'];out=row['stdout']
  assert out.count(f'workloop-machport-oneshot-complete nonce={nonce} cases=3 delivered-once=3 vanished-flag=0 delete-after-delivery-enoent=2 messages-preserved=2\n')==1
 return {'executions':len(executions),'scope':__doc__}
if __name__=='__main__':raise SystemExit(r.main(here=HERE,sources=('workloop_machport_oneshot.c',),entrypoint='workloop_machport_oneshot.py',private=r.LAB/'arm-workqueue',scope=__doc__,verify_executions=verify))
