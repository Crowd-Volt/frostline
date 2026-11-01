#!/usr/bin/env python3
"""Genuine QuartzCore render server feeding an owned framebuffer: the provider-buffer fixture.

Compiles Sol's genuine_ca_output.m (the provider's genuine CA server/virtual display/buffer module)
with provider_buffer_fixture.m using the pinned SDK lane, runs it once in a fresh prefix with the CA
fixture's runtime composition, additions and simulator launch environment, and checks its two
actual copy rows, its final line and the destination file's bytes. The fixture scopes
CA_FORCE_LOCAL_SERVER inside its own initialization; the launch environment never carries it.
Pinning, gate/core binding, runtime and helper checks come from the authenticated arm-ca-fixture
adapter. Independent 32x32 fixture only: no app, foreign attachment, presentation or input credit.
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
SOURCES = {'genuine_ca_output.m': '65cc487f9f8a6bb44a8b423a2a18c5bb9446cd0852486e12bcddcf8491e4f69a',
           'provider_buffer_fixture.m': '4c86dc23c9b3663c20e2d49e9027b66254d79960bac88df1ac3083f7ab0f8d87',
           'genuine_ca_output.h': '04530eecb2c1cb934648936cde535177feca3644671317bce3f565fde6681f57',
           'genuine_ca_startup.h': '85ee3906ea8916518a000c64b6cfa3c6b51269e4d5bcc224acf9e2a5abe2b57d'}
INCLUDED = {'arm-frontboard-provider/provider_bridge.h': 'bfb5d0b769c74bd3992fb00160671fda76a670837a77b99b8c476339124b2af2',
            'arm-frontboard-provider/cv_client_settings_consumer.h': '6470ea2c717f9165c6625370b59be90793fb8a6cb46391f73a51b8d7e0a3c737',
            'arm-ca-fixture/fixture/ca_fixture_api.h': 'c22253a986537ac7ec4dda12c88a58d811c626fd708ab44526a75b5bf8c0a6b3'}
# BGRA and RGBA hashes swap between passes: R/B conversion maps one fixture image onto the other.
ORACLES = {0: ('d8d8c8b3a38088b93be4fbcf02aa9ef2b7383eb267ad56f2bf79e6d47afe4a39', '531b42afea4ea2a6c8dac4c2bcb69b70d38b405f2256530effad6a4deb9991b9'),
           1: ('531b42afea4ea2a6c8dac4c2bcb69b70d38b405f2256530effad6a4deb9991b9', 'd8d8c8b3a38088b93be4fbcf02aa9ef2b7383eb267ad56f2bf79e6d47afe4a39')}
FINAL = {'fixture_passed': True, 'presentation_passed': False, 'foreign_attachment_supported': False, 'unchanged_refused': True}


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--config', type=Path, required=True)
    ap.add_argument('--config-sha256', required=True)
    args = ap.parse_args()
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
    record = {'kind': 'genuine-ca-provider-buffer-fixture', 'scope': __doc__, 'steps': [], 'errors': [], 'passed': False,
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
        for name, digest in SOURCES.items():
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
        for name, digest in SOURCES.items():
            shutil.copyfile(HERE / name, source / name); require(sha(source / name) == digest, 'source copy differs')
        for relative, digest in INCLUDED.items():
            p = remember({'path': str(tool / relative), 'sha256': digest})
            shutil.copyfile(p, source / p.name); require(sha(source / p.name) == digest, 'header copy differs')
        record['compiler'] = {'clang': ref(h.lane_path('clang')), 'ld': ref(h.lane_path('ld')), 'sdk_settings': ref(sdk / 'SDKSettings.json')}
        objects = []
        for name in ('genuine_ca_output.m', 'provider_buffer_fixture.m'):
            obj = source / (name[:-2] + '.o'); objects.append(obj)
            command('compile-' + name[:-2], [h.lane_path('clang'), '-target', 'arm64-apple-ios15.1-simulator', '-isysroot', sdk,
                    '-fobjc-arc', '-fblocks', '-O0', '-g', '-Wall', '-Wextra', '-Werror', '-I', source,
                    '-DCVGCA_MODULE_SHA256="%s"' % SOURCES['genuine_ca_output.m'],
                    '-DCVGCA_FIXTURE_SHA256="%s"' % SOURCES['provider_buffer_fixture.m'], '-c', source / name, '-o', obj])
        command('link', [h.lane_path('ld'), '-arch', 'arm64', '-platform_version', 'ios-simulator', '15.1', '26.5', '-syslibroot', sdk,
                         '-undefined', 'error', '-twolevel_namespace', '-no_adhoc_codesign', '-pie', '-o', source / 'provider_buffer_fixture',
                         *objects, '-lSystem', '-lobjc', '-framework', 'Foundation', '-framework', 'CoreFoundation',
                         '-framework', 'QuartzCore', '-framework', 'CoreGraphics'])
        binary = source / 'provider_buffer_fixture'; record['native_header'] = h.require_runnable(h.describe_fixture(str(binary)))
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
        require('CA_FORCE_LOCAL_SERVER' not in env, 'launch environment must not carry the local-server flag')
        (Path(prefix) / 'frames').mkdir(mode=0o700)
        # The pinned QuartzCore by the same /Volumes/SystemRoot spelling the loader maps it under.
        quartzcore = '/Volumes/SystemRoot' + str(Path(runtime['runtime_root']) / 'System/Library/Frameworks/QuartzCore.framework/QuartzCore')
        argv = [build['artifacts'][h.MLDR]['path'], prefix + '/bin/hello', '--fixture-only', quartzcore, '/frames/provider-buffer.rgba']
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
        require(len(rows) == 3, 'expected two copy rows and one final line')
        for index in (0, 1):
            r = rows[index]
            require(r.get('stage') == 'actual_fixture_copy' and r.get('pass') == index and r.get('region_match') is True and
                    r.get('module_sha256') == SOURCES['genuine_ca_output.m'] and r.get('fixture_sha256') == SOURCES['provider_buffer_fixture.m'] and
                    (r.get('actual_bgra_sha256'), r.get('owned_rgba_sha256')) == ORACLES[index], 'copy row %d differs' % index)
        require(rows[2] == FINAL, 'final fixture line differs')
        destination = Path(prefix) / 'frames/provider-buffer.rgba'
        require(destination.is_file() and not destination.is_symlink() and destination.stat().st_size == 4096, 'destination file missing')
        require(sha(destination) == ORACLES[1][1], 'destination bytes are not the final RGBA frame')
        record['copies'] = rows[:2]; record['final'] = rows[2]; record['destination'] = ref(destination)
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


if __name__ == '__main__':
    raise SystemExit(main())
