#!/usr/bin/env python3
"""Genuine QuartzCore render server feeding an owned framebuffer: the provider-buffer fixture.

Compiles Sol's genuine_ca_output.m (the provider's genuine CA server/virtual display/buffer module)
with provider_buffer_fixture.m using the pinned SDK lane, runs it once in a fresh prefix with the CA
fixture's runtime composition, additions and simulator launch environment, and checks its two
actual copy rows, its final line and the destination file's bytes. The fixture scopes
CA_FORCE_LOCAL_SERVER inside its own initialization; the launch environment never carries it.
Pinning, gate/core binding, runtime and helper checks come from the authenticated arm-ca-fixture
adapter. Independent 32x32 fixture only: no app, foreign attachment, presentation or input credit.

--fixture foreign-two-process runs foreign_layer_fixture.m instead (handoff 808249de): the provider
runs its producer as a fresh mldr exec through arm-display/linux_child.c, serves it a registry built
on arm-display/bootstrap_wire.h, and hosts the producer's actual context in its own root. Success is
two audited, changed, exact foreign frames; production attachment stays ENOTSUP.

--fixture first-hosted-frame exercises the NEW default-off project API with one
controlled READY/producer flush-sync frame then RELEASE. No colored provider
baseline, custom renderer/copy, real FBS settings decode, app or presentation
qualification. Native owner only; this candidate is not executed by the author.

--fixture later-hosted-frame uses the SAME producer/root for first red-green
then later blue-green via the public first/next APIs. Accepted audited READY
precedes every API request; unchanged snapshots are refused without copying,
first stays terminal and a changed full64 provenance retires updates. Only this
controlled protocol is driven here; real app later-clock scheduling is owner work.

--fixture current-scene-snapshot uses NEW producer context/root B in the SAME
admitted process after context/root A's first copy. Empty and unsupported current
snapshots copy nothing; genuine READY B precedes exact changed public current-API
copy. --current-retirement-case selects one terminal scope fault per fresh run.
No FBS decode, newest-commit fence, app, input or production qualification.
"""
import argparse
import importlib.util
import json
import os
from pathlib import Path
import platform
import secrets
import shutil
import signal
import subprocess
import sys
import time

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
SOURCES = {'genuine_ca_output.m': '691585c5265464f881a51645d79e6698b748051e06222f8b95ab4c462cb1ac3b',
           'genuine_ca_output.h': '7b2d56e7c276235ee8ddc4cd1cb9d638ad1d4740cf64939fc3e4c67b0390a1f7',
           'genuine_ca_startup.h': '85ee3906ea8916518a000c64b6cfa3c6b51269e4d5bcc224acf9e2a5abe2b57d'}
FIXTURES = {'provider-buffer': ('provider_buffer_fixture.m', '4c86dc23c9b3663c20e2d49e9027b66254d79960bac88df1ac3083f7ab0f8d87'),
            'foreign-two-process': ('foreign_layer_fixture.m', 'edb10bce9f6939774a8cbfd7baad9fa5bdfc10f51cf994f32789a353b6813de3'),
            'first-hosted-frame': ('first_hosted_frame_fixture.m', '2160aff508da369d64679378bdba15589bfe5c610e673f76c926eef53d0f2264'),
            'later-hosted-frame': ('later_hosted_frame_fixture.m', '9bbb85a957715d9589c7482534ff80800c49140dfd6f446e469602333d64086c'),
            'current-scene-snapshot': ('current_scene_snapshot_fixture.m', '4db19ac76d5733e4eb92477c2516cf28c07c4bb660f2406e976087d1ace1327b')}
# Existing Linux child exec and bootstrap registry code the foreign fixture reuses unchanged.
FOREIGN_REUSED = {'arm-display/bootstrap_wire.h': '6cfa61f01de070be70c39bb459aa62cba6bed51383ee1b28e2a74ffea026d63b',
                  'arm-display/linux_child.c': '9da6f5a2ed83842dd51a7e6f4c2c537c7d3f8416d4ba699b9e64987022cda15f'}
INCLUDED = {'arm-frontboard-provider/provider_bridge.h': '3bcca103334a2ef4ae57c40cadad930565fa5bdbc63d63a501d9f31b43440430',
            'arm-frontboard-provider/cv_client_settings_consumer.h': '6470ea2c717f9165c6625370b59be90793fb8a6cb46391f73a51b8d7e0a3c737',
            'arm-ca-fixture/fixture/ca_fixture_api.h': 'c22253a986537ac7ec4dda12c88a58d811c626fd708ab44526a75b5bf8c0a6b3'}
# BGRA and RGBA hashes swap between passes: R/B conversion maps one fixture image onto the other.
ORACLES = {0: ('d8d8c8b3a38088b93be4fbcf02aa9ef2b7383eb267ad56f2bf79e6d47afe4a39', '531b42afea4ea2a6c8dac4c2bcb69b70d38b405f2256530effad6a4deb9991b9'),
           1: ('531b42afea4ea2a6c8dac4c2bcb69b70d38b405f2256530effad6a4deb9991b9', 'd8d8c8b3a38088b93be4fbcf02aa9ef2b7383eb267ad56f2bf79e6d47afe4a39')}
