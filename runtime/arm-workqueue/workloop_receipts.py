#!/usr/bin/env python3
"""Actual dynamic-workloop lookup and thread-request receipt-storage semantics."""
import importlib.util
from pathlib import Path
HERE=Path(__file__).resolve().parent
spec=importlib.util.spec_from_file_location('cpu_query_runner',HERE.parent/'arm-cpu-query/probe.py')
runner=importlib.util.module_from_spec(spec);spec.loader.exec_module(runner)
if __name__=='__main__':
    raise SystemExit(runner.main(here=HERE,sources=('workloop_receipts.c',),entrypoint='workloop_receipts.py',private=runner.LAB/'arm-workqueue',scope='Real MUST_EXIST/MUST_NOT_EXIST predicates, worker callbacks and unused data storage preserved for thread-request receipts; native/STACK_DATA synchronous copyout remains unsupported'))
