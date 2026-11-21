#!/usr/bin/env python3
"""Install the XCTest entry point and record its provider binding for seal.py."""
from pathlib import Path
import runpy


if __name__ == '__main__':
    runner_dir = Path(__file__).resolve().parent
    install = runpy.run_path(str(runner_dir / 'gen_runner.py'))['install_entrypoint']
    install(runner_dir, 'xct-run.py')