FINAL = {'fixture_passed': True, 'presentation_passed': False, 'foreign_attachment_supported': False, 'unchanged_refused': True}
FOREIGN_FINAL = {'role': 'provider', 'stage': 'final', 'producer_exit': 0, 'registry_audit_refusals': 0, 'production_attach_enotsup': True,
                 'two_changed_foreign_fixture_frames_passed': True, 'foreign_attachment_supported_in_production': False,
                 'presentation_passed': False, 'Demoapp_success': False}


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--config', type=Path, required=True)
    ap.add_argument('--config-sha256', required=True)
    ap.add_argument('--fixture', choices=sorted(FIXTURES), default='provider-buffer')
    ap.add_argument('--current-retirement-case', choices=('child', 'generation', 'resource'), default='child')
    args = ap.parse_args()
    current_scene = args.fixture == 'current-scene-snapshot'
    first_hosted = args.fixture == 'first-hosted-frame'
    later_hosted = args.fixture == 'later-hosted-frame'
    foreign = args.fixture in ('foreign-two-process', 'first-hosted-frame', 'later-hosted-frame', 'current-scene-snapshot')
    fixture, fixture_sha = FIXTURES[args.fixture]
    sources = dict(SOURCES, **{fixture: fixture_sha})
    c = json.loads(args.config.read_text())
    spec = importlib.util.spec_from_file_location('ca_adapter', c['adapter']['path'])
    A = importlib.util.module_from_spec(spec); spec.loader.exec_module(A)
    require, pin, ref, read, sha = A.require, A.pin, A.ref, A.read, A.sha
    pin({'path': str(args.config.resolve()), 'sha256': args.config_sha256}); pin(c['adapter'])
    require(Path(c['adapter']['path']) == Path(c['tool_root']) / 'arm-ca-fixture/adapter.py', 'adapter outside the tool export')
    require(HERE == Path(c['tool_root']) / 'arm-genuine-ca', 'runner outside the tool export')
    require(platform.system() == 'Linux' and platform.machine() == 'aarch64', 'native execution requires Linux aarch64')
    import resource
    os.umask(0o077)
    root = A.absolute(c['output_root'])
    require(root == Path('/run/ios-linux-lab-' + str(os.getuid())), 'private output root refused')
    os.sched_setaffinity(0, {4, 5})
    resource.setrlimit(resource.RLIMIT_AS, (12884901888, 12884901888)); resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    run = root / ('genuine-ca-' + time.strftime('%Y%m%dT%H%M%SZ', time.gmtime()) + '-' + secrets.token_hex(3))
    run.mkdir(mode=0o700); (run / 'tmp').mkdir(mode=0o700)
    os.environ.clear()
    os.environ.update(PATH='/usr/bin:/bin', LANG='C', LC_ALL='C', PYTHONDONTWRITEBYTECODE='1', GIT_OPTIONAL_LOCKS='0',
                      GIT_NO_LAZY_FETCH='1', TMPDIR=str(run / 'tmp'), ARM_RUNTIME_OUTPUT_ROOT=str(root))
    record = {'kind': 'genuine-ca-current-scene-snapshot-fixture' if current_scene else ('genuine-ca-later-hosted-frame-fixture' if later_hosted else ('genuine-ca-first-hosted-frame-fixture' if first_hosted else ('genuine-ca-foreign-two-process-fixture' if foreign else 'genuine-ca-provider-buffer-fixture'))), 'scope': __doc__, 'steps': [], 'errors': [], 'passed': False,
              'fixture_passed': False, 'presentation_passed': False, 'foreign_attachment_supported': False,
              'app_qualified': False, 'config': ref(args.config.resolve())}
    pins, h = {}, None

    def save():
        (run / 'result.json').write_text(json.dumps(record, indent=2, sort_keys=True) + '\n')

    def remember(value):
        p = pin(value); pins[str(p)] = value['sha256']; return p

    def command(name, argv, env=None, seconds=90):
        step = {'name': name, 'argv': A.LIMITS + list(map(str, argv)), 'timeout_seconds': seconds, 'timed_out': False}
        record['steps'].append(step); save()
        with (run / (name + '.stdout')).open('xb') as out, (run / (name + '.stderr')).open('xb') as err:
            child = subprocess.Popen(step['argv'], stdout=out, stderr=err, stdin=subprocess.DEVNULL, env=env, cwd=run, start_new_session=True)
            try:
                step['exit'] = child.wait(timeout=seconds)
            except subprocess.TimeoutExpired:
                os.killpg(child.pid, signal.SIGKILL); step.update(exit=child.wait(timeout=10), timed_out=True)
            finally:
                if h is not None:
                    h.kill_session(child.pid)
        step.update(stdout=ref(run / (name + '.stdout')), stderr=ref(run / (name + '.stderr'))); save()
        require(step['exit'] == 0 and not step['timed_out'], name + ' failed/timeout/signal')
        return step

    try:
        remember({'path': str(args.config.resolve()), 'sha256': args.config_sha256}); remember(c['adapter'])
        remember({'path': str(A.HELPER), 'sha256': A.HELPER_SHA})
        remember({'path': str(HERE / 'run.py'), 'sha256': sha(HERE / 'run.py')})
        for name, digest in sources.items():
            remember({'path': str(HERE / name), 'sha256': digest})
        tool = Path(c['tool_root'])
        # The control runs from its own export; gates and inputs still bind to the core's build export.
        require(subprocess.check_output(['/usr/bin/git', 'rev-parse', 'HEAD'], cwd=tool, text=True, timeout=15).strip() == c['control_export'], 'tool export differs')
        core, gates = read(remember(c['core'])), read(remember(c['gates']))
        inputs = read(tool / 'arm-workqueue/inputs.json')
        require(core.get('kind') == 'arm-workqueue-core-build' and core.get('passed') is True and core['inputs'] == inputs
                and len(inputs['patches']) == c['expected_patch_count'], 'current core qualification refused')
        require(gates.get('kind') == c['gate_kind'] and gates.get('passed') is True and gates.get('core_record') == c['core']['path']
                and gates.get('core_sha256') == c['core']['sha256'] and all(gates.get(k) is True for k in A.GATES), 'current gate receipt refused')
        require(gates['source_export'] == c['source_export'] and gates['source_commit'] == c['source_commit']
                and gates['inputs_sha256'] == sha(tool / 'arm-workqueue/inputs.json'), 'gate source binding differs')
        require(len(gates['steps']) == len({x['name'] for x in gates['steps']}) == 36
                and all(x.get('exit') == 0 and not x.get('timed_out') for x in gates['steps']), 'incomplete fresh gate set')
        for path, digest in gates['authenticated_files'].items():
            remember({'path': str(Path(path).resolve(strict=True)), 'sha256': digest})
        build = core['build']; require(len(build['artifacts']) == 6, 'six core artifacts required')
        for value in build['artifacts'].values():
            remember(value)
        h = A.load('url_frozen_hello', A.HELPER); h.limits = lambda: A.LIMITS.copy()
        record['reused_helper_files'] = h.check_reused_files()
        guard = A.load('url_source_guard', tool / 'arm-cpu-query/source_guard.py')
        record['source_write_guard'] = {'abi': guard.restrict([run]), 'allowed_outputs': [str(run)]}
        record['lane'] = h.verify_lane(); record['host_abi'] = h.verify_host_abi(build)
        u = A.load('url_runtime_reader', tool / 'ui-frame-probe/run.py')
        formal = read(remember({'path': str(A.FORMAL), 'sha256': A.FORMAL_SHA}))
        runtime = u.selected_runtime(argparse.Namespace(runtime_composition=Path(c['runtime_composition']), runtime_receipt=c['runtime_receipt']), h, formal, run, command)
        record['runtime'] = {k: v for k, v in runtime.items() if k != 'manifest'}
        lane = h.LOCK['compiler']; sdk = Path(lane['root']) / lane['sdk']
        # Sources and the three included headers are copied into the run so the compiler reads only pinned bytes.
        source = run / 'src'; source.mkdir(mode=0o700)
        for name, digest in sources.items():
            shutil.copyfile(HERE / name, source / name); require(sha(source / name) == digest, 'source copy differs')
        for relative, digest in {**INCLUDED, **(FOREIGN_REUSED if foreign else {})}.items():
            p = remember({'path': str(tool / relative), 'sha256': digest})
            shutil.copyfile(p, source / p.name); require(sha(source / p.name) == digest, 'header copy differs')
        record['compiler'] = {'clang': ref(h.lane_path('clang')), 'ld': ref(h.lane_path('ld')), 'sdk_settings': ref(sdk / 'SDKSettings.json')}
        objects = []
        for name in ('genuine_ca_output.m', fixture):
            obj = source / (name[:-2] + '.o'); objects.append(obj)
            command('compile-' + name[:-2], [h.lane_path('clang'), '-target', 'arm64-apple-ios15.1-simulator', '-isysroot', sdk,
                    '-fobjc-arc', '-fblocks', '-O0', '-g', '-Wall', '-Wextra', '-Werror', '-I', source,
                    '-DCVGCA_MODULE_SHA256="%s"' % SOURCES['genuine_ca_output.m'],
                    '-DCVGCA_FIXTURE_SHA256="%s"' % fixture_sha, '-c', source / name, '-o', obj])
        if foreign:
            # The unchanged raw clone/execve boundary, compiled as DisplayHost compiles it.
            obj = source / 'linux_child.o'; objects.append(obj)
            command('compile-linux_child', [h.lane_path('clang'), '-target', 'arm64-apple-ios15.1-simulator', '-isysroot', sdk,
                    '-fblocks', '-O0', '-g', '-Wall', '-Wextra', '-Werror', '-c', source / 'linux_child.c', '-o', obj])
        binary = source / fixture[:-2]
        command('link', [h.lane_path('ld'), '-arch', 'arm64', '-platform_version', 'ios-simulator', '15.1', '26.5', '-syslibroot', sdk,
                         '-undefined', 'error', '-twolevel_namespace', '-no_adhoc_codesign', '-pie', '-o', binary,
                         *objects, '-lSystem', '-lobjc', '-framework', 'Foundation', '-framework', 'CoreFoundation',
                         '-framework', 'QuartzCore', '-framework', 'CoreGraphics'])
        record['native_header'] = h.require_runnable(h.describe_fixture(str(binary)))
        prefix, files = h.make_prefix(str(run), build, str(binary))
        additions = A.load('url_additions', tool / 'ui-runtime-inputs/additions.py')
        added = additions.install(c['runtime_additions'], c['runtime_additions_receipt'], prefix, files)
        env = h.base_env(prefix, runtime, {h.PROFILE_VARIABLE: 'experimental-darwin23', h.EMULATION_VARIABLE: h.EMULATION})
        # The same simulator launch environment the CA fixture and demoapp-launch give their binaries.
        (Path(prefix) / 'shared-resources').mkdir()
        for relative in ['Library/Preferences', 'Library/Caches', 'Library/Application Support', 'Documents', 'tmp']:
            (Path(prefix) / 'Users/runner' / relative).mkdir(parents=True)
        env.update(SIMULATOR_ROOT=env['DYLD_ROOT_PATH'], SIMULATOR_SHARED_RESOURCES_DIRECTORY='/shared-resources',
                   HOME='/Users/runner', CFFIXED_USER_HOME='/Users/runner')
        view = c.get('resource_view')
        if view is not None:
            require(set(view) <= {'font', 'glyph', 'icu'} and 'font' in view, 'resource view inputs are font, glyph and icu only')
            rv = A.load('url_resource_view', tool / 'ui-runtime-inputs/resource_view.py')
            record['resource_view_source_sha256'] = sha(tool / 'ui-runtime-inputs/resource_view.py')
            pair = lambda key: (view[key]['directory'], view[key]['receipt_sha256']) if key in view else (None, None)
            record['resource_view'] = rv.install(*pair('font'), prefix, runtime['runtime_root'],
                glyph_directory=pair('glyph')[0], glyph_digest=pair('glyph')[1],
                icu_directory=pair('icu')[0], icu_digest=pair('icu')[1])
            # The demoapp-launch root policy (run.py): both simulator roots name the view;
            # the loader follows it only when the view carries the pinned image copies.
            env['SIMULATOR_ROOT'] = env['IPHONE_SIMULATOR_ROOT'] = '/Volumes/SystemRoot' + record['resource_view']['view_root']
            if record['resource_view'].get('dyld_root'):
                env['DYLD_ROOT_PATH'] = '/Volumes/SystemRoot' + record['resource_view']['dyld_root']
        record['icu_requested'] = bool(view and 'icu' in view)
        record['effective_roots'] = {k: env.get(k) for k in ('SIMULATOR_ROOT', 'IPHONE_SIMULATOR_ROOT', 'DYLD_ROOT_PATH')}
        if foreign:
            # demoapp-launch's software-display input naming the owned registry. The sim libxpc
            # initializer latches services unavailable without it (getenv at 0x1be84) before
            # consulting the inherited right (genuine-ca-20261101T034314Z-e1fa80); with it, the
            # actual inherited right decides.
            env['XPC_SIMULATOR_LAUNCHD_NAME'] = 'com.rowan.ios-linux.display.bootstrap'
        require('CA_FORCE_LOCAL_SERVER' not in env, 'launch environment must not carry the local-server flag')
        (Path(prefix) / 'frames').mkdir(mode=0o700)
        # The pinned QuartzCore by the same /Volumes/SystemRoot spelling the loader maps it under.
        quartzcore = '/Volumes/SystemRoot' + str(Path(runtime['runtime_root']) / 'System/Library/Frameworks/QuartzCore.framework/QuartzCore')
        mldr = build['artifacts'][h.MLDR]['path']
        if foreign:
            # The provider re-executes its own image (/bin/hello under this prefix) as the producer.
            require(Path(env['__mldr_sockpath']).parent == Path(prefix) and env['__mldr_vchroot'] == prefix, 'mldr socket/prefix layout')
            argv = [mldr, prefix + '/bin/hello', '--provider', quartzcore, '/frames/current-scene-snapshot.rgba' if current_scene else ('/frames/later-hosted-frame.rgba' if later_hosted else ('/frames/first-hosted-frame.rgba' if first_hosted else '/frames/foreign-layer.rgba')), mldr, env['__mldr_sockpath'], prefix]
        else:
            argv = [mldr, prefix + '/bin/hello', '--fixture-only', quartzcore, '/frames/provider-buffer.rgba']
        if current_scene:
            argv.append(args.current_retirement_case)
            record['retirement_case'] = args.current_retirement_case
            # Host Linux watchdog, independent of all Darling signal masks/private
            # calls. One whole-fixture 25s SIGKILL group deadline, under the
            # existing 29s controller cleanup. No old fixture recipe is changed.
            timeout = remember(c['native_timeout'])
            require(timeout == Path('/usr/bin/timeout'), 'only the pinned GNU timeout tool is admitted')
            record['native_hard_stop'] = dict(c['native_timeout'], seconds=25, signal='SIGKILL',
                                             scope='whole new provider/producer fixture process group')
            argv = [str(timeout), '--signal=KILL', '25s', *argv]
        record.update(prefix=prefix, native_argv=argv, native_environment=env)
        server = h.Server(str(run), build, prefix)
        try:
            with server:
                command('native', argv, env, 29)
        finally:
            if hasattr(server, 'proc'):
                h.kill_session(server.proc.pid)
            record['server'] = getattr(server, 'record', {'log': str(run / 'server.log')})
        out = (run / 'native.stdout').read_text()
        rows = [json.loads(line) for line in out.splitlines() if line.startswith('{')]
        if current_scene:
            check_current_snapshot(rows, record, Path(prefix), require, sha, ref, sources, args.current_retirement_case)
        elif first_hosted or later_hosted:
            check_first_hosted(rows, record, Path(prefix), require, sha, ref, sources, later=later_hosted)
        elif foreign:
            check_foreign(rows, record, Path(prefix), require, sha, ref, sources)
        else:
            check_provider_buffer(rows, record, Path(prefix), require, sha, ref)
        record['fixture_passed'] = True
        record['runtime_additions'] = additions.after(added)
        if record.get('resource_view'):
            record['resource_view'] = rv.after(record['resource_view'])
        command('runtime-after', [sys.executable, '-B', '-I', tool / 'ui-runtime-inputs/inputs.py', 'verify', '--directory', c['runtime_composition'],
                                  '--receipt', c['runtime_receipt'], '--out', run / 'runtime-after.json'])
        require(read(run / 'runtime-after.json')['pass'] is True, 'runtime postcheck refused')
        require(h.verify_lane() == record['lane'], 'compiler lane changed after execution')
        record['passed'] = True
    except BaseException as error:
        record['errors'].append(repr(error))
    finally:
        changed = []
        for p, digest in pins.items():
            try:
                if not Path(p).is_file() or sha(p) != digest:
                    changed.append(p)
            except OSError:
                changed.append(p)
        record['source_core_gate_postcheck'] = {'files': len(pins), 'changed': changed}
        if changed:
            record['passed'] = False
        save()
        print(json.dumps({'run': str(run), 'result': ref(run / 'result.json'), 'passed': record['passed'],
                          'fixture_passed': record['fixture_passed'], 'copies': record.get('copies'), 'final': record.get('final'),
                          'native_exit': [x.get('exit') for x in record['steps'] if x['name'] == 'native'],
                          'errors': record['errors']}))
    return 0 if record['passed'] else 1


