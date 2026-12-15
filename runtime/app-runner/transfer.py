#!/usr/bin/env python3
"""Transfer disjoint hash-bound runtime input files with bounded SSH workers."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import secrets
import shlex
import subprocess
import threading
import time

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location('input_transfer', HERE.parent / 'ui-runtime-inputs/transfer.py')
base = importlib.util.module_from_spec(spec)
spec.loader.exec_module(base)
SSH = ['ssh', '-T', '-o', 'BatchMode=yes', '-o', 'ForwardAgent=no', '-o', 'IdentityAgent=none',
       '-o', 'ControlMaster=no', '-o', 'ControlPath=none', '-o', 'ProxyCommand=none', '-o', 'ProxyJump=none',
       '-o', 'ConnectTimeout=15', '-o', 'ServerAliveInterval=15', '-o', 'ServerAliveCountMax=3']


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    for name in ('inventory', 'remote', 'dest', 'log'):
        ap.add_argument('--' + name, required=True)
    ap.add_argument('--workers', type=int, choices=(1, 2, 4), default=4)
    ap.add_argument('--timeout', type=int, default=240)
    args = ap.parse_args()
    assert 10 <= args.timeout <= 600
    entries = json.loads(Path(args.inventory).read_text())
    names, dirs = set(), set()
    for e in entries:
        parts = e['path'].split('/')
        if not parts or any(x in ('', '.', '..') or '\0' in x for x in parts) or e['path'] in names:
            raise ValueError('unsafe or duplicate input path')
        names.add(e['path'])
        dirs.update('/'.join(parts[:i]) for i in range(1, len(parts)))
        assert Path(e['source']).stat().st_size == e['bytes'] and base.sha(e['source']) == e['sha256']
    env = {k: v for k, v in os.environ.items() if k not in ('SSH_AUTH_SOCK', 'SSH_AGENT_PID')}
    lock = threading.Lock()
    with open(args.log, 'x', buffering=1) as log:
        def record(row):
            with lock:
                row['utc'] = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())
                log.write(json.dumps(row, sort_keys=True) + '\n')

        record({'kind': 'parallel-runtime-input-transfer', 'inventory_sha256': base.sha(args.inventory),
                'source_commit': subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=HERE).decode().strip(),
                'source_sha256': base.sha(__file__), 'receiver_source_sha256': base.sha(base.__file__),
                'workers': args.workers, 'remote': args.remote, 'dest': args.dest,
                'total_bytes': sum(e['bytes'] for e in entries)})
        init = ('import os,sys; root=sys.argv[1]; os.makedirs(os.path.dirname(root),exist_ok=True); '
                'os.mkdir(root,0o700); [os.mkdir(os.path.join(root,p),0o700) for p in '
                + repr(sorted(dirs, key=lambda x: (x.count('/'), x))) + ']')
        cmd = SSH + [args.remote, shlex.join(['python3', '-B', '-c', init, args.dest])]
        p = subprocess.run(cmd, capture_output=True, env=env, timeout=40)
        record({'stage': 'init', 'argv': cmd, 'exit': p.returncode,
                'stdout': p.stdout.decode(errors='replace'), 'stderr': p.stderr.decode(errors='replace')})
        if p.returncode:
            return 2

        def send(e):
            script = shlex.join(['python3', '-B', '-c', base.REMOTE, args.dest, e['path'],
                                 e['sha256'], str(e['bytes']), secrets.token_hex(4)])
            argv = SSH + [args.remote, script]
            start = time.monotonic()
            try:
                with open(e['source'], 'rb') as source:
                    p = subprocess.run(argv, stdin=source, capture_output=True, env=env, timeout=args.timeout)
                response = json.loads(p.stdout) if p.returncode == 0 else {}
                ok = p.returncode == 0 and response.get('pass') is True and response.get('sha256') == e['sha256'] and response.get('bytes') == e['bytes']
                row = {'path': e['path'], 'exit': p.returncode, 'passed': ok,
                       'stdout': p.stdout.decode(errors='replace'), 'stderr': p.stderr.decode(errors='replace')}
            except Exception as exc:
                ok = False
                row = {'path': e['path'], 'passed': False, 'error': repr(exc)}
            row.update(argv=argv, seconds=time.monotonic()-start, expected_sha256=e['sha256'], expected_bytes=e['bytes'])
            record(row)
            print(json.dumps({k: row[k] for k in ('path', 'passed', 'seconds')}), flush=True)
            return ok

        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            results = list(pool.map(send, entries))
        ok = all(results)
        record({'complete': ok, 'files': len(entries), 'verified_files': sum(results), 'retries': 0})
    return 0 if ok else 2


if __name__ == '__main__':
    raise SystemExit(main())
