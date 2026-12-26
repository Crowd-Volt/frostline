#!/usr/bin/env python3
"""Source-only preparation, or an explicit Linux ARM native fixture execution.

prepare seals existing input files; emit-only prints a recipe. Neither compiles
nor launches. Only --run-native executes the authenticated normal Linux lane.
"""
import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import platform
import re
import secrets
import shutil
import signal
import stat
import subprocess
import sys
import time

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent

FROZEN = Path(os.path.expanduser('~/work/ios-linux-lab')) / 'arm-hello/tool/015d75f57f53'   # the running account's lab work tree (<LAB_WORK>, as hello.py resolves it)
HELPER = FROZEN / 'runtime/arm-hello/hello.py'
HELPER_SHA = 'e5ebad97262665f94bed4a0c756f325bb14def4a5d2def78c2d3aa7086749315'
FORMAL = FROZEN.parents[1] / 'arm-hello/exec/20261029T183832Z-07be2e/result.json'
FORMAL_SHA = '62fb1d7e7670832104b3ca937bcfd2e7be5797fc61096b45f474313f43139ab7'
FIXTURE = {'ca_fixture.m': '859a77a3eb5e563a4d99b986a9276f662b73c8e07bcc99e27cf5514b7a55e37e',
           'ca_fixture_api.h': 'c22253a986537ac7ec4dda12c88a58d811c626fd708ab44526a75b5bf8c0a6b3',
           'source_config.py': '9e26bf16422e91686db55f57c251213ecde8e343882c565fe434aa746e032147'}
LIMITS = ['/usr/bin/taskset', '-c', '4,5', '/usr/bin/prlimit', '--as=12884901888', '--', '/usr/bin/nice', '-n', '10']
GATES = ('core_probes_passed', 'display_probe_passed', 'xpc_async_probe_passed',
         'xpc_sync_probe_passed', 'xpc_mutant_control_passed', 'atomic_imports_passed',
         'capacity_probe_passed', 'route_query_probe_passed', 'kqchan_lifetime_probe_passed',
         'workloop_fd_probe_passed', 'workloop_fd_lifetime_probe_passed',
         'workloop_sync_ipc_probe_passed', 'workloop_machport_capture_probe_passed',
         'workloop_machport_delete_probe_passed', 'ulock_waiters_probe_passed', 'all_36_gates_fresh')


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def sha(path):
    h = hashlib.sha256()
    with Path(path).open('rb') as f:
        for part in iter(lambda: f.read(1024 * 1024), b''):
            h.update(part)
    return h.hexdigest()


def absolute(value):
    p = Path(value)
    require(p.is_absolute() and '..' not in p.parts and p.resolve() == p, 'canonical absolute path required: ' + str(p))
    return p


def pin(value):
    p = Path(value['path'])
    require(p.is_absolute() and '..' not in p.parts, 'absolute pinned file required')
    require(re.fullmatch('[0-9a-f]{64}', value['sha256']) and p.is_file() and sha(p) == value['sha256'], 'pin mismatch: ' + str(p))
    return p


def ref(path):
    p = Path(path)
    require(p.is_absolute() and '..' not in p.parts, 'absolute pinned file required')
    return {'path': str(p), 'sha256': sha(p)}


def read(path):
    return json.loads(Path(path).read_text())


def write(path, value):
    with Path(path).open('x') as f:
        json.dump(value, f, indent=2, sort_keys=True)
        f.write('\n')


