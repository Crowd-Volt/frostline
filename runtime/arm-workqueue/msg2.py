#!/usr/bin/env python3
"""Genuine bounded msg2-to-legacy ordinary-port interoperability, explicit unsupported refusals."""
import importlib.util,re
from pathlib import Path
HERE=Path(__file__).resolve().parent
spec=importlib.util.spec_from_file_location('cpu_query_runner',HERE.parent/'arm-cpu-query/probe.py')
runner=importlib.util.module_from_spec(spec);spec.loader.exec_module(runner)
def verify(executions):
    for row in executions:
        checks=re.findall(r'^msg2-check nonce=\S+ name=(\S+) passed=([01])$',row['stdout'],re.M)
        assert len(checks)==28 and len({name for name,_ in checks})==28 and all(ok=='1' for _,ok in checks),checks
    return {'checks_per_execution':28,'scope':__doc__,'unpassed':'Nonempty aux, cross-task voucher transfer, strict reply, sync override, modern policy and CFI semantics; no UIKit credit'}
if __name__=='__main__':
    raise SystemExit(runner.main(here=HERE,sources=('msg2.c',),entrypoint='msg2.py',private=runner.LAB/'arm-workqueue',scope=__doc__,verify_executions=verify))
