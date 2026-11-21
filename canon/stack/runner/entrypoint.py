#!/usr/bin/env python3
"""Stack entry point, installed as run.py or xct-run.py."""
import importlib.util
import os
from pathlib import Path


def main():
    entrypoint = Path(__file__).resolve()
    kit_home = os.environ.get('FROSTLINE_HOME')
    home = Path(kit_home) if kit_home else entrypoint.parents[2]
    source = home / 'frostline/runtime/demoapp-launch/run.py'
    spec = importlib.util.spec_from_file_location('frostline_provider_runner', source)
    runner = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(runner)
    config = runner.stack_config(home, entrypoint, installed=bool(kit_home),
                                 xctest=entrypoint.name == 'xct-run.py')
    return runner.main(config)


if __name__ == '__main__':
    raise SystemExit(main())
