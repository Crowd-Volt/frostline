#!/usr/bin/env python3
"""Focused genuine pthread CPU-query ABI regression, using an explicitly pinned host core."""
import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import secrets
import signal
import subprocess
import sys
import time

HERE = Path(__file__).resolve().parent

# Explicit admission for the distinct, default-OFF incremental record kind.
_incremental_spec = importlib.util.spec_from_file_location('incremental_admission', HERE.parent / 'arm-workqueue/incremental_admission.py')
_incremental = importlib.util.module_from_spec(_incremental_spec)
_incremental_spec.loader.exec_module(_incremental)
_workspace_spec = importlib.util.spec_from_file_location('runtime_workspace', HERE / 'workspace.py')
workspace = importlib.util.module_from_spec(_workspace_spec)
_workspace_spec.loader.exec_module(workspace)
LAB = Path('/home/user/work/ios-linux-lab')
FROZEN = LAB / 'arm-hello/tool/015d75f57f53/runtime/arm-hello/hello.py'
FORMAL = LAB / 'arm-hello/exec/20261029T183832Z-07be2e/result.json'
FORMAL_SHA = '62fb1d7e7670832104b3ca937bcfd2e7be5797fc61096b45f474313f43139ab7'


def sha(path):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for part in iter(lambda: f.read(1024 * 1024), b''): h.update(part)
    return h.hexdigest()


def main(*, here=HERE, sources=('probe.c', 'live_x1.S'), private=LAB / 'arm-cpu-query', scope='CPU-query output and unrelated-pointer preservation only; no UIKit/runtime qualification', entrypoint='probe.py', executions_per_server=1, verify_executions=None, fixture_env=None):
    assert executions_per_server in (1,2)
    here = Path(here).resolve()
    private = workspace.redirect_private(private)
    assert private.is_relative_to(workspace.output_root())
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cpu', type=int, choices=(4, 5), required=True)
    parser.add_argument('--core-record', type=Path)
    parser.add_argument('--core-sha256')
    _incremental.cli_opt_in(parser)
    args = parser.parse_args()
    if (args.core_record is None) != (args.core_sha256 is None):
        parser.error('--core-record and --core-sha256 are required together')
    run = private / 'r' / (time.strftime('%Y%m%dT%H%M%SZ', time.gmtime()) + '-' + secrets.token_hex(3))
    run.mkdir(parents=True, exist_ok=False)
    limits = ['taskset', '-c', str(args.cpu), 'prlimit', '--as=12884901888', '--', 'nice', '-n', '10']
    spec = importlib.util.spec_from_file_location('frozen_hello', FROZEN)
    h = importlib.util.module_from_spec(spec); spec.loader.exec_module(h)
    h.limits = lambda: limits.copy()
    assert sha(FORMAL) == FORMAL_SHA
    formal = json.loads(FORMAL.read_text())
    build = formal['build']
    if args.core_record:
        assert sha(args.core_record) == args.core_sha256
        candidate = json.loads(args.core_record.read_text())
        if candidate.get('kind') == 'arm-workqueue-incremental-core-build':
            _incremental.admit({'path':str(args.core_record),'sha256':args.core_sha256}, _incremental.from_cli(args))
        build = json.loads(args.core_record.read_text())['build']
    for key in formal['build']['artifacts']:
        assert sha(build['artifacts'][key]['path']) == build['artifacts'][key]['sha256']
    record = {'source_commit': subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=here).decode().strip(),
              'sources': {name: sha(here / name) for name in (*sources, entrypoint)},
              'runner': {'path': str(Path(__file__).resolve()), 'sha256': sha(__file__)},
              'core_record': str(args.core_record or FORMAL), 'core_record_sha256': args.core_sha256 or FORMAL_SHA,
              'build': build, 'cpu': args.cpu, 'steps': [], 'scope': scope}
    def save(): (run / 'result.json').write_text(json.dumps(record, indent=2) + '\n')
    def command(name, argv, env=None, timeout=90):
        argv = limits + list(map(str, argv))
        step = {'name': name, 'argv': argv, 'timeout': timeout}; record['steps'].append(step); save()
        with (run / (name+'.stdout')).open('xb') as out, (run / (name+'.stderr')).open('xb') as err:
            p = subprocess.Popen(argv, stdout=out, stderr=err, env=env, cwd=run, start_new_session=True)
            try: step['exit'] = p.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                os.killpg(p.pid, signal.SIGKILL); step['exit'] = p.wait(); step['timed_out'] = True
        save(); return step['exit']
    try:
        runtime = h.verify_runtime(str(run))
        record['runtime'] = {k:v for k,v in runtime.items() if k != 'manifest'}
        lane = h.LOCK['compiler']; root = Path(lane['root']); sdk = root / lane['sdk']
        clang, ld = root / lane['clang'], root / lane['ld']
        record['compiler'] = {str(p):sha(p) for p in (clang, ld, sdk / 'SDKSettings.json')}
        objects = []
        for source in sources:
            name = Path(source).stem + '.o'
            objects.append(run/name)
            assert command('compile-'+name, [clang, '-target', 'arm64-apple-ios15.1-simulator', '-isysroot', sdk,
                    '-O2', '-g', '-Wall', '-c', here/source, '-o', run/name]) == 0
        assert command('link', [ld, '-arch', 'arm64', '-platform_version', 'ios-simulator', '15.1', '26.5',
            '-syslibroot', sdk, '-undefined', 'error', '-twolevel_namespace', *objects,
            '-o', run/'probe', '-lSystem']) == 0
        record['native_header'] = h.describe_fixture(str(run/'probe'))
        prefix, files = h.make_prefix(str(run), build, str(run/'probe'))
        env = h.base_env(prefix, runtime, {h.PROFILE_VARIABLE:'experimental-darwin23', h.EMULATION_VARIABLE:h.EMULATION})
        if fixture_env is not None:
            additions = fixture_env(build, prefix)
            assert isinstance(additions, dict) and all(isinstance(k,str) and isinstance(v,str) for k,v in additions.items())
            assert not set(additions).intersection(env), 'fixture environment replaces runner authority'
            env.update(additions)
        nonce = secrets.token_hex(8)
        record['nonce'] = nonce; record['env'] = env
        record['executions'] = []
        with h.Server(str(run), build, prefix) as server:
            for index in range(executions_per_server):
                name = 'execute' if index == 0 else 'execute-'+str(index)
                current_nonce = nonce if index == 0 else secrets.token_hex(8)
                code = command(name, [build['artifacts'][h.MLDR]['path'], prefix+'/bin/hello', args.cpu, current_nonce], env, 30)
                record['executions'].append({'nonce':current_nonce,'exit':code,
                    'stdout':(run/(name+'.stdout')).read_text(),
                    'stderr':(run/(name+'.stderr')).read_text()})
                if code: break
        record['exit'] = next((row['exit'] for row in record['executions'] if row['exit']), 0)
        record['server'] = server.record
        record['stdout'] = (run/'execute.stdout').read_text()
        record['stderr'] = (run/'execute.stderr').read_text()
        record['passed'] = len(record['executions']) == executions_per_server and all(
            row['exit'] == 0 and ('nonce='+row['nonce']) in row['stdout'] for row in record['executions'])
        if record['passed'] and verify_executions:
            record['execution_verification'] = verify_executions(record['executions'])
    except Exception as exc:
        record['passed'] = False; record['error'] = repr(exc)
    finally:
        save(); print(str(run)); print(json.dumps({k:record.get(k) for k in ('passed','exit','error','stdout')}, indent=2))
    return 0 if record['passed'] else 1

if __name__ == '__main__': raise SystemExit(main())
