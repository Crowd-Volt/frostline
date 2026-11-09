"""lab 4 L4-0127: build and check the LD_PRELOAD outbound guard (netguard.c) for a fixture server.

  so = build(work)              compile netguard.c into WORK/netguard.so (gcc; nothing prebuilt is shipped)
  env = guarded_env(work, so)   LD_PRELOAD + FROSTLINE_FIXTURE_BLOCKED=WORK/blocked.json
  loaded(pid, so)               the guard is mapped in that process (a fixture refuses to stay up otherwise)
  blocked(work)                 {destination: refusals} so far
"""
import json
import os
import subprocess
from pathlib import Path

SRC = Path(__file__).resolve().parent / 'netguard.c'


def build(work):
    so = Path(work) / 'netguard.so'
    subprocess.run(['gcc', '-O2', '-Wall', '-Werror', '-shared', '-fPIC', '-o', str(so), str(SRC), '-ldl', '-lpthread'], check=True,
                   capture_output=True, timeout=120)
    return so


def guarded_env(work, so, base=None):
    env = dict(base if base is not None else os.environ)
    env['LD_PRELOAD'] = str(so) + ((' ' + env['LD_PRELOAD']) if env.get('LD_PRELOAD') else '')
    env['FROSTLINE_FIXTURE_BLOCKED'] = str(Path(work) / 'blocked.json')
    return env


def loaded(pid, so):
    try:
        return str(so) in Path('/proc/%d/maps' % pid).read_text()
    except OSError:
        return False


def blocked(work):
    try:
        return json.loads((Path(work) / 'blocked.json').read_text())
    except (OSError, ValueError):
        return {}
