#!/usr/bin/env python3
"""A Mach-port workloop registration deleted while its event is pending is never delivered: libdispatch reply and channel shapes, delete succeeds, message stays queued; no UI/QoS/Darwin-parity credit."""
import importlib.util
from pathlib import Path
HERE=Path(__file__).resolve().parent
s=importlib.util.spec_from_file_location('runner',HERE.parent/'arm-cpu-query/probe.py');r=importlib.util.module_from_spec(s);s.loader.exec_module(r)
def verify(executions):
 for row in executions:
  nonce=row['nonce'];out=row['stdout']
  assert out.count(f'workloop-machport-delete-complete nonce={nonce} cases=2 delete-succeeded=2 stale-deliveries=0 messages-preserved=2\n')==1
  assert out.count(f'workloop-machport-delete-case nonce={nonce} ')==2
 return {'executions':len(executions),'scope':__doc__}
if __name__=='__main__':raise SystemExit(r.main(here=HERE,sources=('workloop_machport_delete.c',),entrypoint='workloop_machport_delete.py',private=r.LAB/'arm-workqueue',scope=__doc__,verify_executions=verify))
