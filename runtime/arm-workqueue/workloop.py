#!/usr/bin/env python3
"""Real bounded asynchronous EVFILT_WORKLOOP thread requests and debounce."""
import importlib.util
from pathlib import Path
HERE=Path(__file__).resolve().parent
spec=importlib.util.spec_from_file_location('cpu_query_runner',HERE.parent/'arm-cpu-query/probe.py')
runner=importlib.util.module_from_spec(spec);spec.loader.exec_module(runner)
if __name__=='__main__':
    raise SystemExit(runner.main(here=HERE,sources=('workloop.c',),entrypoint='workloop.py',private=runner.LAB/'arm-workqueue',
        scope='Actual async workloop callbacks, explicit reactivation, debounce/ESTALE/no-effect, QoS and returned delete; bounded thread-request subset only, no full workloop/native kernel/UIKit/Darwin parity'))
