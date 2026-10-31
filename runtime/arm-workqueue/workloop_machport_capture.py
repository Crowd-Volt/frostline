#!/usr/bin/env python3
"""A Mach-port workloop activation captured while a thread-request callback is busy and then removed with libdispatch's EV_DELETE|EV_ENABLE shape is never delivered: reply message, reply vanish and channel message; a live capture is delivered once; messages stay queued; no UI/QoS/Darwin-parity credit."""
import importlib.util
from pathlib import Path
HERE=Path(__file__).resolve().parent
s=importlib.util.spec_from_file_location('runner',HERE.parent/'arm-cpu-query/probe.py');r=importlib.util.module_from_spec(s);s.loader.exec_module(r)
def verify(executions):
 for row in executions:
  nonce=row['nonce'];out=row['stdout']
  assert out.count(f'workloop-machport-capture-complete nonce={nonce} cases=4 removed=3 stale-deliveries=0 messages-preserved=2 live-delivered-once=1\n')==1
  assert out.count(f'workloop-machport-capture-case nonce={nonce} ')==4
 return {'executions':len(executions),'scope':__doc__}
if __name__=='__main__':raise SystemExit(r.main(here=HERE,sources=('workloop_machport_capture.c',),entrypoint='workloop_machport_capture.py',private=r.LAB/'arm-workqueue',scope=__doc__,verify_executions=verify))