def check_provider_buffer(rows, record, prefix, require, sha, ref):
    require(len(rows) == 3, 'expected two copy rows and one final line')
    for index in (0, 1):
        r = rows[index]
        require(r.get('stage') == 'actual_fixture_copy' and r.get('pass') == index and r.get('region_match') is True and
                r.get('module_sha256') == SOURCES['genuine_ca_output.m'] and r.get('fixture_sha256') == FIXTURES['provider-buffer'][1] and
                (r.get('actual_bgra_sha256'), r.get('owned_rgba_sha256')) == ORACLES[index], 'copy row %d differs' % index)
    require(rows[2] == FINAL, 'final fixture line differs')
    destination = prefix / 'frames/provider-buffer.rgba'
    require(destination.is_file() and not destination.is_symlink() and destination.stat().st_size == 4096, 'destination file missing')
    require(sha(destination) == ORACLES[1][1], 'destination bytes are not the final RGBA frame')
    record['copies'] = rows[:2]; record['final'] = rows[2]; record['destination'] = ref(destination)


def check_foreign(rows, record, prefix, require, sha, ref, sources):
    """Provider and producer rows share stdout; each phase must appear once, in protocol order."""
    record['foreign_rows'] = rows
    # The producer's exec row races the provider's launch/admission rows; every later row is
    # written before the command that lets the other process continue, so it is ordered.
    stages = [(r.get('role'), r.get('stage'), r.get('pass')) for r in rows]
    require(len(stages) == 10 and stages[4:] == [('producer', 'ready', 0), ('provider', 'foreign_copy', 0), ('producer', 'ready', 1),
            ('provider', 'foreign_copy', 1), ('producer', 'released', None), ('provider', 'final', None)] and
            [x for x in stages[:4] if x[0] == 'provider'] == [('provider', 'baseline', None), ('provider', 'producer-exec', None),
            ('provider', 'admitted', None)] and stages[0] == ('provider', 'baseline', None) and
            ('producer', 'exec', None) in stages[1:4], 'foreign protocol row order differs: %r' % (stages,))
    baseline, launched, admitted = [r for r in rows[:4] if r['role'] == 'provider']
    exec_ = next(r for r in rows[:4] if r['role'] == 'producer')
    ready0, copy0, ready1, copy1, released, final = rows[4:]
    require(final.get('registry_requests', 0) >= 1 and {k: final.get(k) for k in FOREIGN_FINAL} == FOREIGN_FINAL, 'final foreign line differs')
    child = launched['child_pid']
    # The producer's own task audit must be the tuple the provider froze from kernel trailers.
    require(exec_['pid'] == child and exec_['audit_words'] == admitted['audit_words'] and admitted['audit_words'][5] == child and
            exec_['ca_force_local_server_absent'] is True and exec_['server_started_here'] is False, 'producer exec identity/audit differs')
    require(baseline['own_context_id'] and baseline['actual_bgra_sha256'] not in (ORACLES[0][0], ORACLES[1][0]), 'baseline refused')
    for index, ready, copy in ((0, ready0, copy0), (1, ready1, copy1)):
        require(ready['context_id'] == copy['ready_context_id'] == copy['hosted_context_id'] == ready0['context_id'] and
                ready['root_render_id'] == copy['ready_root_render_id'] == ready0['root_render_id'] and ready['commit_flush_returned'] is True and
                ready['synchronize_entry_ns'] <= ready['synchronize_return_ns'] and copy['own_context_id'] == baseline['own_context_id'] and
                copy['own_context_id'] != ready['context_id'] and copy['audit_words'] == admitted['audit_words'] and
                copy['provider_synchronize_entry_ns'] <= copy['provider_synchronize_return_ns'] and copy['render_layer_returned'] is True and
                copy['full_frame_match'] is True and copy['changed_from_prior'] is True and copy['changed_from_baseline'] is True and
                copy['lease_revalidated'] is True and copy['module_sha256'] == SOURCES['genuine_ca_output.m'] and
                copy['fixture_sha256'] == sources['foreign_layer_fixture.m'] and
                (copy['actual_bgra_sha256'], copy['owned_rgba_sha256']) == ORACLES[index] and copy['destination_rgba_sha256'] == ORACLES[index][1] and
                (copy['buffer']['width'], copy['buffer']['height'], copy['buffer']['data_nonnull']) == (32, 32, 1) and
                copy['render_display_name'] == baseline['render_display_name'] == 'LCD',
                'foreign pass %d differs' % index)
    # Producer synchronize returned before the provider began hosting that pass.
    require(ready0['synchronize_return_ns'] < copy0['provider_synchronize_entry_ns'] and
            ready1['synchronize_return_ns'] < copy1['provider_synchronize_entry_ns'], 'producer synchronize did not precede hosting')
    require(released['context_id'] == ready0['context_id'], 'producer release identity differs')
    destination = prefix / 'frames/foreign-layer.rgba'
    require(destination.is_file() and not destination.is_symlink() and destination.stat().st_size == 4096, 'destination file missing')
    require(sha(destination) == ORACLES[1][1], 'destination bytes are not the final RGBA frame')
    record['copies'] = [copy0, copy1]; record['final'] = final; record['destination'] = ref(destination)
    record['two_changed_foreign_fixture_frames_passed'] = True


