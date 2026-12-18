"""Exercise the action's scripts without GitHub credentials, sudo, an Arm host or a Frostline install."""
import os
import re
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[3]
INSTALL = 'canon/ci/action/install.sh'
RUN = 'canon/ci/action/run.sh'
RN_PUSH = 'canon/ci/action/rn-push.sh'
N2 = 'Features\t: fp asimd atomics asimdrdm jscvt fcma lrcpc sha3 asimddp ilrcpc flagm sb\nCPU part\t: 0xd49\n'
N1 = 'Features\t: fp asimd evtstrm aes pmull sha1 sha2 crc32 atomics fphp asimdhp cpuid asimdrdm lrcpc dcpop asimddp\nCPU part\t: 0xd0c\n'
# the fake frostline: `test` writes the JUnit file FAKE_JUNIT names (or none) and exits FAKE_RC; record writes a video
FROSTLINE = r'''
echo "${FROSTLINE_DEVICE:+[$FROSTLINE_DEVICE] }$*" >> "$FAKE_LOG"
case "$1 ${2:-}" in
  "version --json") echo '{"cmd":"version","release":"canon 9.9.9","version":"9.9.9","source_offer":{"tarball":"x"},"ok":true}' ;;
  "up "*) if [[ -n ${FAKE_UP_FULL:-} ]]; then echo '{"cmd":"up","error":"full","message":"the box is full: 0.0 GiB is free","ok":false}'; exit 1; fi ;;
  "test xctest"|"test flow")
    out=; prev=; for a in "$@"; do case $prev in --junit) out=$a ;; --output) out=$a/junit.xml ;; esac; prev=$a; done
    if [[ -n ${FAKE_JUNIT:-} && -n $out && $* != *recorded-flow* ]]; then mkdir -p "$(dirname "$out")"; printf '%s' "$FAKE_JUNIT" > "$out"; fi
    exit "${FAKE_RC:-0}" ;;
  "record --stop") mkdir -p "$3"; echo video > "$3/video.mp4" ;;
  "rn push")
    out=; prev=; for a in "$@"; do [[ $prev == --out ]] && out=$a; prev=$a; done
    [[ -n ${FAKE_RN_ANSWER:-} ]] && { echo "$FAKE_RN_ANSWER"; exit 1; }
    echo "{\"ok\":true,\"app\":\"$out\",\"native\":\"${FAKE_RN_NATIVE:-unchanged}\",\"files\":7,\"export_s\":4.1,\"compile_s\":25.8}" ;;
esac
exit 0
'''
PASS2 = '<testsuite><testcase name="a"/><testcase name="b"></testcase></testsuite>'
FAIL1 = '<testsuite><testcase name="ok"/><testcase name="login shows home"><failure message="x"/></testcase></testsuite>'