def tree(root):
    """Whole source tree inventory, including modes/links; Git metadata excluded."""
    rows = []
    for base, directories, files in os.walk(root, followlinks=False):
        directories[:] = sorted(n for n in directories if n != '.git')
        for name in sorted(directories + files):
            p = Path(base) / name
            s = p.lstat()
            require(stat.S_ISREG(s.st_mode) or stat.S_ISDIR(s.st_mode) or stat.S_ISLNK(s.st_mode), 'special source file: ' + str(p))
            kind = 'link' if p.is_symlink() else 'directory' if p.is_dir() else 'file'
            content = os.readlink(p) if kind == 'link' else sha(p) if kind == 'file' else ''
            rows.append([str(p.relative_to(root)), kind, stat.S_IMODE(s.st_mode), content])
    return hashlib.sha256(json.dumps(sorted(rows), separators=(',', ':')).encode()).hexdigest()


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def check_config(c):
    require(c['schema'] == 1, 'wrong schema')
    for key in ('source_export', 'source_commit'):
        require(re.fullmatch('[0-9a-f]{40}', c[key]), 'explicit ' + key + ' required')
    for key in ('runtime_receipt', 'runtime_additions_receipt', 'tool_tree_sha256', 'frozen_tree_sha256'):
        require(re.fullmatch('[0-9a-f]{64}', c[key]), 'explicit ' + key + ' required')
    require(c['expected_gate_count'] == 36 and c['expected_patch_count'] > 0 and c['gate_kind'].endswith('-native-gate-receipt'), 'current 36-gate qualification required')
    for key in ('tool_root', 'fixture_dir', 'output_root', 'runtime_composition', 'runtime_additions'):
        absolute(c[key])
    require(c['fixture_files'] == FIXTURE and c['helper'] == {'path': str(HELPER), 'sha256': HELPER_SHA}, 'wrong fixture/helper')
    for value in (c['core'], c['gates'], c['adapter']):
        require(re.fullmatch('[0-9a-f]{64}', value['sha256']), 'missing actual pin')
        absolute(value['path'])
    require(set(c['source_owner']['pins']) == {'core', 'gates', 'native_lock', 'clang', 'ld', 'sdk_settings', 'quartzcore'}, 'incomplete source owner pins')
    for value in c['source_owner']['pins'].values():
        require(Path(value['path']).is_absolute() and '..' not in Path(value['path']).parts and re.fullmatch('[0-9a-f]{64}', value['sha256']), 'incomplete source owner pin')
    require((c['source_owner']['sdk_version'], c['source_owner']['sdk_build']) == ('26.5.0', '23F81a'), 'wrong SDK')
    require(c['source_owner']['pins']['core'] == c['core'] and c['source_owner']['pins']['gates'] == c['gates'], 'owner/core/gates disagreement')


def prepare(owner, output):
    c = read(owner)
    tool, fixture = absolute(c['tool_root']), absolute(c['fixture_dir'])
    pin(c['core']); pin(c['gates']); pin({'path': str(HELPER), 'sha256': HELPER_SHA})
    lock = read(FROZEN / 'runtime/arm-hello/hello.lock.json')['compiler']
    sdk = Path(lock['root']) / lock['sdk']
    qc = Path(c['runtime_composition']) / 'simruntime/Contents/Resources/RuntimeRoot/System/Library/Frameworks/QuartzCore.framework/QuartzCore'
    pins = dict(core=c['core'], gates=c['gates'], native_lock=ref(FROZEN / 'native-build/inputs.lock.json'),
                clang=ref(Path(lock['root']) / lock['clang']), ld=ref(Path(lock['root']) / lock['ld']),
                sdk_settings=ref(sdk / 'SDKSettings.json'), quartzcore=ref(qc))
    c.update(schema=1, adapter=ref(Path(__file__).resolve()), helper={'path': str(HELPER), 'sha256': HELPER_SHA},
             fixture_files=FIXTURE, tool_tree_sha256=tree(tool), frozen_tree_sha256=tree(FROZEN),
             source_owner={'pins': pins, 'sdk_root': str(sdk), 'sdk_version': '26.5.0', 'sdk_build': '23F81a'})
    for name, digest in FIXTURE.items():
        pin({'path': str(fixture / name), 'sha256': digest})
    check_config(c)
    write(output, c)
    return {'status': 'source_config_only_no_execution', 'config': ref(output)}


