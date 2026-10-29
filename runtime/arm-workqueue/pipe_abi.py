#!/usr/bin/env python3
import importlib.util
from pathlib import Path
HERE=Path(__file__).resolve().parent
spec=importlib.util.spec_from_file_location('cpu_query_runner',HERE.parent/'arm-cpu-query/probe.py')
runner=importlib.util.module_from_spec(spec);spec.loader.exec_module(runner)
if __name__=='__main__':
    raise SystemExit(runner.main(here=HERE,sources=('pipe_abi.c',),entrypoint='pipe_abi.py',private=runner.LAB/'arm-workqueue',scope='Read-only runtime symbol identity/words and actual public/internal pipe output ABI; no event or UI credit'))