def check_first_hosted(rows, record, prefix, require, sha, ref, sources, later=False):
    """Public hosted APIs only; producer READY, no synthetic provider baseline."""
    name = 'later_hosted_frame' if later else 'first_hosted_frame'
    fixture = name + '_fixture.m'
    record['later_hosted_rows' if later else 'first_hosted_rows'] = rows
    stages = [(r.get('role'), r.get('stage'), r.get('pass')) for r in rows]
    tail = [('producer', 'ready', 0), ('provider', 'first_hosted_copy', 0)]
    if later:
        tail += [('producer', 'ready', 1), ('provider', 'next_hosted_copy', 1)]
    tail += [('producer', 'released', None), ('provider', 'final', None)]
    require(len(stages) == 3 + len(tail) and stages[3:] == tail and
            [s for s in stages[:3] if s[0] == 'provider'] == [('provider', 'producer-exec', None), ('provider', 'admitted', None)] and
            ('producer', 'exec', None) in stages[:3], 'hosted protocol order differs: %r' % (stages,))
    launched, admitted = [r for r in rows[:3] if r['role'] == 'provider']
    exec_ = next(r for r in rows[:3] if r['role'] == 'producer')
    ready, copy = rows[3:5]
    released, final = rows[-2:]
    child = launched['child_pid']
    require(exec_['pid'] == child and exec_['audit_words'] == admitted['audit_words'] == copy['audit_words'] and
            admitted['audit_words'][5] == child and exec_['ca_force_local_server_absent'] is True and
            launched['ca_force_local_server_absent'] is True and exec_['server_started_here'] is False,
            'first-hosted producer identity/audit differs')
    require(exec_['quartzcore_sha256'] == '674b61f7dcdf75c4590b383ebcbf1d75a54d7f8ed726919732d44d37e8b9ec51' and
            exec_['fixture_sha256'] == sources[fixture] and
            copy['module_sha256'] == SOURCES['genuine_ca_output.m'] and
            copy['fixture_sha256'] == sources[fixture], 'first-hosted source binding differs')
    require(ready['context_id'] != 0 and ready['root_render_id'] != 0 and copy['scene_layer'] ==
            {'context': ready['context_id'], 'render': ready['root_render_id'], 'level': 0, 'ordinal': 0} and
            copy['ready_context_id'] == released['context_id'] == ready['context_id'] and
            copy['ready_root_render_id'] == released['root_render_id'] == ready['root_render_id'] and
            copy['host_context'] != 0 and copy['host_context'] != ready['context_id'] and
            copy['generation'] == admitted['generation'] == 1, 'first-hosted full-width identity differs')
    require(ready['commit_flush_returned'] is True and
            ready['synchronize_entry_ns'] <= ready['synchronize_return_ns'] < copy['call_entry_ns'] <= copy['call_return_ns'],
            'controlled producer synchronize must precede new API entry')
    require(copy['display'] == launched['display'] and copy['display']['name'] == 'LCD' and
            copy['display']['bounds'] == [0, 0, 32, 32] and copy['display']['scale'] == 1 and
            copy['first_hosted_frame_copied'] is True and copy['full_frame_match'] is True and
            copy['lease_revalidated'] is True and copy['preflight_refusals_passed'] is True and
            copy['second_attempt_refused'] is True and copy['bytes'] == 4096 and copy['changed_from_prior_copy'] is False and
            (copy['actual_bgra_sha256'], copy['owned_rgba_sha256']) == ORACLES[0] and
            copy['destination_rgba_sha256'] == ORACLES[0][1], 'first-hosted readback/copy/refusals differ')
    require(all(copy[k] is False for k in ('presentation_passed', 'foreign_attachment_supported',
            'producer_root_render_id_verified', 'foreign_commit_fence_established', 'server_pid_ownership_proved')),
            'first-hosted claims exceeded measured scope')
    require(final['producer_exit'] == 0 and final['registry_requests'] >= 1 and final['registry_audit_refusals'] == 0 and
            final['production_attach_enotsup'] is True and final[name + '_fixture_passed'] is True and
            final['presentation_passed'] is False and final['Demoapp_success'] is False, 'first-hosted final differs')
    copies = [copy]
    if later:
        ready1, next_ = rows[5:7]
        require(ready1['context_id'] == ready['context_id'] == next_['ready_context_id'] and
                ready1['root_render_id'] == ready['root_render_id'] == next_['ready_root_render_id'] and
                next_['scene_layer'] == copy['scene_layer'] and next_['host_context'] == copy['host_context'] and
                next_['generation'] == copy['generation'] and next_['display'] == copy['display'] and
                next_['audit_words'] == copy['audit_words'], 'later snapshot changed identity/root/viewport')
        require(ready1['commit_flush_returned'] is True and
                ready1['synchronize_entry_ns'] <= ready1['synchronize_return_ns'] < next_['ready_accepted_ns'] <=
                next_['call_entry_ns'] <= next_['call_return_ns'] and
                ready['synchronize_return_ns'] < copy['ready_accepted_ns'] <= copy['call_entry_ns'] and
                copy['call_return_ns'] < ready1['synchronize_entry_ns'], 'later snapshot preceded accepted producer READY')
        require(next_['next_hosted_frame_copied'] is True and next_['changed_from_prior_copy'] is True and
                next_['bytes'] == 4096 and next_['full_frame_match'] is True and next_['lease_revalidated'] is True and
                next_['module_sha256'] == SOURCES['genuine_ca_output.m'] and next_['fixture_sha256'] == sources[fixture] and
                (next_['actual_bgra_sha256'], next_['owned_rgba_sha256']) == ORACLES[1] and
                next_['destination_rgba_sha256'] == ORACLES[1][1], 'later exact changed readback differs')
        require(all(r['unchanged_next_refused'] is True and r['unchanged_destination_untouched'] is True and
                    r['lease_calls'] == r['copy_calls'] == index + 1 for index, r in enumerate((copy, next_))) and
                next_['full64_rebind_retired'] is True and next_['first_api_remains_terminal'] is True,
                'unchanged no-copy or terminal/retirement checks differ')
        require(all(next_[k] is False for k in ('presentation_passed', 'foreign_attachment_supported',
                'producer_root_render_id_verified', 'foreign_commit_fence_established', 'server_pid_ownership_proved')),
                'later snapshot claims exceeded measured scope')
        copies.append(next_)
    destination = prefix / ('frames/later-hosted-frame.rgba' if later else 'frames/first-hosted-frame.rgba')
    require(destination.is_file() and not destination.is_symlink() and destination.stat().st_size == 4096,
            'hosted destination missing')
    require(sha(destination) == ORACLES[1 if later else 0][1], 'hosted destination differs')
    record['copies'] = copies; record['final'] = final; record['destination'] = ref(destination)
    record[name + '_fixture_passed'] = True