def verify_bytes_and_events(stdout, frames, guest_prefix, nonce, binding):
    """Pure verifier. Success here grants NO native/fixture/backend qualification."""
    require(re.fullmatch('[0-9a-f]{32}', nonce), 'wrong nonce')
    events = []
    for line in stdout.splitlines():
        if line.startswith('{'):
            e = json.loads(line)
            require(e.get('stage') != 'refused', 'fixture refused: ' + str(e.get('unpassed_stage')))
            if 'stage' in e:
                events.append(e)
    stages = ['invocation', 'begin', 'image_and_abi_bound', 'server_start_enter', 'server_port_owned',
              'window_server_enter', 'virtual_display_enter', 'context_register_enter',
              'consumer_buffer_owned', 'fresh_consumer_buffer']
    stages += ['commit_enter', 'commit_returned', 'consumer_render_enter', 'consumer_render_returned', 'consumer_readback'] * 2 + ['result']
    require([e['stage'] for e in events] == stages, 'missing, duplicate or unordered stage')
    require(all(e.get('sequence') == i and e.get('source_sha256') == FIXTURE['ca_fixture.m'] and
                e.get('scope') == 'independent_fixture_not_app_ui' for i, e in enumerate(events)), 'event identity/sequence mismatch')
    require(events[0].get('nonce') == nonce and events[0].get('output_prefix') == guest_prefix, 'invocation not nonce/prefix bound')
    require(events[1].get('binding_sha256') == sha(binding) and events[1].get('binding') == read(binding), 'event binding mismatch')
    require(events[2].get('quartzcore_sha256') == read(binding)['quartzcore_sha256'], 'loaded image mismatch')
    require(events[8].get('width') == 32 and events[8].get('height') == 32 and
            128 <= events[8].get('row_bytes', 0) <= 4096 and
            events[8].get('allocation_bytes', 0) >= events[8]['row_bytes'] * 32 and
            events[8].get('destination') == 'CARenderServerBuffer/CA::Render::Shmem', 'buffer metadata mismatch')
    require(events[9].get('all_zero') is True and events[9].get('bytes') == 4096 and
            events[9].get('sha256') == hashlib.sha256(bytes(4096)).hexdigest(), 'fresh buffer evidence missing')
    require(events[-1].get('fixture_passed') is True and events[-1].get('presentation_passed') is False, 'fixture result not passed')
    files, buffers = [], []
    for index in (0, 1):
        group = events[10 + index * 5:15 + index * 5]
        require(all(e.get('pass') == index for e in group) and group[3].get('completed') is True, 'pass/render completion mismatch')
        name = Path(guest_prefix).name + '-pass%d.bgra' % index
        p = Path(frames) / name
        require(p.is_file() and not p.is_symlink() and p.stat().st_size == 4096, 'missing real 4096-byte output')
        b = p.read_bytes()
        require(group[4].get('path') == guest_prefix + '-pass%d.bgra' % index and group[4].get('bytes') == len(b) and
                group[4].get('sha256') == hashlib.sha256(b).hexdigest() and group[4].get('region_match') is True, 'output event/hash mismatch')
        for y in range(2, 30):
            for x in (*range(2, 14), *range(18, 30)):
                want = (255, 0, 0, 255) if index and x < 16 else (0, 0, 255, 255) if x < 16 else (0, 255, 0, 255)
                pixel = b[(y * 32 + x) * 4:(y * 32 + x) * 4 + 4]
                require(all(abs(a - z) <= 2 for a, z in zip(pixel, want)) and pixel[3] >= 253, 'opaque BGRA regions differ')
        files.append(ref(p)); buffers.append(b)
    claim = Path(frames) / (Path(guest_prefix).name + '-claim')
    require(not claim.is_symlink() and claim.read_bytes() == nonce.encode(), 'claim nonce mismatch')
    require(buffers[0] != buffers[1] and files[0]['sha256'] != files[1]['sha256'], 'mutation missing')
    return {'bytes_and_transcript_verified': True, 'outputs': files, 'fixture_succeeded': False,
            'backend_qualified': False, 'app_qualified': False, 'requires_native_execution_provenance': True}


