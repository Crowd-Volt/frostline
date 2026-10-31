#!/usr/bin/env python3
"""QoS maximum parallelism: pthread_qos_max_parallelism matches hw.logicalcpu/hw.physicalcpu, a bad class is EINVAL, and dispatch_apply runs every iteration; no UI/CA credit."""
import importlib.util
from pathlib import Path
HERE=Path(__file__).resolve().parent
s=importlib.util.spec_from_file_location('runner',HERE.parent/'arm-cpu-query/probe.py');r=importlib.util.module_from_spec(s);s.loader.exec_module(r)
def verify(executions):
 for row in executions:
  nonce=row['nonce'];out=row['stdout']
  assert out.count(f'qos-parallelism nonce={nonce} ')==1
  assert out.count(f'qos-parallelism-complete nonce={nonce} apply=64 bad-class=EINVAL\n')==1
 return {'executions':len(executions),'scope':__doc__}
if __name__=='__main__':raise SystemExit(r.main(here=HERE,sources=('qos_parallelism.c',),entrypoint='qos_parallelism.py',private=r.LAB/'arm-workqueue',scope=__doc__,verify_executions=verify))
