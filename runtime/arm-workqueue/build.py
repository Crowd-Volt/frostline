#!/usr/bin/env python3
"""Fresh workqueue compatibility core, preserving the CPU repair and frozen h16."""
import importlib.util
from pathlib import Path
HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location('cpu_query_builder', HERE.parent / 'arm-cpu-query/build.py')
builder = importlib.util.module_from_spec(spec)
spec.loader.exec_module(builder)
if __name__ == '__main__':
    raise SystemExit(builder.main(here=HERE, private=builder.PRIVATE.parent / 'arm-workqueue', kind='arm-workqueue-core-build'))
