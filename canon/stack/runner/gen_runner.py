#!/usr/bin/env python3
"""Install the app entry point and record its provider binding for seal.py."""
import hashlib
import json
from pathlib import Path
import shutil


def install_entrypoint(runner_dir, name):
    source = runner_dir.parents[1] / 'frostline/runtime/demoapp-launch/run.py'
    destination = runner_dir / name
    source_digest = hashlib.sha256(source.read_bytes()).hexdigest()
    shutil.copyfile(runner_dir / 'entrypoint.py', destination)
    record = {'source': str(source), 'source_sha256': source_digest,
              'output': str(destination), 'output_sha256': hashlib.sha256(destination.read_bytes()).hexdigest()}
    destination.with_suffix('.py.gen.json').write_text(json.dumps(record, indent=2) + '\n')
    print(json.dumps(record))


if __name__ == '__main__':
    install_entrypoint(Path(__file__).resolve().parent, 'run.py')