class Action(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.bin = self.root / 'bin'
        self.bin.mkdir()
        self.cpu = self.root / 'cpuinfo'
        self.cpu.write_text(N2)
        for name, script in {
            'uname': 'if [[ $1 == -s ]]; then echo Linux; else echo "${ARCH:-aarch64}"; fi',
            'gh': """echo called >> "$RUNNER_TEMP/gh-called"
touch frostline-kit-test.tar
printf '%s\n' "${FAKE_INSTALLER:-}" > install-test.sh
sha256sum install-test.sh frostline-kit-test.tar > SHA256SUMS
signed=SHA256SUMS
case "${BAD:-}" in
    missing) sed -i '1d' SHA256SUMS ;;
    modified) echo changed >> frostline-kit-test.tar ;;
    extra) touch install-second.sh ;;
    unsigned) echo other > other.txt; signed=other.txt ;;
esac
[[ ${BAD:-} == nosig ]] || openssl dgst -sha256 -sign "$TEST_SIGNING_KEY" -out SHA256SUMS.sig -- ${signed}""",
            'sudo': 'echo "$*" >> "$RUNNER_TEMP/sudo-log"\n[[ -z ${GH_TOKEN:-} ]] && printf "%s\\n" "$@" > "$RUNNER_TEMP/called"',
            # free GB on /: the next of FAKE_FREE's values at each call, the last one after that. Any other path is an error
            # 
            'df': """[[ ${*: -1} == / ]] || { echo "df: not /: $*" >&2; exit 1; }
free=(${FAKE_FREE:-100}); n=$(cat "$RUNNER_TEMP/df-calls" 2>/dev/null || echo 0)
echo "$((n + 1))" > "$RUNNER_TEMP/df-calls"
echo Avail; echo " ${free[n]:-${free[-1]}}G" """,
            'frostline': FROSTLINE,
            'ffmpeg': 'exit 0',   # record --video needs it
        }.items():
            tool = self.bin / name
            tool.write_text('#!/bin/bash\nset -eu\n' + script + '\n')
            tool.chmod(0o755)
        # the release key pair of these tests: the fake gh signs SHA256SUMS with its secret half, and the public half is the
        # one a checkout of the action carries (canon/ci/release-key.pub): install.sh runs from a copy of the action's scripts
        self.key = self.root / 'release-key.pem'
        subprocess.run(['openssl', 'genpkey', '-algorithm', 'EC', '-pkeyopt', 'ec_paramgen_curve:P-256', '-out', str(self.key)], check=True, capture_output=True)
        self.checkout = self.root / 'checkout'
        shutil.copytree(ROOT / 'canon/ci/action', self.checkout / 'canon/ci/action')
        self.own_key = self.checkout / 'canon/ci/release-key.pub'
        self.public_half(self.key, self.own_key)

    @staticmethod
    def public_half(key, out):
        subprocess.run(['openssl', 'pkey', '-in', str(key), '-pubout', '-out', str(out)], check=True, capture_output=True)

    def env(self, **updates):
        env = dict(PATH=f'{self.bin}:{os.environ["PATH"]}', RUNNER_TEMP=str(self.root), GH_TOKEN='test', FL_TAG='v0.1.0',
                   FL_REPOSITORY='crowd-volt/frostline', FL_KIT_DIR=str(self.root / 'kit'), FL_CPUINFO=str(self.cpu),
                   GITHUB_OUTPUT=str(self.root / 'output'), FAKE_LOG=str(self.root / 'log'),
                   FL_OUT=str(self.root / 'results'), FL_REC_DIR=str(self.root / 'rec'), FL_JOB='ios',
                   TEST_SIGNING_KEY=str(self.key))
        env.update(updates)
        return env

    def install(self, step='install', **updates):
        return subprocess.run(['bash', str(self.checkout / INSTALL), step], env=self.env(**updates), text=True, capture_output=True)

    def run_tests(self, **updates):
        return subprocess.run(['bash', str(ROOT / RUN)], env=self.env(**updates), text=True, capture_output=True)

    def outputs(self):
        return dict(line.split('=', 1) for line in (self.root / 'output').read_text().splitlines())

    def test_metadata_names_both_steps(self):
        text = (ROOT / 'action.yml').read_text()
        for step in ('preflight', 'install'):
            self.assertIn(f'bash "$GITHUB_ACTION_PATH/{INSTALL}" {step}', text)
        self.assertIn(f'bash "$GITHUB_ACTION_PATH/{RUN}"', text)

    def test_default_install(self):
        result = self.install()
        self.assertEqual(result.returncode, 0, result.stderr)
        called = (self.root / 'called').read_text().splitlines()
        self.assertEqual(called[:3] + called[4:], ['bash', 'install-test.sh', '--kit', '--yes', '--single-owner', '--no-prewarm'])
        self.assertEqual(Path(called[3]).name, 'frostline-kit-test.tar')   # the verified kit, by its path

    def test_a_cached_kit_is_checked_and_not_downloaded_again(self):
        self.assertEqual(self.install().returncode, 0)
        (self.root / 'gh-called').unlink()
        result = self.install(GH_TOKEN='')   # a cache hit needs no token
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('kit: from the cache', result.stdout)
        self.assertFalse((self.root / 'gh-called').exists())
        with open(self.root / 'kit/frostline-kit-test.tar', 'a') as kit:
            kit.write('changed')
        (self.root / 'called').unlink()
        self.assertNotEqual(self.install().returncode, 0)   # a changed cached kit fails its checksum before sudo
        self.assertFalse((self.root / 'called').exists())

    def make_room(self, free, installer='FLOOR_DISK_GB=45\nFLOOR_DISK_NO_PREWARM_GB=36 # CI', **updates):
        # each call: a fresh count and log, and a fresh release download carrying this installer
        (self.root / 'df-calls').unlink(missing_ok=True)
        (self.root / 'sudo-log').unlink(missing_ok=True)
        shutil.rmtree(self.root / 'kit', ignore_errors=True)
        result = self.install(RUNNER_ENVIRONMENT='github-hosted', FL_MAKE_ROOM='true', FAKE_FREE=free, FAKE_INSTALLER=installer,
                              **updates)
        self.assertEqual(result.returncode, 0, result.stderr)
        log = (self.root / 'sudo-log').read_text().splitlines()
        self.assertEqual(log[-1].split()[:2], ['bash', 'install-test.sh'])   # the room is made before the installer runs
        self.rm = [line.split()[3:] for line in log if line.startswith('rm -rf -- ')]
        return [words[0] for words in self.rm], result.stdout

    def test_make_room_deletes_only_until_the_installer_has_its_room(self):
        gone, out = self.make_room('34 39')   # the installer's CI floor is 36 GB: the first tier is enough
        self.assertEqual(gone, ['/usr/share/swift'])
        self.assertIn('room: 39 GB free, the installer asks 36 GB; 1 of 5 tiers deleted', out)
        gone, _ = self.make_room('106')       # a runner with room deletes nothing
        self.assertEqual(gone, [])
        self.assertIn('chmod go-w /opt', (self.root / 'sudo-log').read_text())

    def test_make_room_for_an_installer_without_a_ci_floor(self):
        gone, out = self.make_room('34 39 45 46', installer='FLOOR_DISK_GB=45')
        self.assertEqual(gone, ['/usr/share/swift', '/usr/share/dotnet', '/opt/hostedtoolcache'])
        self.assertIn('the installer asks 45 GB', out)
        _, out = self.make_room('20', installer='')   # nothing to read: the old 45 GB, every tier, and the installer says why
        self.assertIn('the installer asks 45 GB; 5 of 5 tiers deleted', out)

    def test_make_room_deletes_only_its_own_fixed_list_whatever_the_environment(self):
        # SEC-3452 F3: nothing a workflow sets reaches sudo rm. Every tier runs here (never enough room), with hostile variables.
        hostile = {'FL_ROOM_PATHS': '/', 'FL_MAKE_ROOM_PATHS': '/home', 'IFS': '/', 'FL_TIERS': '/', 'INPUT_MAKE_ROOM': '/'}
        self.make_room('0', **hostile)
        words = [w for line in self.rm for w in line if not w.startswith('/usr/local/julia')]   # a glob: only what the host has
        self.assertEqual(words, [
            '/usr/share/swift', '/usr/lib/jvm', '/usr/local/aws-cli', '/usr/local/share/powershell', '/opt/microsoft',
            '/usr/share/kotlinc', '/usr/local/lib/android', '/usr/local/.ghcup', '/opt/ghc', '/usr/share/miniconda',
            '/usr/local/share/chromium', '/opt/google', '/usr/local/share/boost',
            '/usr/share/dotnet', '/opt/hostedtoolcache', '/opt/az'])
        tiers = re.search(r'(?ms)^  local tiers=\((.*?)\)$', (ROOT / INSTALL).read_text())
        self.assertIsNotNone(tiers)
        self.assertNotIn('$', tiers.group(1))   # a literal list: no variable, no command

    def test_make_room_only_on_a_hosted_runner_and_when_asked(self):
        for env in ({'RUNNER_ENVIRONMENT': 'self-hosted', 'FL_MAKE_ROOM': 'true'},
                    {'RUNNER_ENVIRONMENT': 'github-hosted', 'FL_MAKE_ROOM': 'false'}):
            with self.subTest(**env):
                self.assertEqual(self.install(FAKE_FREE='10', **env).returncode, 0)
                self.assertNotIn('rm ', (self.root / 'sudo-log').read_text())
                self.assertNotIn('chmod', (self.root / 'sudo-log').read_text())

    def test_the_installer_names_the_floor_make_room_reads(self):
        installer = (ROOT / 'canon/stack/kit/install.sh').read_text()
        self.assertRegex(installer, r'(?m)^FLOOR_DISK_NO_PREWARM_GB=\d+ ')
        self.assertRegex((ROOT / INSTALL).read_text(), r"s/\^FLOOR_DISK_NO_PREWARM_GB=")

    def test_release_tag_can_select_the_matching_kit(self):
        for ref in ('v0.1.0', 'alpha-4.38.35', 'alpha-4.38.34.1'):
            with self.subTest(ref=ref):
                result = self.install('preflight', FL_TAG='', FL_ACTION_REF=ref)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(self.outputs()['tag'], ref)
        for ref in ('main', 'alpha-4.38', 'beta-4.38.35', '4.38.35.1.2'):
            with self.subTest(ref=ref):
                self.assertNotEqual(self.install('preflight', FL_TAG='', FL_ACTION_REF=ref).returncode, 0)

    def test_with_install_off_no_release_is_named(self):
        # Frostline already on a self-hosted runner: tests only, from any ref (probe 12-15: refused for want of a tag)
        result = self.install('preflight', FL_TAG='', FL_ACTION_REF='main', FL_INSTALL='false')
        self.assertEqual(result.returncode, 0, result.stderr)
        out = self.root / 'output'
        self.assertNotIn('tag=', out.read_text() if out.exists() else '')
        self.assertIn('ilrcpc and jscvt present', result.stdout)   # the runner is still checked

    def test_an_empty_action_ref_falls_back_to_the_action_path(self):
        # github.action_ref can be empty in a composite action; the checkout folder still names the ref
        path = str(self.root / '_actions/crowd-volt/frostline/alpha-4.38.35')
        self.assertEqual(self.install('preflight', FL_TAG='', FL_ACTION_REF='', GITHUB_ACTION_PATH=path).returncode, 0)
        for bad in (self.root / 'main', self.root / '_actions/crowd-volt/frostline/main'):
            self.assertNotEqual(self.install('preflight', FL_TAG='', FL_ACTION_REF='', GITHUB_ACTION_PATH=str(bad)).returncode, 0)

    def test_the_cpu_must_have_the_m1_feature_level(self):
        result = self.install('preflight')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('cpu: part 0xd49, ilrcpc and jscvt present', result.stdout)
        self.cpu.write_text(N1)
        result = self.install('preflight')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('part 0xd0c) lacks ilrcpc jscvt', result.stderr)

    def test_platform_and_import_are_one_argument_each(self):
        platform = self.root / 'Test Developer'
        for sub in ('usr', 'Library'):
            (platform / sub).mkdir(parents=True)
        runtime = self.root / 'My Runtime.dmg'
        runtime.touch()
        result = self.install(FL_PLATFORM=str(platform), FL_IMPORT_FROM=str(runtime))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.root / 'called').read_text().splitlines()[-4:],
                         ['--xctest-platform', str(platform), '--import-from', str(runtime)])

    def test_refuse_before_sudo(self):
        for case in (dict(FL_TAG='--help'), dict(FL_TAG=''), dict(FL_PLATFORM='relative'), dict(FL_IMPORT_FROM='rt.dmg'),
                     dict(FL_IMPORT_FROM='/no/such/runtime'), dict(FL_REPOSITORY='x'), dict(FL_KIT_DIR='kit'),
                     dict(BAD='modified'), dict(BAD='missing'), dict(BAD='extra'), dict(GH_TOKEN=''), dict(BAD='unsigned'),
                     dict(BAD='nosig')):
            with self.subTest(case=case):
                self.assertNotEqual(self.install(**case).returncode, 0)
                self.assertFalse((self.root / 'called').exists())
        for case in (dict(ARCH='x86_64'), dict(FL_TAG='')):
            with self.subTest(case=case):
                self.assertNotEqual(self.install('preflight', **case).returncode, 0)

    def test_the_signature_is_checked_with_the_actions_own_key(self):
        # SEC-3133: SHA256SUMS.sig under canon/ci/release-key.pub of the action's checkout; a release's own key is never read,
        # and nothing in the environment names another
        text = (ROOT / INSTALL).read_text()
        self.assertIn('-p SHA256SUMS.sig', text)
        self.assertNotIn('FL_RELEASE_KEY', text)
        result = self.install(BAD='unsigned')
        self.assertIn('::error::SHA256SUMS is not signed by the release key', result.stderr)
        # a checkout whose key is another one's refuses the release, whatever key the environment names
        other = self.root / 'other.pem'
        subprocess.run(['openssl', 'genpkey', '-algorithm', 'EC', '-pkeyopt', 'ec_paramgen_curve:P-256', '-out', str(other)], check=True, capture_output=True)
        signer = self.root / 'signer.pub'
        self.public_half(self.key, signer)
        self.public_half(other, self.own_key)
        result = self.install(FL_RELEASE_KEY=str(signer), FL_KIT_DIR=str(self.root / 'kit-signer'))   # a fresh download, signed
        self.assertIn('::error::SHA256SUMS is not signed by the release key', result.stderr)
        self.assertFalse((self.root / 'called').exists())
        self.own_key.unlink()   # a checkout without the key (a tree older than canon/ci/release-key.pub)
        result = self.install()
        self.assertIn(f"::error::This action's checkout has no release key ({self.own_key})", result.stderr)
        self.assertFalse((self.root / 'called').exists())

    def test_an_empty_token_names_the_input(self):
        # gh alone would answer with its generic `gh auth login` hint
        result = self.install(GH_TOKEN='')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('::error::The token input is empty', result.stderr)

    def app(self):
        app = self.root / 'My App.app'
        app.mkdir()
        return str(app)

    def test_one_flow_runs_once_on_the_recorded_device(self):
        flow = self.root / 'login.yaml'
        flow.touch()
        result = self.run_tests(FL_APP=self.app(), FL_FLOWS=str(flow), FL_RECORD_SECONDS='20')
        self.assertEqual(result.returncode, 0, result.stderr)
        log = (self.root / 'log').read_text()
        self.assertEqual(log.count('test flow'), 1)
        self.assertIn('up My App', log)
        # the recorded device is the runner's own, and only it is stopped: the box may hold others' devices (probe 12-16)
        dev = re.search(r'^\[(ci-[0-9a-f]{10})\] up My App$', log, re.M)
        self.assertIsNotNone(dev, log)
        self.assertIn('[%s] down --wait' % dev.group(1), log)
        self.assertNotIn('--all', log)
        self.assertIn('app add %s --no-warm' % (self.root / 'My App.app'), log)
        self.assertIn('--background --video --seconds 20', log)
        out = self.outputs()
        self.assertEqual(out['result'], 'passed')
        self.assertEqual(out['recording'], str(self.root / 'rec/frostline-ios-1.mp4'))
        self.assertTrue(Path(out['recording']).is_file())
        self.assertFalse((self.root / 'results/recording').exists())   # the frames stay on the runner
        summary = (self.root / 'results/summary.md').read_text()
        self.assertIn('### ✅ iOS tests passed', summary)
        self.assertIn('| Flow `login.yaml` | passed | 1 / 1 |', summary)
        self.assertIn('Frostline canon 9.9.9, on', summary)   # the release, not the version JSON (probe 12-15)

    def test_a_suite_reports_its_failed_flows_and_records_one(self):
        flows = self.root / 'flows'
        flows.mkdir()
        for name in ('b.yaml', 'a.yaml', 'config.yaml'):
            (flows / name).touch()
        result = self.run_tests(FL_APP=self.app(), FL_FLOWS=str(flows), FL_DEVICES='3', FAKE_JUNIT=FAIL1, FAKE_RC='11')
        self.assertEqual(result.returncode, 0, result.stderr)
        log = (self.root / 'log').read_text()
        self.assertIn(f'test flow {flows} --app My App --devices 3', log)
        self.assertIn(f'test flow {flows}/a.yaml --output', log)   # the first flow of the folder, not config.yaml
        self.assertEqual(self.outputs()['result'], 'failed')
        summary = (self.root / 'results/summary.md').read_text()
        self.assertIn('### ❌ iOS tests failed', summary)
        self.assertIn('| Flows | failed | 1 / 2 |', summary)
        self.assertIn('- Flows: `login shows home` failed', summary)

    def test_on_a_hosted_runner_the_suite_goes_down_before_the_recording(self):
        # bg-idle 12-18: the suite's standbys made the recording's up a second device, refused beside the shared-cache build
        flows = self.root / 'flows'
        flows.mkdir()
        (flows / 'a.yaml').touch()
        app = self.app()
        for runner, want in (('github-hosted', True), ('self-hosted', False)):
            with self.subTest(runner=runner):
                (self.root / 'log').unlink(missing_ok=True)
                result = self.run_tests(FL_APP=app, FL_FLOWS=str(flows), FAKE_JUNIT=PASS2, RUNNER_ENVIRONMENT=runner)
                self.assertEqual(result.returncode, 0, result.stderr)
                log = (self.root / 'log').read_text().splitlines()
                calls = [line.split('] ', 1)[-1] for line in log]
                if want:
                    down = calls.index('down --all --wait')
                    self.assertLess(calls.index(f'test flow {flows} --app My App --devices 1 --output {self.root}/results/flows'), down)
                    self.assertLess(down, next(i for i, c in enumerate(calls) if c.startswith('up ')))
                else:
                    self.assertNotIn('down --all --wait', calls)
        (self.root / 'log').unlink(missing_ok=True)
        self.run_tests(FL_APP=app, FL_FLOWS=str(flows / 'a.yaml'), RUNNER_ENVIRONMENT='github-hosted')   # one flow: no suite
        self.assertNotIn('down --all', (self.root / 'log').read_text())

    def test_a_refused_launch_names_its_reason(self):
        # the reason was in up's JSON, which went to /dev/null: the job said only "failed" (onboarding-2 12-16)
        flow = self.root / 'login.yaml'
        flow.touch()
        result = self.run_tests(FL_APP=self.app(), FL_FLOWS=str(flow), FL_RECORD_SECONDS='20', FAKE_UP_FULL='1')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('frostline up My App failed: the box is full: 0.0 GiB is free', result.stderr + result.stdout)

    def test_xctest_alone_and_recording_off(self):
        result = self.run_tests(FL_XCT_PRODUCTS=str(self.root), FAKE_JUNIT=PASS2, FL_RECORD_SECONDS='0')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn('record', (self.root / 'log').read_text())
        self.assertEqual(self.outputs()['recording'], '')
        self.assertIn('| XCTest | passed | 2 / 2 |', (self.root / 'results/summary.md').read_text())

    def test_run_refuses_bad_inputs(self):
        for case in (dict(), dict(FL_FLOWS='x.yaml'), dict(FL_XCT_PRODUCTS='p', FL_DEVICES='9'),
                     dict(FL_XCT_PRODUCTS='p', FL_RECORD_SECONDS='ten'), dict(FL_XCT_PRODUCTS='p', FL_OUT='rel')):
            with self.subTest(case=case):
                self.assertNotEqual(self.run_tests(**case).returncode, 0)


    def rn_push(self, deps=True, **updates):
        shell = self.root / 'build' / 'MyApp.app'
        shell.mkdir(parents=True, exist_ok=True)
        project = self.root / 'MyApp'
        project.mkdir(exist_ok=True)
        if deps:
            (project / 'node_modules').mkdir(exist_ok=True)
        (project / 'package.json').write_text('{}')
        env = dict(FL_RN_SHELL=str(shell) + '/', FL_RN_PROJECT=str(project), FL_RN_OUT=str(self.root / 'rn'), GH_TOKEN='')
        env.update(updates)
        return subprocess.run(['bash', str(ROOT / RN_PUSH)], env=self.env(**env), text=True, capture_output=True)

    def test_rn_shell_gets_the_project_javascript_and_becomes_the_app(self):
        result = self.rn_push(FL_RN_ENTRY_FILE='index.js')
        self.assertEqual(result.returncode, 0, result.stderr)
        log = (self.root / 'log').read_text()
        self.assertIn('rn push --shell %s --project %s --out %s --entry-file index.js --json' % (
            self.root / 'build/MyApp.app', self.root / 'MyApp', self.root / 'rn/MyApp.app'), log)
        self.assertEqual(self.outputs()['app'], str(self.root / 'rn/MyApp.app'))
        self.assertIn('7 files replaced; export 4.1 s, Hermes 25.8 s', result.stdout)
        # an arm64 runner without qemu gets it: npm's hermesc is x86-64 only
        self.assertIn('install\n-y\n-qq\nqemu-user-static', (self.root / 'called').read_text())
        self.assertNotIn('::notice::', result.stdout)

    def test_rn_shell_with_a_compiler_or_on_x86_installs_nothing(self):
        for case in (dict(FL_RN_HERMESC='/opt/hermesc'), dict(ARCH='x86_64')):
            with self.subTest(case=case):
                (self.root / 'called').unlink(missing_ok=True)
                result = self.rn_push(**case)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertFalse((self.root / 'called').exists())
        self.assertIn('--hermesc /opt/hermesc', (self.root / 'log').read_text())

    def test_rn_shell_without_a_record_says_how_to_keep_one(self):
        result = self.rn_push(FL_RN_HERMESC='/opt/hermesc', FAKE_RN_NATIVE='recorded')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('::notice::rn-shell had no record of the native code it was built from', result.stdout)

    def test_a_native_change_stops_the_job_with_the_push_words(self):
        answer = ('{"ok":false,"error":"native-changed","changes":["expo-image 1.0.0 → 2.0.0"],"message":"the project\'s native '
                  'code changed since this shell was built (expo-image 1.0.0 → 2.0.0): build a new shell on a Mac"}')
        result = self.rn_push(FL_RN_HERMESC='/opt/hermesc', FAKE_RN_ANSWER=answer)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("::error::rn push: the project's native code changed since this shell was built (expo-image 1.0.0 → 2.0.0): "
                      'build a new shell on a Mac', result.stderr)
        self.assertNotIn('app=', (self.root / 'output').read_text() if (self.root / 'output').exists() else '')

    def test_rn_push_refuses_bad_inputs(self):
        app = self.app()
        for case, words in ((dict(FL_APP=app), 'not both'), (dict(FL_RN_SHELL=str(self.root)), 'must be a simulator .app'),
                            (dict(FL_RN_PROJECT=str(self.root / 'none')), 'package.json'), (dict(FL_RN_OUT='rel'), 'absolute')):
            with self.subTest(case=case):
                result = self.rn_push(**case)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(words, result.stderr)
        (self.root / 'MyApp/node_modules').rmdir()
        self.assertIn('npm ci', self.rn_push(deps=False).stderr)


if __name__ == '__main__':
    unittest.main()
