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

--fixture iohid-owned-client builds arm-iohid-transport's owned_client_fixture.c with the
same pinned lane, registry/clone pattern and 25s whole-group hard stop. The provider owns
com.apple.iohideventsystem; the clone child is the genuine IOKit IOHIDEventSystemClient
type 2. Checks the audited open, shared queue memory, queue start and payload-free
notifications. Nothing is enqueued for the client: no event, decode, input or UI credit.

--fixture iohid-codec-client is a distinct one-event vendor-defined codec control.
The controller creates a fresh eight-byte nonce. Only this fixture enables
ARM_IOHID_TRANSPORT_PUBLISH. Sender 0 / NULL means no registered service.
The exact decoded payload callback can qualify cross-process mapping/codec only;
no app, device classification, registered source, input, UI or presentation credit.

--fixture iohid-digitizer-codec-client is a separate two-event digitizer codec
control. It preserves the vendor/passive controls and every transport byte.
Fresh nonce in contact IDs, sender0/NULL absent, no BKS/UI metadata or service.
Two finite G/H/X acknowledgements compare all actual constructor/callback fields.
The existing Linux25s whole-process-group hard stop covers the entire sequence.

--fixture genuine-hid-init observes genuine Create/Open once in an independently
kernel-audited raw-clone worker under a dedicated empty parent registry. CONTROL
lookup returns truthful124 and primes the actual child lease before G. No HID
responder, successful check-in, source discovery or service registration is
required or fabricated. Linux25s group hardstop; NULL/false/both-returned/hang
are diagnostic outcomes, never an init/source/input/UI success claim.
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

# Explicit admission for the distinct, default-OFF incremental record kind.
_incremental_spec = importlib.util.spec_from_file_location('incremental_admission', HERE.parent / 'arm-workqueue/incremental_admission.py')
_incremental = importlib.util.module_from_spec(_incremental_spec)
_incremental_spec.loader.exec_module(_incremental)
SOURCES = {'genuine_ca_output.m': '8f4acdc3dc97b1970338830c5bd53dfdea4c527648e2dddef5daadc1b6ee023e',
           'genuine_ca_output.h': 'cb05147ad2e7f5b1acd13b62d4444062ab53217f8cfaa9b152e15581b51198be',
           'genuine_ca_startup.h': '85ee3906ea8916518a000c64b6cfa3c6b51269e4d5bcc224acf9e2a5abe2b57d'}
HID_INIT_SOURCES = {'arm-genuine-ca/owned_hid_init_client_fixture.c': 'c51d147c86612be66c99e0fa8f71db817cdb2b27b41652cbf72b70384281f335', 'arm-genuine-ca/owned_source_init_probe.c': '25207c5e132f90cb2d8ceb15ff1fa14417152ccb144d8988a5a1fc6c5da73581', 'arm-genuine-ca/owned_source_init_probe.h': '53badf2943c53189dde865c7e3f6b2ef09a56b83eb27a9f476b4997f000cb873', 'arm-genuine-ca/hid_init_control.h': '01a8c45f7cd560bfb4aca6967f2773bd17432d76f68f7731d845159dd1d48597', 'arm-genuine-ca/hid_init_oracle.py': 'a0c97ed2ed14fdab1e924645a3871f107d40e956e77725a4d22c058d24f4d11a'}
FIXTURES = {'genuine-hid-init': ('owned_hid_init_client_fixture.c', 'c51d147c86612be66c99e0fa8f71db817cdb2b27b41652cbf72b70384281f335'),
            'provider-buffer': ('provider_buffer_fixture.m', '4c86dc23c9b3663c20e2d49e9027b66254d79960bac88df1ac3083f7ab0f8d87'),
            'foreign-two-process': ('foreign_layer_fixture.m', 'edb10bce9f6939774a8cbfd7baad9fa5bdfc10f51cf994f32789a353b6813de3'),
            'first-hosted-frame': ('first_hosted_frame_fixture.m', '2160aff508da369d64679378bdba15589bfe5c610e673f76c926eef53d0f2264'),
            'later-hosted-frame': ('later_hosted_frame_fixture.m', '9bbb85a957715d9589c7482534ff80800c49140dfd6f446e469602333d64086c'),
            'current-scene-snapshot': ('current_scene_snapshot_fixture.m', '4db19ac76d5733e4eb92477c2516cf28c07c4bb660f2406e976087d1ace1327b'),
            'iohid-owned-client': ('owned_client_fixture.c', '3029b5880400a9ccdf40b0f4cd521de0f8e0b68b6903709e5be0240b0a0f34e9'),
            'iohid-notification-client': ('owned_notification_client_fixture.c', '395a0612bd920057c593c8274feec7be2802f537a1935b5913b8d0bf701033a6'),
            'iohid-digitizer-codec-client': ('owned_digitizer_codec_client_fixture.c', 'e1ff1d5d80146a07ca4202a7ca4c5950d3894ffd2e827351d5e8569fccef71ea'),
            'iohid-codec-client': ('owned_codec_client_fixture.c', 'c450bd429274f45faac8b5b09d1235d10c8b24c66911ac55c2a8f7595dae9c63'),
            'owned-portrait-compositor': ('owned_portrait_compositor_fixture.m', '44da412f21b4c3977b1b20f14d349e45624632b6bbfcf6cbe5168a181d5ba123')}
