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
touch install-test.sh frostline-kit-test.tar
sha256sum install-test.sh frostline-kit-test.tar > SHA256SUMS
signed=SHA256SUMS
case "${BAD:-}" in
    missing) sed -i '1d' SHA256SUMS ;;
    modified) echo changed >> frostline-kit-test.tar ;;
    extra) touch install-second.sh ;;
    unsigned) echo other > other.txt; signed=other.txt ;;
esac
[[ ${BAD:-} == nosig ]] || openssl dgst -sha256 -sign "$TEST_SIGNING_KEY" -out SHA256SUMS.sig -- ${signed}""",
            'sudo': '[[ -z ${GH_TOKEN:-} ]] && printf "%s\\n" "$@" > "$RUNNER_TEMP/called"',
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


if __name__ == '__main__':
    unittest.main()
