#!/usr/bin/env python3
"""Actual workqueue worker/QoS/priority/reuse regression; no capability-only success."""
import importlib.util
from pathlib import Path

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location('cpu_query_runner', HERE.parent / 'arm-cpu-query/probe.py')
runner = importlib.util.module_from_spec(spec)
spec.loader.exec_module(runner)

if __name__ == '__main__':
    raise SystemExit(runner.main(here=HERE, sources=('probe.c',), private=runner.LAB / 'arm-workqueue',
        scope='Seven actual callbacks across all six QoS classes, SET_SELF, Linux policy observations and reset on same-worker reuse; unsupported ctl refusals; no UIKit or Darwin scheduling parity qualification'))
