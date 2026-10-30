#!/usr/bin/env python3
"""Real public voucher consumers; default BANK value only, no transfer/accounting parity."""
import importlib.util
from pathlib import Path
import re
HERE=Path(__file__).resolve().parent
spec=importlib.util.spec_from_file_location('cpu_query_runner',HERE.parent/'arm-cpu-query/probe.py')
runner=importlib.util.module_from_spec(spec);spec.loader.exec_module(runner)
def verify(executions):
    for row in executions:
        checks=re.findall(r'^voucher-check nonce=\S+ name=(\S+) passed=([01])$',row['stdout'],re.M)
        assert len(checks)==23 and all(ok=='1' for name,ok in checks),checks
    return {'checks_per_execution':23,'scope':'Actual trap-to-MIG public create/extract, nonce USER_DATA, default current-task BANK debug description, generic copy and send-right release; self-task preprocess/redeem and actual balanced references; persona/accounting refuse'}
if __name__=='__main__':
    raise SystemExit(runner.main(here=HERE,sources=('voucher.c',),entrypoint='voucher.py',private=runner.LAB/'arm-workqueue',
        scope=__doc__,verify_executions=verify))
