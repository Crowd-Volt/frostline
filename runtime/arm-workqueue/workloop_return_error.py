#!/usr/bin/env python3
"""Genuine native workloop callback-return errors, continuation and deletion."""
import importlib.util
from pathlib import Path
HERE=Path(__file__).resolve().parent
s=importlib.util.spec_from_file_location('runner',HERE.parent/'arm-cpu-query/probe.py');r=importlib.util.module_from_spec(s);s.loader.exec_module(r)
def verify(executions):
 for row in executions:
  nonce=row['nonce'];out=row['stdout']
  assert f'workloop-return-complete nonce={nonce} callbacks=3 actual-stale=1 actual-unsupported=1 no-error-swallowed=1' in out
  assert out.count(f'workloop-return-error nonce={nonce} ')==2
 return {'callbacks':3,'stale_error_forwarded':True,'unsupported_error_forwarded':True,'scope':__doc__}
if __name__=='__main__':raise SystemExit(r.main(here=HERE,sources=('workloop_return_error.c',),entrypoint='workloop_return_error.py',private=r.LAB/'arm-workqueue',scope=__doc__,verify_executions=verify))