def run_native(c, config_pin):
    require(platform.system() == 'Linux' and platform.machine() == 'aarch64', 'native execution requires Linux aarch64')
    import resource
    check_config(c)
    pin(config_pin); pin(c['adapter']); require(Path(c['adapter']['path']) == Path(__file__).resolve(), 'wrong adapter')
    os.umask(0o077)
    root = absolute(c['output_root']); s = root.stat()
    require(root == Path('/run/ios-linux-lab-' + str(os.getuid())) and s.st_uid == os.getuid() and stat.S_IMODE(s.st_mode) == 0o700, 'private output root refused')
    os.sched_setaffinity(0, {int(c) for c in os.environ['FROSTLINE_APP_CPUS'].split(',')} if os.environ.get('FROSTLINE_APP_CPUS') else os.sched_getaffinity(0)); resource.setrlimit(resource.RLIMIT_AS, (12884901888, 12884901888)); resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    run = root / ('ca-fixture-' + time.strftime('%Y%m%dT%H%M%SZ', time.gmtime()) + '-' + secrets.token_hex(3))
    run.mkdir(mode=0o700); (run / 'tmp').mkdir(mode=0o700)
    os.environ.clear()
    os.environ.update(PATH='/usr/bin:/bin', LANG='C', LC_ALL='C', PYTHONDONTWRITEBYTECODE='1', GIT_OPTIONAL_LOCKS='0', GIT_NO_LAZY_FETCH='1', TMPDIR=str(run / 'tmp'), ARM_RUNTIME_OUTPUT_ROOT=str(root))
    record = {'kind': 'genuine-independent-ca-fixture', 'fixture_succeeded': False, 'backend_qualified': False,
              'app_qualified': False, 'ui_passed': False, 'actual_input': False, 'steps': [], 'errors': [], 'config': config_pin}
    pins = {}
    h = None
    def save():
        (run / 'result.json').write_text(json.dumps(record, indent=2, sort_keys=True) + '\n')
    def remember(value):
        p = pin(value); pins[str(p)] = value['sha256']; return p
    def command(name, argv, env=None, seconds=90):
        step = {'name': name, 'argv': LIMITS + list(map(str, argv)), 'timeout_seconds': seconds, 'timed_out': False}
        record['steps'].append(step); save()
        with (run / (name + '.stdout')).open('xb') as out, (run / (name + '.stderr')).open('xb') as err:
            child = subprocess.Popen(step['argv'], stdout=out, stderr=err, stdin=subprocess.DEVNULL, env=env, cwd=run, start_new_session=True)
            try:
                step['exit'] = child.wait(timeout=seconds)
            except subprocess.TimeoutExpired:
                os.killpg(child.pid, signal.SIGKILL); step.update(exit=child.wait(timeout=10), timed_out=True)
            finally:
                if h is not None: h.kill_session(child.pid)
                else:
                    try: os.killpg(child.pid, signal.SIGKILL)
                    except ProcessLookupError: pass
        step.update(process_signal=-step['exit'] if step['exit'] < 0 else None,
                    wait_status_scope='direct child; target signals remain in unmodified raw stdout/stderr',
                    stdout=ref(run / (name + '.stdout')), stderr=ref(run / (name + '.stderr')))
        save(); require(step['exit'] == 0 and not step['timed_out'], name + ' failed/timeout/signal')
        return step
    try:
        remember(config_pin); remember(c['adapter']); remember(c['helper'])
        require(tree(c['tool_root']) == c['tool_tree_sha256'] and tree(FROZEN) == c['frozen_tree_sha256'], 'source tree changed before execution')
        tool = Path(c['tool_root'])
        core, gates = read(remember(c['core'])), read(remember(c['gates']))
        inputs = read(tool / 'arm-workqueue/inputs.json')
        require(core.get('kind') == 'arm-workqueue-core-build' and core.get('passed') is True and core['inputs'] == inputs and len(inputs['patches']) == c['expected_patch_count'], 'current core qualification refused')
        require(gates.get('kind') == c['gate_kind'] and gates.get('passed') is True and gates.get('core_record') == c['core']['path'] and gates.get('core_sha256') == c['core']['sha256'] and all(gates.get(k) is True for k in GATES), 'current gates refused')
        require(gates['source_export'] == c['source_export'] and gates['source_commit'] == c['source_commit'] and gates['tool_root'] == c['tool_root'] and gates['inputs_sha256'] == sha(tool / 'arm-workqueue/inputs.json'), 'gate source binding differs')
        require(len(gates['steps']) == len({x['name'] for x in gates['steps']}) == c['expected_gate_count'] and all(x.get('exit') == 0 and not x.get('timed_out') for x in gates['steps']), 'incomplete fresh gate set')
        require(gates['authenticated_input_postcheck']['changed'] == [], 'gate source postcheck failed')
        # Gate receipts record some inputs through '..' (arm-workqueue/../arm-cpu-query);
        # pin the file each recorded path actually names, with the recorded digest.
        for path, digest in gates['authenticated_files'].items(): remember({'path': str(Path(path).resolve(strict=True)), 'sha256': digest})
        build = core['build']; require(len(build['artifacts']) == 6, 'six core artifacts required')
        for value in build['artifacts'].values(): remember(value)
        require({x['key']: {k: x[k] for k in ('path', 'sha256')} for x in gates['core_artifacts']} ==
                {k: {z: v[z] for z in ('path', 'sha256')} for k, v in build['artifacts'].items()}, 'gate/core artifact binding differs')
        h = load('ca_frozen_hello', HELPER); h.limits = lambda: LIMITS.copy()
        record['reused_helper_files'] = h.check_reused_files()
        guard = load('ca_source_guard', tool / 'arm-cpu-query/source_guard.py')
        record['source_write_guard'] = {'abi': guard.restrict([run]), 'allowed_outputs': [str(run)]}
        record['lane'] = h.verify_lane(); record['host_abi'] = h.verify_host_abi(build)
        record['default_release'] = h.default_release({**build, 'source_dir': build['source_tree']})
        remember({'path': record['default_release']['source'], 'sha256': record['default_release']['source_sha256']})
        owner = c['source_owner']; lane = h.LOCK['compiler']
        require(owner['sdk_root'] == str(Path(lane['root']) / lane['sdk']) and owner['pins']['clang']['path'] == h.lane_path('clang') and owner['pins']['ld']['path'] == h.lane_path('ld') and owner['pins']['native_lock']['path'] == str(FROZEN / 'native-build/inputs.lock.json'), 'compiler lane/source plan disagree')
        require(subprocess.check_output(['/usr/bin/git', 'rev-parse', 'HEAD'], cwd=tool, text=True, timeout=15).strip() == c['source_export'], 'tool export differs')
        for value in owner['pins'].values(): remember(value)
        u = load('ca_runtime_reader', tool / 'ui-frame-probe/run.py')
        remember({'path': str(FORMAL), 'sha256': FORMAL_SHA})   # pinned evidence of this probe, not a runtime input
        runtime = u.selected_runtime(argparse.Namespace(runtime_composition=Path(c['runtime_composition']), runtime_receipt=c['runtime_receipt']), h, run, command)
        require(owner['pins']['quartzcore']['path'] == str(Path(runtime['runtime_root']) / 'System/Library/Frameworks/QuartzCore.framework/QuartzCore'), 'runtime/QuartzCore path disagreement')
        record['runtime'] = {k: v for k, v in runtime.items() if k != 'manifest'}
        source = run / 'fixture'; source.mkdir(mode=0o700)
        for name, digest in FIXTURE.items():
            p = remember({'path': str(Path(c['fixture_dir']) / name), 'sha256': digest})
            destination = source / name; destination.parent.mkdir(exist_ok=True); shutil.copyfile(p, destination)
        write(run / 'source-owner.json', owner)
        sc = load('ca_source_config', source / 'source_config.py'); sc.configure(run / 'source-owner.json', source / 'build')
        plan = read(source / 'build/build-plan.json'); binding = source / 'build/binding.json'
        require(plan['fixture_environment'] == {'CA_FORCE_LOCAL_SERVER': '1'}, 'unexpected fixture-only environment')
        command('compile', plan['compile_argv']); command('link', plan['link_argv'])
        binary = source / 'build/ca_fixture'; record['native_header'] = h.require_runnable(h.describe_fixture(str(binary)))
        prefix, files = h.make_prefix(str(run), build, str(binary)); frames = Path(prefix) / 'frames'; frames.mkdir(mode=0o700)
        additions = load('ca_additions', tool / 'ui-runtime-inputs/additions.py')
        added = additions.install(c['runtime_additions'], c['runtime_additions_receipt'], prefix, files)
        shutil.copyfile(binding, frames / 'binding.json'); require(sha(binding) == sha(frames / 'binding.json'), 'binding copy differs')
        files['frames/binding.json'] = sha(binding)
        nonce = secrets.token_hex(16); guest = '/frames/ca-fixture-' + nonce
        env = h.base_env(prefix, runtime, {h.PROFILE_VARIABLE: 'experimental-darwin23', h.EMULATION_VARIABLE: h.EMULATION, **plan['fixture_environment']})
        # The simulator launch environment app-runner/run.py gives the app. Without
        # SIMULATOR_ROOT, libsystem_featureflags' _os_feature_search_path_immutable traps
        # (brk 0xb001) during image initialization (ca-fixture-20261031T222051Z-7e948a).
        (Path(prefix) / 'shared-resources').mkdir()
        for relative in ['Library/Preferences', 'Library/Caches', 'Library/Application Support', 'Documents', 'tmp']:
            (Path(prefix) / 'Users/runner' / relative).mkdir(parents=True)
        env.update(SIMULATOR_ROOT=env['DYLD_ROOT_PATH'], SIMULATOR_SHARED_RESOURCES_DIRECTORY='/shared-resources',
                   HOME='/Users/runner', CFFIXED_USER_HOME='/Users/runner')
        argv = [build['artifacts'][h.MLDR]['path'], prefix + '/bin/hello', '--fixture-only', '/frames/binding.json', guest, nonce]
        record.update(prefix=prefix, prefix_files=files, nonce=nonce, native_argv=argv, native_environment=env, binding=ref(binding), fixture_alarm_seconds=25)
        server = h.Server(str(run), build, prefix)
        try:
            with server:
                record['target_execution_attempted'] = True
                command('native', argv, env, 30)
        finally:
            if hasattr(server, 'proc'): h.kill_session(server.proc.pid)
            record['server'] = getattr(server, 'record', {'argv': server.argv, 'startup_completed': False, 'log': str(run / 'server.log')})
        record['independent_verification'] = verify_bytes_and_events((run / 'native.stdout').read_text(), frames, guest, nonce, frames / 'binding.json')
        record['runtime_additions'] = additions.after(added)
        command('runtime-after', [sys.executable, '-B', '-I', tool / 'ui-runtime-inputs/inputs.py', 'verify', '--directory', c['runtime_composition'], '--receipt', c['runtime_receipt'], '--out', run / 'runtime-after.json'])
        require(read(run / 'runtime-after.json')['pass'] is True, 'runtime postcheck refused')
        record['lane_after'] = h.verify_lane()
        require(record['lane_after'] == record['lane'], 'compiler lane changed after execution')
        record['native_fixture_completed'] = True
    except BaseException as error:
        record['errors'].append(repr(error))
    finally:
        changed = []
        for p, digest in pins.items():
            try:
                if not Path(p).is_file() or sha(p) != digest: changed.append(p)
            except OSError: changed.append(p)
        if 'prefix' in locals():
            for relative, digest in files.items():
                p = Path(prefix) / relative
                try:
                    if not p.is_file() or p.is_symlink() or sha(p) != digest: changed.append(str(p))
                except OSError: changed.append(str(p))
        try:
            require(tree(c['tool_root']) == c['tool_tree_sha256'] and tree(FROZEN) == c['frozen_tree_sha256'], 'source tree changed after execution')
        except Exception as error: record['errors'].append(repr(error))
        record['source_core_gate_postcheck'] = {'files': len(pins), 'changed': changed}
        record['fixture_succeeded'] = record.get('native_fixture_completed', False) and not changed and not record['errors']
        record['backend_diagnostic_gate'] = 'unmeasured: genuine Encoder/decoder/SWContext trace required separately'
        record['status'] = 'fixture-succeeded-backend-unqualified' if record['fixture_succeeded'] else 'fixture-unpassed'
        save(); print(json.dumps({'run': str(run), 'result': ref(run / 'result.json'), 'fixture_succeeded': record['fixture_succeeded'], 'backend_qualified': False, 'app_qualified': False}))
    return 0 if record['fixture_succeeded'] else 1


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument('--prepare', type=Path, metavar='OWNER_JSON')
    mode.add_argument('--emit-only', action='store_true')
    mode.add_argument('--run-native', action='store_true')
    ap.add_argument('--out', type=Path)
    ap.add_argument('--config', type=Path)
    ap.add_argument('--config-sha256')
    a = ap.parse_args()
    try:
        if a.prepare:
            require(a.out is not None, '--out required'); print(json.dumps(prepare(a.prepare, a.out))); return 0
        require(a.config is not None and a.config_sha256, 'explicit --config and --config-sha256 required')
        config_pin = {'path': str(a.config), 'sha256': a.config_sha256}
        c = read(pin(config_pin)); check_config(c)
        if a.emit_only:
            print(json.dumps({'status': 'source_recipe_only_no_execution', 'limits': LIMITS,
                'native_entrypoint': [sys.executable, '-B', '-I', c['adapter']['path'], '--run-native', '--config', str(a.config), '--config-sha256', a.config_sha256],
                'compile_link_source': str(Path(c['fixture_dir']) / 'source_config.py'),
                'native_cli': ['mldr', 'FRESH_PREFIX/bin/hello', '--fixture-only', '/frames/binding.json', '/frames/ca-fixture-NONCE', '32_LOWERCASE_HEX_NONCE'],
                'fixture_succeeded': False, 'backend_qualified': False, 'app_qualified': False}, indent=2)); return 0
        return run_native(c, config_pin)
    except (ValueError, KeyError, TypeError, OSError) as error:
        print(json.dumps({'status': 'refused', 'reason': str(error), 'fixture_succeeded': False}), file=sys.stderr); return 65


if __name__ == '__main__':
    raise SystemExit(main())