# The owned portrait compositor fixture also needs its policy and controlled fixture data.
PORTRAIT_SOURCES = {'owned_portrait_policy.h': 'd863d85a349f6faaf27feefb3f21654bd0cfaa5e3f0a4624a087482e7ce51166',
                    'owned_portrait_fixture_data.h': '50e399d443bf21bf68247c31f760556d3d2e0ae4d5d78688c77f799042013a52'}
# fixture-oracles.json: (actual BGRA, owned RGBA) per controlled phase A, ABC, AC, A-again.
PORTRAIT_ORACLES = {0: ('590d140f13d7c4fac61d0745e2ece4e5afc4ce50af80f4a8470f5fcf00495101', '4ab589b8423c13f8f33994356d5b696d9b3b56d968e1939f2088c53b5149e6cf'),
                    1: ('73a5438d7fce1e4d4c38e0228007b5eed9015e054fff064e13c4dbe600ad3425', 'b63728f4b6420f34fa6d45c40ca141f204f07de16925bf83c4480d3194554e32'),
                    2: ('4202049683abe988efd90e3b4eb3d27b55de69d707083e293cfc261104bdb9ec', '2503025f81280256377d0839c2b3316191271c457dd6b5b0bdc4b9a6c564164c'),
                    3: ('590d140f13d7c4fac61d0745e2ece4e5afc4ce50af80f4a8470f5fcf00495101', '4ab589b8423c13f8f33994356d5b696d9b3b56d968e1939f2088c53b5149e6cf')}
PORTRAIT_LEVELS = {0: 0, 1: 10, 2: 1000}
# The owned IOHID transport fixture compiles only these C sources (no CA module).
IOHID_SOURCES = {'arm-iohid-transport/owned_notification_client_fixture.c': '395a0612bd920057c593c8274feec7be2802f537a1935b5913b8d0bf701033a6',
                 'arm-iohid-transport/owned_client_fixture.c': '3029b5880400a9ccdf40b0f4cd521de0f8e0b68b6903709e5be0240b0a0f34e9',
                 'arm-iohid-transport/iohid_transport.c': '5b44a8915ca838c09aead18f20f6db2e5a72a755ee7c1223a9d32efb3104782c',
                 'arm-iohid-transport/iohid_transport.h': '5ccbf670bdc764237de64c2ab07a56d8a360a6e99ad33bde854a07f96e234288',
                 'arm-iohid-transport/iohid_ring.h': '9392edc0fdafb51605defccbee0323c01c470d7eac8a5d19e0c39e36572da090',
                 'arm-iohid-transport/iohid_scratch_serializer.c': '9153eb6dc51ec32c8a616a0422c334bbf64533d6dd67b4cdc4c73c3c260d53fd',
                 'arm-iohid-transport/iohid_scratch_serializer.h': '03bd464f7f77844b5bf5a5b30880ed21ef38682b7982293b4da50ad5276454f7'}
CODEC_SOURCES = {'arm-iohid-transport/owned_codec_client_fixture.c': 'c450bd429274f45faac8b5b09d1235d10c8b24c66911ac55c2a8f7595dae9c63',
                 'arm-iohid-transport/iohid_codec_payload.h': '38af4648f5fbba36d79f52990577de35e1e645a57e955d8e28b6a14cf90b8459'}