def check_current_snapshot(rows, record, prefix, require, sha, ref, sources, retirement):
    """NEW context replacement protocol only, no FBS/app qualification."""
    record['current_snapshot_rows'] = rows
    stages = [(r.get('role'), r.get('stage'), r.get('pass')) for r in rows]
    require(len(stages) == 11 and stages[3:] == [
            ('producer', 'ready', 0), ('provider', 'first_hosted_copy', 0), ('provider', 'current_empty', None),
            ('producer', 'ready', 1), ('provider', 'current_unsupported', None), ('provider', 'current_snapshot_copy', 1),
            ('producer', 'released', None), ('provider', 'final', None)] and
            [r for r in stages[:3] if r[0] == 'provider'] == [('provider', 'producer-exec', None), ('provider', 'admitted', None)] and
            ('producer', 'exec', None) in stages[:3], 'current-scene protocol order differs: %r' % (stages,))
    launched, admitted = [r for r in rows[:3] if r['role'] == 'provider']
    exec_ = next(r for r in rows[:3] if r['role'] == 'producer')
    ready0, copy0, empty, ready1, unsupported, copy1, released, final = rows[3:]
    fixture_sha = sources['current_scene_snapshot_fixture.m']
    require(exec_['pid'] == launched['child_pid'] == admitted['audit_words'][5] and
            exec_['audit_words'] == admitted['audit_words'] == copy0['audit_words'] == copy1['audit_words'] and
            exec_['ca_force_local_server_absent'] is True and launched['ca_force_local_server_absent'] is True and
            exec_['server_started_here'] is False and exec_['fixture_sha256'] == fixture_sha and
            exec_['quartzcore_sha256'] == '674b61f7dcdf75c4590b383ebcbf1d75a54d7f8ed726919732d44d37e8b9ec51',
            'current producer audit/source scope differs')
    require(ready0['context_id'] != ready1['context_id'] and ready0['root_render_id'] != ready1['root_render_id'] and
            copy0['host_context'] == copy1['host_context'] and
            released['context_id'] == ready1['context_id'] and released['root_render_id'] == ready1['root_render_id'] and
            released['retained_contexts'] == 2, 'new producer namespace or same own context not established')
    for index, ready, copy in ((0, ready0, copy0), (1, ready1, copy1)):
        require(ready['context_id'] != 0 and ready['root_render_id'] != 0 and copy['scene_layer'] ==
                {'context': ready['context_id'], 'render': ready['root_render_id'], 'level': 0, 'ordinal': 0} and
                copy['ready_context_id'] == ready['context_id'] and copy['ready_root_render_id'] == ready['root_render_id'] and
                copy['host_context'] not in (0, ready0['context_id'], ready1['context_id']) and
                copy['generation'] == admitted['generation'] == 1 and copy['display'] == launched['display'] and
                copy['display']['name'] == 'LCD' and copy['display']['bounds'] == [0, 0, 32, 32] and copy['display']['scale'] == 1 and
                copy['module_sha256'] == SOURCES['genuine_ca_output.m'] and copy['fixture_sha256'] == fixture_sha and
                copy['full_frame_match'] is True and copy['lease_revalidated'] is True and copy['bytes'] == 4096 and
                copy['changed_from_prior_copy'] is bool(index) and
                (copy['actual_bgra_sha256'], copy['owned_rgba_sha256']) == ORACLES[index] and
                copy['destination_rgba_sha256'] == ORACLES[index][1], 'current exact copy/identity pass %d differs' % index)
        require(ready['commit_flush_returned'] is True and
                ready['synchronize_entry_ns'] <= ready['synchronize_return_ns'] < copy['ready_accepted_ns'] <=
                copy['call_entry_ns'] <= copy['call_return_ns'], 'current API preceded accepted READY')
        require(all(copy[k] is False for k in ('presentation_passed', 'foreign_attachment_supported',
                'producer_root_render_id_verified', 'foreign_commit_fence_established', 'server_pid_ownership_proved')),
                'current copy exceeded namespace/readback scope')
    require(copy0['first_hosted_frame_copied'] is True and copy0['second_attempt_refused'] is True and
            copy0['preflight_refusals_passed'] is True and copy0['call_return_ns'] < ready1['synchronize_entry_ns'] and
            copy1['current_scene_snapshot_copied'] is True and copy1['host_root_replaced'] is True and
            copy1['numeric_host_namespace_only'] is True, 'current transition did not preserve first/same host scope')
    require(empty['error'] == 96 and empty['legacy_next_refused'] is True and unsupported['error'] == 45 and
            unsupported['two_records_no_drop'] is True and unsupported['nonzero_level_refused'] is True and
            all(r['no_copy'] is True and r['lease_calls'] == r['copy_calls'] == 1 and
                r['destination_rgba_sha256'] == ORACLES[0][1] for r in (empty, unsupported)),
            'current empty/unsupported requests copied or stopped subsequent valid snapshot')
    require(copy1['unchanged_no_copy'] is True and copy1['lease_calls'] == copy1['copy_calls'] == 2 and
            copy1['retirement_case'] == retirement and copy1['retirement_error'] == 70 and
            copy1['retired_correct_scope_refused'] is True and copy1['first_api_remains_terminal'] is True and
            copy1['legacy_next_refused'] is True, 'current unchanged/retirement contract differs')
    require(final['producer_exit'] == 0 and final['registry_requests'] >= 1 and final['registry_audit_refusals'] == 0 and
            final['production_attach_enotsup'] is True and final['current_scene_snapshot_fixture_passed'] is True and
            final['retirement_case'] == retirement and final['presentation_passed'] is False and final['Demoapp_success'] is False,
            'current final differs')
    destination = prefix / 'frames/current-scene-snapshot.rgba'
    require(destination.is_file() and not destination.is_symlink() and destination.stat().st_size == 4096 and
            sha(destination) == ORACLES[1][1], 'current destination differs from actual final blue-green RGBA')
    record.update(copies=[copy0, copy1], final=final, destination=ref(destination), current_scene_snapshot_fixture_passed=True)


if __name__ == '__main__':
    raise SystemExit(main())
