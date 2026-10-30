#!/usr/bin/env python3
"""Actual asynchronous workqueue delivery of native pipe, timer and user events."""
import importlib.util
from pathlib import Path
HERE=Path(__file__).resolve().parent
spec=importlib.util.spec_from_file_location('cpu_query_runner',HERE.parent/'arm-cpu-query/probe.py')
runner=importlib.util.module_from_spec(spec);spec.loader.exec_module(runner)
if __name__=='__main__':
    raise SystemExit(runner.main(here=HERE,sources=('delivery.c',),entrypoint='delivery.py',private=runner.LAB/'arm-workqueue',
        scope='Five real native events delivered asynchronously on actual workqueue workers, packed event-manager/normal roles, QoS/reset and callback-returned delete; no Mach-port payload/workloop/UIKit/Darwin parity qualification'))