DIGITIZER_CODEC_SOURCES = {'arm-iohid-transport/owned_digitizer_codec_client_fixture.c': 'e1ff1d5d80146a07ca4202a7ca4c5950d3894ffd2e827351d5e8569fccef71ea', 'arm-iohid-transport/iohid_digitizer_snapshot.h': '43a0e5732e48732c39a22726128350ab570ef52834365f69f364657d44714ff9', 'arm-iohid-transport/iohid_codec_payload.h': '38af4648f5fbba36d79f52990577de35e1e645a57e955d8e28b6a14cf90b8459', 'arm-genuine-ca/digitizer_codec_oracle.py': '29035f3babae23be858b6c42182c16860791ca9c708bba8140e992f25a397db2'}
# Existing Linux child exec and bootstrap registry code the foreign fixture reuses unchanged.
FOREIGN_REUSED = {'arm-display/bootstrap_wire.h': '1db9c181ea510576ec37307075031ff7a323bb25ed7a94ea7d3849efcab22662',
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
    hid_init = args.fixture == 'genuine-hid-init'
    current_scene = args.fixture == 'current-scene-snapshot'
    portrait = args.fixture == 'owned-portrait-compositor'
    first_hosted = args.fixture == 'first-hosted-frame'
    later_hosted = args.fixture == 'later-hosted-frame'
    digitizer = args.fixture == 'iohid-digitizer-codec-client'
    codec = args.fixture == 'iohid-codec-client'
    iohid = digitizer or codec or args.fixture in ('iohid-owned-client', 'iohid-notification-client')
    cf_only = iohid or hid_init
    foreign = hid_init or iohid or portrait or args.fixture in ('foreign-two-process', 'first-hosted-frame', 'later-hosted-frame', 'current-scene-snapshot')
    fixture, fixture_sha = FIXTURES[args.fixture]
    sources = {} if cf_only else dict(SOURCES, **{fixture: fixture_sha}, **(PORTRAIT_SOURCES if portrait else {}))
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
    os.sched_setaffinity(0, {int(c) for c in os.environ['FROSTLINE_APP_CPUS'].split(',')} if os.environ.get('FROSTLINE_APP_CPUS') else os.sched_getaffinity(0))   # canon4.11 P118
    resource.setrlimit(resource.RLIMIT_AS, (12884901888, 12884901888)); resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    run = root / ('genuine-ca-' + time.strftime('%Y%m%dT%H%M%SZ', time.gmtime()) + '-' + secrets.token_hex(3))
    run.mkdir(mode=0o700); (run / 'tmp').mkdir(mode=0o700)
    os.environ.clear()
    os.environ.update(PATH='/usr/bin:/bin', LANG='C', LC_ALL='C', PYTHONDONTWRITEBYTECODE='1', GIT_OPTIONAL_LOCKS='0',
                      GIT_NO_LAZY_FETCH='1', TMPDIR=str(run / 'tmp'), ARM_RUNTIME_OUTPUT_ROOT=str(root))
    record = {'kind': 'genuine-hid-init-discriminator' if hid_init else 'genuine-ca-owned-portrait-compositor-fixture' if portrait else 'owned-iohid-transport-client-fixture' if iohid else 'genuine-ca-current-scene-snapshot-fixture' if current_scene else ('genuine-ca-later-hosted-frame-fixture' if later_hosted else ('genuine-ca-first-hosted-frame-fixture' if first_hosted else ('genuine-ca-foreign-two-process-fixture' if foreign else 'genuine-ca-provider-buffer-fixture'))), 'scope': __doc__, 'steps': [], 'errors': [], 'passed': False,
              'fixture_passed': False, 'presentation_passed': False, 'foreign_attachment_supported': False,
              'app_qualified': False, 'config': ref(args.config.resolve())}
    if digitizer:
        record['digitizer_codec_control'] = {'nonce_hex': secrets.token_hex(8), 'nonce_bytes': 8,
            'fixture_sha256': fixture_sha, 'sender_service_registered': False, 'UIKit_ready': False,
            'events': 2, 'scope': 'genuine digitizer down/up codec only; no UIKit metadata or source'}
    if codec:
        record['codec_control'] = {'nonce_hex': secrets.token_hex(8), 'nonce_bytes': 8,
                                   'fixture_sha256': fixture_sha, 'sender_service_registered': False,
                                   'scope': 'controlled cross-process vendor codec only'}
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
        incremental_gates_proven = False
        if core.get('kind') == 'arm-workqueue-incremental-core-build':
            _incremental.admit(c['core'], c.get('incremental_core_admission'), gates=c['gates'])
            incremental_gates_proven = True
            require(core['inputs'] == inputs and len(inputs['patches']) == c['expected_patch_count'], 'incremental catalog mismatch')
        else:
            require(core.get('kind') == 'arm-workqueue-core-build' and core.get('passed') is True and core['inputs'] == inputs
                    and len(inputs['patches']) == c['expected_patch_count'], 'current core qualification refused')
        require(gates.get('kind') == c['gate_kind'] and gates.get('passed') is True and gates.get('core_record') == c['core']['path']
                and gates.get('core_sha256') == c['core']['sha256'] and (incremental_gates_proven or all(gates.get(k) is True for k in A.GATES)), 'current gate receipt refused')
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
        for relative, digest in {**INCLUDED, **(FOREIGN_REUSED if foreign else {}), **(IOHID_SOURCES if iohid else {}), **(CODEC_SOURCES if codec else {}), **(DIGITIZER_CODEC_SOURCES if digitizer else {}), **(HID_INIT_SOURCES if hid_init else {})}.items():
            p = remember({'path': str(tool / relative), 'sha256': digest})
            shutil.copyfile(p, source / p.name); require(sha(source / p.name) == digest, 'header copy differs')
        record['compiler'] = {'clang': ref(h.lane_path('clang')), 'ld': ref(h.lane_path('ld')), 'sdk_settings': ref(sdk / 'SDKSettings.json')}
        objects = []
        for name in (('owned_source_init_probe.c', fixture) if hid_init else ('iohid_transport.c', 'iohid_scratch_serializer.c', fixture) if iohid else ('genuine_ca_output.m', fixture)):
            obj = source / (name[:-2] + '.o'); objects.append(obj)
            command('compile-' + name[:-2], [h.lane_path('clang'), '-target', 'arm64-apple-ios15.1-simulator', '-isysroot', sdk,
                    *(['-DARM_GENUINE_HID_INIT_CONTROL=1', '-DCV_OWNED_SOURCE_INIT_CONTROL=1', '-DCV_HID_INIT_FIXTURE_SHA256="%s"' % fixture_sha] if hid_init else []),
                    *(['-DARM_IOHID_TRANSPORT_PUBLISH', ('-DCVIOHID_DIGITIZER_FIXTURE_SHA256="%s"' if digitizer else '-DCVIOHID_CODEC_FIXTURE_SHA256="%s"') % fixture_sha] if (codec or digitizer) else []),
                    *([] if cf_only else ['-fobjc-arc']), *(['-fobjc-arc-exceptions'] if portrait else []), '-fblocks', '-O0', '-g', '-Wall', '-Wextra', '-Werror', '-I', source,
                    *([] if cf_only else ['-DCVGCA_MODULE_SHA256="%s"' % SOURCES['genuine_ca_output.m'],
                                        '-DCVGCA_FIXTURE_SHA256="%s"' % fixture_sha]), '-c', source / name, '-o', obj])
        if foreign:
            # The unchanged raw clone/execve boundary, compiled as DisplayHost compiles it.
            obj = source / 'linux_child.o'; objects.append(obj)
            command('compile-linux_child', [h.lane_path('clang'), '-target', 'arm64-apple-ios15.1-simulator', '-isysroot', sdk,
                    '-fblocks', '-O0', '-g', '-Wall', '-Wextra', '-Werror', '-c', source / 'linux_child.c', '-o', obj])
        binary = source / fixture[:-2]
        command('link', [h.lane_path('ld'), '-arch', 'arm64', '-platform_version', 'ios-simulator', '15.1', '26.5', '-syslibroot', sdk,
                         '-undefined', 'error', '-twolevel_namespace', '-no_adhoc_codesign', '-pie', '-o', binary,
                         *objects, '-lSystem', *(['-framework', 'CoreFoundation', '-framework', 'IOKit'] if cf_only else
                         ['-lobjc', '-framework', 'Foundation', '-framework', 'CoreFoundation',
                          '-framework', 'QuartzCore', '-framework', 'CoreGraphics'])])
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
            argv = [mldr, prefix + '/bin/hello', '--provider', mldr, env['__mldr_sockpath'], prefix] if cf_only else \
                   [mldr, prefix + '/bin/hello', '--provider', quartzcore, '/frames/owned-portrait-compositor-v1.rgba' if portrait else '/frames/current-scene-snapshot.rgba' if current_scene else ('/frames/later-hosted-frame.rgba' if later_hosted else ('/frames/first-hosted-frame.rgba' if first_hosted else '/frames/foreign-layer.rgba')), mldr, env['__mldr_sockpath'], prefix]
        else:
            argv = [mldr, prefix + '/bin/hello', '--fixture-only', quartzcore, '/frames/provider-buffer.rgba']
        if digitizer:
            argv.append(record['digitizer_codec_control']['nonce_hex'])
        if codec:
            argv.append(record['codec_control']['nonce_hex'])
        if current_scene:
            argv.append(args.current_retirement_case)
            record['retirement_case'] = args.current_retirement_case
        if hid_init or current_scene or iohid or portrait:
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
        if hid_init:
            oracle = A.load('genuine_hid_init_oracle', HERE / 'hid_init_oracle.py')
            oracle.check_hid_init(rows, record, require, fixture_sha)
        elif portrait:
            check_owned_portrait(rows, record, Path(prefix), require, sha, ref, sources)
        elif digitizer:
            oracle = A.load('owned_digitizer_codec_oracle', HERE / 'digitizer_codec_oracle.py')
            oracle.check_digitizer_codec(rows, record, require, fixture_sha)
        elif codec:
            check_iohid_codec(rows, record, require)
        elif iohid:
            check_iohid(rows, record, require)
        elif current_scene:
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
        if hid_init and (run / 'native.stdout').is_file():
            try:
                oracle = A.load('genuine_hid_init_partial', HERE / 'hid_init_oracle.py')
                oracle.capture_partial_init(run / 'native.stdout', record)
            except BaseException as partial_error:
                record['hid_init_partial_error'] = repr(partial_error)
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


def check_iohid(rows, record, require):
    """Transport rows carry 'event'; provider/client rows carry 'role'. Open, queue memory and
    start must succeed for the exact clone-child audit; drain/mapping are recorded observations."""
    record['iohid_rows'] = rows
    events = {}
    for r in rows:
        if 'event' in r:
            events.setdefault(r['event'], []).append(r)
    staged = {(r.get('role'), r.get('stage')): r for r in rows if 'role' in r}
    one = lambda name: (require(len(events.get(name, [])) == 1, 'expected one %s row' % name), events[name][0])[1]
    scratch, launched = staged[('provider', 'scratch-queue')], staged[('provider', 'client-exec')]
    client_exec, created = staged[('client', 'exec')], staged[('client', 'created')]
    client_final, final = staged[('client', 'final')], staged[('provider', 'final')]
    lookups = [r for r in rows if r.get('stage') == 'iohid-lookup']
    opened, memory, created_queue = one('iohid-open'), one('iohid-queue-memory'), one('iohid-queue-create')
    require(scratch['errno'] == 0 and all(scratch[k] is True for k in ('queue_created', 'active', 'memory_handle_matched', 'empty_dequeue_null'))
            and scratch['events_serialized'] == 0, 'scratch queue mechanics refused')
    require(client_exec['pid'] == launched['child_pid'] and created['client'] is True, 'genuine client identity/creation refused')
    require(lookups and lookups[0]['routine'] == 207 and lookups[0]['flags'] == 8 and lookups[0]['error'] == 0 and
            lookups[0]['provided'] is True and lookups[0]['audit_admitted'] is True, 'exact iohideventsystem lookup refused')
    require(opened['reply_kr'] == 0 and opened['client_type'] == 2 and opened['generation'] == 1 and
            opened['audit_words'] == client_exec['audit_words'] == final['bound_audit_words'] and
            opened['audit_words'][5] == launched['child_pid'], 'audited open refused')
    require(memory['capacity'] == 0x20000 and memory['entry_kr'] == 0 and memory['alias_map_kr'] == 0 and
            memory['alias_distinct'] is True and memory['alias_header_matched'] is True, 'shared queue memory refused')
    require(created_queue['reply_kr'] == 0 and len(events.get('iohid-queue-start', [])) >= 1, 'queue create/start refused')
    refused = events.get('iohid-request-refused', [])
    require(not [r for r in refused if r.get('id') in (70000, 70015, 70016)], 'a supported routine was refused')
    require(final['client_exit'] == 0 and final['opened'] is True and final['queue_created'] is True and final['starts'] >= 1 and
            final['retired'] is True and final['registry_audit_refusals'] == 0 and final['events_published'] == 0 and
            final['actual_input'] is False and client_final['event_callbacks'] == 0, 'final transport line differs')
    record['final'] = final
    record['iohid_open_queue_start_passed'] = True
    record['iohid_observations'] = {
        'notification_limit_observed': final['notification_limit_observed'],
        'notification_consumed_observed': final['notification_consumed_observed'],
        'client_ring_scan_attempted': client_final.get('mapping_scan_attempted', True),
        'client_ring_mappings_matched': client_final['ring_mappings_matched'],
        'client_ring_scan_end_kr': client_final['ring_scan_end_kr'],
        'refused_routines': sorted({r.get('id') for r in refused if r.get('id') is not None}),
        'iohid_lookups': len(lookups),
        'decode_observed': False, 'actual_input': False, 'ui_passed': False}


def check_iohid_codec(rows, record, require):
    """Independent one-event oracle. Passive check_iohid's events==0 is unchanged.
    Evidence must come from the actual constructed object, serializer, committed
    queue and callback snapshot, all bound to the fresh controller nonce."""
    record['iohid_rows'] = rows
    def one(role, stage):
        found = [r for r in rows if r.get('role') == role and r.get('stage') == stage]
        require(len(found) == 1, 'expected one %s/%s row' % (role, stage))
        return found[0]
    def event(name):
        found = [r for r in rows if r.get('event') == name]
        require(len(found) == 1, 'expected one %s row' % name)
        return found[0]
    control = record['codec_control']
    require(control['fixture_sha256'] == FIXTURES['iohid-codec-client'][1] and
            control['nonce_bytes'] == 8 and len(control['nonce_hex']) == 16 and
            bytes.fromhex(control['nonce_hex']).hex() == control['nonce_hex'] and
            control['sender_service_registered'] is False, 'controller nonce/source binding differs')
    for role in ('provider', 'client'):
        require(one(role, 'codec-identity')['fixture_sha256'] == control['fixture_sha256'], 'fixture identity differs')
    scratch, registered = one('provider', 'scratch-queue'), one('provider', 'serializer-registered')
    launched, exec_ = one('provider', 'client-exec'), one('client', 'exec')
    created, ready = one('client', 'created'), one('client', 'notification-ready')
    built, readback = one('provider', 'constructed'), one('provider', 'scratch-readback')
    publication, published = one('provider', 'publication'), event('iohid-publish')
    after, received = one('provider', 'after-handled-source'), one('client', 'callback-copy')
    final, client_final = one('provider', 'final'), one('client', 'final')
    opened, memory, queue = event('iohid-open'), event('iohid-queue-memory'), event('iohid-queue-create')
    start, retired = event('iohid-queue-start'), event('iohid-transport-retired')
    require(scratch['errno'] == 0 and scratch['events_serialized'] == 0 and
            all(scratch[k] is True for k in ('queue_created', 'active', 'memory_handle_matched', 'empty_dequeue_null')) and
            registered['errno'] == 0, 'scratch/serializer setup refused')
    require(exec_['pid'] == launched['child_pid'] and created['client'] is True and created['type'] == 2 and
            opened['reply_kr'] == 0 and opened['client_type'] == 2 and
            opened['audit_words'] == exec_['audit_words'] == publication['audit_words'] == final['bound_audit_words'] and
            len(opened['audit_words']) == 8 and all(type(x) is int and 0 <= x < 2**32 for x in opened['audit_words']) and
            opened['audit_words'][5] == launched['child_pid'] and
            opened['generation'] == publication['generation'] == after['generation'] == final['generation'] == 1,
            'full child audit/generation differs')
    lookups = [r for r in rows if r.get('stage') == 'iohid-lookup']
    require(len(lookups) == 1 and lookups[0]['routine'] == 207 and lookups[0]['flags'] == 8 and
            lookups[0]['error'] == lookups[0]['reply_rc'] == 0 and
            lookups[0]['provided'] is True and lookups[0]['audit_admitted'] is True, 'exact bootstrap lookup refused')
    require(memory['capacity'] == final['capacity'] == scratch['capacity'] == 0x20000 and
            memory['allocate_kr'] == memory['entry_kr'] == memory['alias_map_kr'] == 0 and memory['alias_distinct'] is True and
            memory['alias_header_matched'] is True and final['alias_header_matched'] is True and
            queue['reply_kr'] == 0 and queue['notification_right_retained'] is True and
            memory['region_size'] == memory['entry_size'] == final['region_size'] ==
            scratch['region_size'] == client_final['expected_region_size'] and start['head'] == start['tail'] == start['drained'] == 0,
            'initial queue state differs')
    for r in (built, received):
        require(r['event_nonnull'] is True and r['sender_null'] is True and r['sender_id'] == 0 and
                r['event_type'] == 1 and type(r['timestamp']) is int and 0 < r['timestamp'] < 2**64 and
                (r['usage_page'], r['usage'], r['version'], r['data_length']) == (0xff73, 0x4343, 1, 8) and
                r['payload_hex'] == control['nonce_hex'] and r['malformed_errors'] == 0,
                'actual vendor object/callback fields or nonce differ')
    require(received['timestamp'] == built['timestamp'] == readback['timestamp'] == readback['decoded_timestamp'] and
            readback['event_type'] == readback['decoded_type'] == 1 and readback['errno'] == readback['enqueue_result'] == 0 and
            readback['decoded'] is True and readback['reencode_ok'] is True and readback['reencoded_bytes_equal'] is True,
            'genuine scratch decode/readback differs')
    require(publication['errno'] == publication['ring_result'] == publication['lease_commit_result'] == 0 and
            publication['events_published'] == publication['lease_gate_calls'] == publication['lease_commit_calls'] ==
            publication['serialize_calls'] == 1 and 0 < publication['entry_size'] < 0x20000 - 4 and
            publication['entry_size'] % 4 == 0 and publication['entry_size'] == readback['entry_size'] and
            publication['head'] == 0 and publication['tail'] == publication['entry_size'] + 4 and
            publication['notified'] is True and publication['notify_kr'] == 0,
            'single owner-gated tail commit/notification differs')
    for key in ('errno', 'ring_result', 'entry_size', 'head', 'tail', 'notified', 'notify_kr'):
        require(published[key] == publication[key], 'transport/publication %s differs' % key)
    require(not [r for r in rows if r.get('event') == 'iohid-publish-refused'], 'publication refused')
    require(after['child_held_until_release'] is True and
            after['head'] == after['tail'] == final['head'] == final['tail'] == publication['tail'],
            'actual queue was not drained before child release')
    require(one('client', 'runloop-enter')['return_after_source_handled'] is True and
            one('client', 'runloop-returned')['run_loop_result'] == client_final['run_loop_result'] == 4 and
            client_final['event_callbacks'] == 1 and ready['mapping_scan_attempted'] is False and
            client_final['mapping_scan_attempted'] is False and
            all(client_final[k] is None for k in ('ring_scan_end_kr', 'ring_scan_regions', 'ring_mappings_matched')),
            'one handled-source callback/no-scan contract differs')
    require(final['client_exit'] == final['registry_audit_refusals'] == final['stops'] == final['notification_timeouts'] == 0 and
            final['opened'] is True and final['queue_created'] is True and final['starts'] == 1 and
            final['retired'] is True and final['scratch_queue_ready'] is True and final['publish_supported'] is True and
            final['events_published'] == final['notifications'] == 1 and final['actual_input'] is False and
            final['ui_passed'] is False and final['Demoapp_success'] is False and client_final['actual_input'] is False,
            'actual client/provider finals differ')
    require(retired['reason'] in ('child-exited', 'client-connection-no-senders') and
            retired['generation'] == 1 and retired['opens'] == retired['starts'] == retired['notifications'] == 1,
            'retirement identity/counters differ')
    refused = [r for r in rows if r.get('event') == 'iohid-request-refused']
    require(not [r for r in refused if r.get('id') in (70000, 70015, 70016)], 'supported request refused')
    # Unique stage/event extraction above plus this chain excludes a second CF
    # loop, publication, scratch invocation or substituted final after a retry.
    chain = [ready, start] if rows.index(ready) < rows.index(start) else [start, ready]
    chain = [registered, *chain, built, readback, published, publication,
             one('client', 'runloop-enter'), one('client', 'runloop-returned'), after,
             received, client_final, retired, final]
    require(all(rows.index(a) < rows.index(b) for a, b in zip(chain, chain[1:])), 'codec handshake order differs')
    record['final'] = final
    record['iohid_codec_observations'] = {'exact_vendor_callback': True, 'cross_process_mapping_codec': True,
        'sender_service_registered': False, 'sender_id': 0, 'callback_sender_null': True,
        'mapping_scan_attempted': False, 'actual_input': False, 'app_qualified': False,
        'device_classification': False, 'ui_passed': False, 'presentation_passed': False}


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


def check_owned_portrait(rows, record, prefix, require, sha, ref, sources):
    """Controlled four-phase whole-set composition with the NEW owned portrait policy.
    Controlled namespace/readback qualification only: no FBS decode, app geometry,
    SpringBoard policy parity, presentation, ACK, fence or input credit."""
    record['owned_portrait_rows'] = rows
    stages = [(r.get('role'), r.get('stage'), r.get('phase')) for r in rows]
    expected = [x for n in range(4) for x in (('producer', 'ready', n), ('provider', 'phase_copy', n))]
    require(len(stages) == 13 and stages[3:] == expected + [('producer', 'released', None), ('provider', 'final', None)] and
            sorted(s[:2] for s in stages[:3]) == [('producer', 'exec'), ('provider', 'admitted'), ('provider', 'producer-exec')] and
            stages[:3].index(('provider', 'producer-exec', None)) < stages[:3].index(('provider', 'admitted', None)),
            'owned portrait protocol order differs: %r' % (stages,))
    launched = next(r for r in rows[:3] if r['stage'] == 'producer-exec')
    admitted = next(r for r in rows[:3] if r['stage'] == 'admitted')
    exec_ = next(r for r in rows[:3] if r['stage'] == 'exec')
    readies, copies = rows[3:11:2], rows[4:11:2]
    released, final = rows[11], rows[12]
    fixture_sha = sources['owned_portrait_compositor_fixture.m']
    require(exec_['pid'] == launched['child_pid'] == admitted['child_pid'] == admitted['audit_words'][5] and
            len(admitted['audit_words']) == 8 and exec_['audit_words'] == admitted['audit_words'] and
            all(c['audit_words'] == admitted['audit_words'] for c in copies) and admitted['generation'] == 1 and
            exec_['ca_force_local_server_absent'] is True and launched['ca_force_local_server_absent'] is True and
            exec_['server_started_here'] is False and exec_['fixture_sha256'] == fixture_sha and
            exec_['quartzcore_sha256'] == '674b61f7dcdf75c4590b383ebcbf1d75a54d7f8ed726919732d44d37e8b9ec51',
            'owned portrait producer audit/source scope differs')
    ids = [r['identities'] for r in readies]
    require(len(ids[0]) == 1 and all(len(x) == 3 for x in ids[1:]) and ids[1] == ids[2] == ids[3] and ids[1][0] == ids[0][0] and
            len({x['context_id'] for x in ids[1]}) == 3 and len({x['render_id_decimal'] for x in ids[1]}) == 3 and
            all(type(x['context_id']) is int and x['context_id'] > 0 and x['render_id_decimal'].isdigit() and
                int(x['render_id_decimal']) > 0 for x in ids[1]) and released['retained_contexts'] == 3,
            'retained distinct producer contexts/roots differ')
    producer_contexts = {x['context_id'] for x in ids[1]}
    host = copies[0]['host_context']
    layout = {1: [0, 1, 2], 2: [0, 2], 3: [0]}
    for n, (ready, copy) in enumerate(zip(readies, copies)):
        bgra, rgba = PORTRAIT_ORACLES[n]
        require(copy['module_sha256'] == SOURCES['genuine_ca_output.m'] and copy['fixture_sha256'] == fixture_sha and
                copy['full_frame_match'] is True and copy['refusals_no_copy'] is True and
                copy['lease_calls'] == copy['copy_calls'] == n + 1 and copy['bytes'] == 4096 and
                copy['changed_from_prior_copy'] is bool(n) and (copy['actual_bgra_sha256'], copy['owned_rgba_sha256']) == (bgra, rgba) and
                copy['destination_rgba_sha256'] == rgba and copy['host_context'] == host and type(host) is int and host > 0 and
                host not in producer_contexts and copy['controlled_geometry_only'] is True and copy['app_geometry_proved'] is False and
                all(copy[k] is False for k in ('presentation_passed', 'foreign_attachment_supported', 'producer_root_render_id_verified',
                                               'foreign_commit_fence_established', 'server_pid_ownership_proved')),
                'owned portrait exact copy phase %d differs' % n)
        require(ready['commit_flush_returned'] is True and
                ready['synchronize_entry_ns'] <= ready['synchronize_return_ns'] < copy['ready_accepted_ns'] <=
                copy['call_entry_ns'] <= copy['call_return_ns'], 'owned portrait API preceded accepted READY phase %d' % n)
        if n:
            want = [dict(ids[1][i], level=PORTRAIT_LEVELS[i]) for i in layout[n]]
            got = copy['scene_layers']
            require(copy['policy'] == 'owned_portrait_identity_v1' and copy['owned_portrait_scene_snapshot_copied'] is True and
                    copy['host_root_replaced'] is True and copy['generation'] == 1 and copy['display'] == launched['display'] and
                    len(got) == len(want) and
                    all(g['context_id'] == w['context_id'] and g['render_id_decimal'] == w['render_id_decimal'] and
                        g['level'] == w['level'] and g['ordinal'] == i and g['type_raw'] == 1 and g['alignment_raw'] == 0 and
                        g['is_ca_context'] is True and g['is_keyboard'] is False for i, (g, w) in enumerate(zip(got, want))),
                    'owned portrait whole ordered set phase %d differs' % n)
    require(final['producer_exit'] == 0 and final['registry_audit_refusals'] == 0 and final['production_attach_enotsup'] is True and
            final['owned_portrait_compositor_v1_fixture_passed'] is True and final['four_phases_only'] is True and
            final['retirement_no_revival'] is True and final['lease_calls'] == final['copy_calls'] == 4 and
            final['presentation_passed'] is False and final['Demoapp_success'] is False, 'owned portrait final differs')
    destination = prefix / 'frames/owned-portrait-compositor-v1.rgba'
    require(destination.is_file() and not destination.is_symlink() and destination.stat().st_size == 4096 and
            sha(destination) == PORTRAIT_ORACLES[3][1], 'owned portrait destination differs from final A-again RGBA')
    record.update(copies=copies, final=final, destination=ref(destination), owned_portrait_compositor_fixture_passed=True,
                  owned_portrait_observations={'controlled_namespace_readback_only': True, 'policy': 'owned_portrait_identity_v1',
                      'new_policy_definition': True, 'springboard_parity': False, 'fbs_decoded': False, 'app_geometry': False,
                      'presentation_passed': False, 'input': False})


if __name__ == '__main__':
    raise SystemExit(main())
