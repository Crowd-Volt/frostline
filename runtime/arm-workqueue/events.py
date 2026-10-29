#!/usr/bin/env python3
"""Real pipe-read and timer events through kqueue/kevent64, no synthetic event success."""
import importlib.util
from pathlib import Path
HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location('cpu_query_runner', HERE.parent / 'arm-cpu-query/probe.py')
runner = importlib.util.module_from_spec(spec)
spec.loader.exec_module(runner)
if __name__ == '__main__':
    raise SystemExit(runner.main(here=HERE, sources=('events.c',), entrypoint='events.py', private=runner.LAB / 'arm-workqueue',
        scope='Actual owned pipe-read and timer kevent64 delivery only; no workqueue kevent, Mach-port, UIKit or Darwin parity qualification'))
