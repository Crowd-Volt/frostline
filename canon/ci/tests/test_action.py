"""Exercise the action's scripts without GitHub credentials, sudo, an Arm host or a Frostline install."""
import json
import os
import re
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[3]
INSTALL = 'canon/ci/action/install.sh'
RUN = 'canon/ci/action/run.sh'
RN_PUSH = 'canon/ci/action/rn-push.sh'
SUMMARY = 'canon/ci/action/summary.sh'
PREVIEW = 'canon/ci/action/preview.sh'
N2 = 'Features\t: fp asimd atomics asimdrdm jscvt fcma lrcpc sha3 asimddp ilrcpc flagm sb\nCPU part\t: 0xd49\n'
N1 = 'Features\t: fp asimd evtstrm aes pmull sha1 sha2 crc32 atomics fphp asimdhp cpuid asimdrdm lrcpc dcpop asimddp\nCPU part\t: 0xd0c\n'
# the fake frostline: `test` writes the JUnit file FAKE_JUNIT names (or none) and exits FAKE_RC; record writes a video
FROSTLINE = r'''
echo "${FROSTLINE_DEVICE:+[$FROSTLINE_DEVICE] }$*" >> "$FAKE_LOG"
case "$1 ${2:-}" in
  "version --json") echo '{"cmd":"version","release":"canon 9.9.9","version":"9.9.9","source_offer":{"tarball":"x"},"ok":true}' ;;
  "device types") echo "${FAKE_TYPES:-}" ;;
  "status --json") echo "{\"shared_cache\":{\"ready\":${FAKE_CACHE_READY:-false}}}" ;;
  "up "*) if [[ -n ${FAKE_UP_FULL:-} || ( -n ${FAKE_SECOND_UP_FULL:-} && $(grep -cE "up $2( |\$)" "$FAKE_LOG") == 2 ) ]]; then echo '{"cmd":"up","error":"full","message":"the box is full: 0.0 GiB is free","ok":false}'; exit 1; fi ;;
  "test xctest"|"test flow")
    out=; prev=; for a in "$@"; do case $prev in --junit) out=$a ;; --output) out=$a/junit.xml ;; esac; prev=$a; done
    if [[ -n ${FAKE_JUNIT:-} && -n $out && $* != *recorded-flow* ]]; then
      [[ $2 != xctest ]] || [[ -d $(dirname "$out") ]] || exit 125   # as the real one: it makes no folder for its --junit file
      mkdir -p "$(dirname "$out")"; printf '%s' "$FAKE_JUNIT" > "$out"
      [[ -z ${FAKE_SUMMARY:-} ]] || printf '%s' "$FAKE_SUMMARY" > "$(dirname "$out")/summary.json"
    fi
    exit "${FAKE_RC:-0}" ;;
  "--device "*)   # _forward-agent: the kit's end of a device forward, one connection from the app that asks for /ping
    [[ $* == *" _forward-agent "* ]] || exit 0
    exec python3 -I "$(dirname "$0")/fake-forward-agent" "$@" ;;
  "record --stop") grep -qxF -- "$3" "$FAKE_LOG.takes" || exit 2; mkdir -p "$3"; echo video > "$3/video.mp4" ;;
  "record "*)   # as the real one: it refuses a folder it recorded into before, even once that is deleted
    if [[ -n ${FAKE_RECORD_SAYS:-} ]]; then echo "$FAKE_RECORD_SAYS"; exit 1; fi
    if grep -qsxF -- "$2" "$FAKE_LOG.takes"; then
      echo '{"cmd":"record","error":"ownership","message":"recording evidence already exists; use a new output directory","ok":false}'; exit 1
    fi
    echo "$2" >> "$FAKE_LOG.takes" ;;
  "rn push")
    out=; prev=; for a in "$@"; do [[ $prev == --out ]] && out=$a; prev=$a; done
    [[ -n ${FAKE_RN_ANSWER:-} ]] && { echo "$FAKE_RN_ANSWER"; exit 1; }
    echo "{\"ok\":true,\"app\":\"$out\",\"native\":\"${FAKE_RN_NATIVE:-unchanged}\",\"files\":7,\"export_s\":4.1,\"compile_s\":25.8}" ;;
esac
exit 0
'''
# the device's end of one forward, in frostline_forward.py's own frames: HELLO, then the localhost event once the app's unit is
# there, then one connection that sends a request and writes the answer beside the log
FORWARD_AGENT = '''
import json, os, pathlib, struct, sys
H = struct.Struct('>BII')
r, w = sys.stdin.buffer, sys.stdout.buffer
def send(t, c=0, p=b''):
    w.write(H.pack(t, c, len(p)) + p); w.flush()
def recv():
    t, c, n = H.unpack(r.read(H.size))
    return t, c, r.read(n)
refuse = os.environ.get('FAKE_FORWARD_REFUSED')
if refuse:
    send(11, 0, json.dumps({'ok': False, 'message': refuse}).encode()); sys.exit(1)
localhost = '--localhost' in sys.argv
send(1, 0, json.dumps({'ok': True, 'address': '127.150.2.3', 'localhost_mapped': False, 'localhost_why': None}).encode())
if localhost:
    send(10, 0, json.dumps({'event': 'localhost', 'mapped': True, 'why': None}).encode())
if localhost and os.environ.get('FAKE_FORWARD_DIES'):   # kit 0.2.0
    send(11, 0, b'{"ok": true, "reason": "stopped"}'); sys.exit(0)
send(2, 7, b'{"id": "x"}')
got = b''
while True:
    t, c, p = recv()
    if t == 3:
        send(5, 7, b'GET /ping HTTP/1.0\\r\\n\\r\\n')
        if os.environ.get('FAKE_APP_HANGS_UP'):   # the app closes the connection while the server holds its answer
            send(7, 7)
    elif t == 5:
        got += p
    elif t in (4, 6):
        log = pathlib.Path(os.environ['FAKE_LOG'] + '.forward')
        with log.open('ab') as f:
            f.write(b'refused\\n' if t == 4 else got.split(b'\\r\\n\\r\\n')[-1] + b'\\n')
        send(6, 7)   # the app has its answer and closes its end
        if os.environ.get('FAKE_SESSION_ENDS'):
            send(11, 0, b'{"ok": true, "reason": "session-changed"}'); sys.exit(0)
    elif t == 11:
        break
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
        (self.bin / 'fake-forward-agent').write_text(FORWARD_AGENT)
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
                   FL_ERRORS=str(self.root / 'results/error.txt'),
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

    def test_the_preview_action_names_its_release_by_the_checkout_above_it(self):
        # crowd-volt/frostline/preview@REF runs from the folder preview/ of the checkout at REF
        path = str(self.root / '_actions/crowd-volt/frostline/v0.3.0/preview')
        result = self.install('preflight', FL_TAG='', FL_ACTION_REF='', GITHUB_ACTION_PATH=path)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('tag=v0.3.0', (self.root / 'output').read_text())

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

    def test_another_ios_is_set_up_beside_the_default_one(self):
        self.assertEqual(self.install(FL_RUNTIME='27.2-duo').returncode, 0)
        first, second = (self.root / 'sudo-log').read_text().splitlines()
        self.assertTrue(first.startswith('bash install-test.sh --kit '), first)
        self.assertEqual(second, 'bash install-test.sh --runtime 27.2-duo --no-prewarm --yes')
        (self.root / 'sudo-log').unlink()
        self.assertEqual(self.install().returncode, 0)
        self.assertEqual(len((self.root / 'sudo-log').read_text().splitlines()), 1)   # the default iOS alone: nothing more

    def test_the_room_asked_for_holds_the_other_ios_too(self):
        said = {}
        for ios in ('', '27.2'):
            r = self.install(FL_MAKE_ROOM='true', RUNNER_ENVIRONMENT='github-hosted', FL_RUNTIME=ios, FAKE_FREE='500',
                             FAKE_INSTALLER='FLOOR_DISK_NO_PREWARM_GB=36')
            self.assertEqual(r.returncode, 0, r.stderr)
            said[ios] = int(re.search(r'the installer asks (\d+) GB', r.stdout)[1])
        self.assertEqual(said[''], 36)
        self.assertEqual(said['27.2'], 36 + 23)

    def test_the_ios_of_every_install_is_not_set_up_a_second_time(self):
        """a matrix of 26.5 and 27.2: no second setup and no room for one. The installer says which it is, by every name the kit takes for it"""
        sys.path.insert(0, str(ROOT / 'canon/stack/tools'))
        self.addCleanup(sys.path.remove, str(ROOT / 'canon/stack/tools'))
        import frostline_setup
        row = frostline_setup.BUILDS[frostline_setup.DEFAULT_KEY]
        described = frostline_setup.DEFAULT_KEY.removesuffix('-' + row['arch'])
        names = [frostline_setup.called(row), described.removesuffix('-' + row['build']), row['build'], described, frostline_setup.DEFAULT_KEY]
        self.assertEqual({frostline_setup.runtime_named(name) for name in names}, {frostline_setup.DEFAULT_KEY})
        said = re.search(r"(?m)^DEFAULT_IOS=.*", (ROOT / 'canon/stack/kit/install.sh').read_text())
        installer = 'FLOOR_DISK_NO_PREWARM_GB=36\n' + (said[0] if said else '')
        for name, room, calls in (*((name, 36, 1) for name in names), ('27.2', 36 + 23, 2), ('6.5', 36 + 23, 2)):
            with self.subTest(name=name):
                (self.root / 'sudo-log').unlink(missing_ok=True)
                shutil.rmtree(self.root / 'kit', ignore_errors=True)
                r = self.install(FL_MAKE_ROOM='true', RUNNER_ENVIRONMENT='github-hosted', FL_RUNTIME=name, FAKE_FREE='500', FAKE_INSTALLER=installer)
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertEqual(int(re.search(r'the installer asks (\d+) GB', r.stdout)[1]), room)
                self.assertEqual(sum(line.startswith('bash ') for line in (self.root / 'sudo-log').read_text().splitlines()), calls)

    def test_a_phone_and_an_ios_are_plain_words(self):
        for case in (dict(FL_DEVICE_TYPE='iPhone 16 Pro', FL_RUNTIME='27.2-duo'), dict(FL_DEVICE_TYPE='393x852'), {}):
            with self.subTest(case=case):
                self.assertEqual(self.install('preflight', **case).returncode, 0)
        for case in (dict(FL_DEVICE_TYPE='--device'), dict(FL_DEVICE_TYPE='a/b'), dict(FL_DEVICE_TYPE='a\nb'), dict(FL_RUNTIME='--remove'), dict(FL_RUNTIME='27.2 x')):
            with self.subTest(case=case):
                r = self.install('preflight', **case)
                self.assertNotEqual(r.returncode, 0)
                self.assertIn('must be', r.stderr)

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

    def test_a_runner_without_gh_is_told_what_to_install(self):
        # GitHub's hosted runners have gh, a self-hosted one may not: bash's own answer is `gh: command not found`
        bare = self.root / 'bare'
        bare.mkdir()
        for tool in ('bash', 'dirname', 'mkdir', 'rm'):   # all that the step uses before the download
            (bare / tool).symlink_to(shutil.which(tool))
        result = self.install(PATH=str(bare))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('::error::This runner has no gh', result.stderr)
        self.assertNotIn('command not found', result.stderr)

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
        self.assertEqual(list((self.root / 'results').glob('recording*')), [])   # the frames stay on the runner
        summary = (self.root / 'results/summary.md').read_text()
        self.assertIn('### ✅ iOS tests passed', summary)
        self.assertIn('| Flow login\\.yaml | passed | 1 / 1 |', summary)
        self.assertIn('Frostline canon 9.9.9, on', summary)   # the release, not the version JSON (probe 12-15)

    def test_every_run_is_on_the_phone_and_the_ios_that_are_named(self):
        flows = self.root / 'flows'
        flows.mkdir()
        (flows / 'fold.yaml').touch()
        products = self.root / 'Products'
        products.mkdir()
        result = self.run_tests(FL_APP=self.app(), FL_FLOWS=str(flows), FL_XCT_PRODUCTS=str(products), FL_DEVICE_TYPE='iphone-duo-closed',
                                FL_RUNTIME='27.2-duo', FAKE_JUNIT=PASS2)
        self.assertEqual(result.returncode, 0, result.stderr)
        log = (self.root / 'log').read_text()
        named = '--device-type iphone-duo-closed --runtime 27.2-duo'
        self.assertIn(f'test xctest {products} {named} --evidence-dir', log)
        self.assertIn(f'test flow {flows} --app My App --devices 1 {named} --output', log)
        self.assertRegex(log, f'up My App {named}\n')
        self.assertIn('### ✅ iOS tests passed on iphone\\-duo\\-closed, iOS 27\\.2\\-duo', (self.root / 'results/summary.md').read_text())

    def test_two_phones_of_one_job_have_names_of_their_own(self):
        text = (ROOT / 'action.yml').read_text()
        phone = "${{ inputs.device-type && format('-{0}', inputs.device-type) || '' }}"
        self.assertEqual(text.count('${{ github.job }}'), 4)   # the recording and the device, two artifacts, the comment
        self.assertEqual(text.count('${{ github.job }}' + phone), 4)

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
        self.assertIn('- Flows: login shows home failed', summary)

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

    def test_a_jobs_app_starts_where_no_earlier_job_left_it(self):
        """a self-hosted runner keeps the recording's device: its up says that a test begins (appdata.py, begins_a_test)"""
        for name, up in (('run.sh', 'frostline up "$app_name"'), ('preview.sh', 'frostline up "preview-$s"')):
            text = (ROOT / 'canon/ci/action' / name).read_text()
            line = next(x for x in text.splitlines() if up in x)
            self.assertIn('FROSTLINE_KEPT_SCENE=0 ', line.split('frostline up')[0], name)

    def test_every_job_of_one_runner_has_its_recording(self):
        """a self-hosted runner has one temp folder for all its jobs, emptied in between (0.5.1 and 0.6.0: the second job had none)"""
        flow = self.root / 'login.yaml'
        flow.touch()
        app = self.app()
        for job in ('ios', 'nightly', 'ios'):
            shutil.rmtree(self.root / 'results', ignore_errors=True)
            shutil.rmtree(self.root / 'rec', ignore_errors=True)
            result = self.run_tests(FL_APP=app, FL_FLOWS=str(flow), FL_RECORD_SECONDS='20', FL_JOB=job)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(self.outputs()['recording'], str(self.root / f'rec/frostline-{job}-1.mp4'))
            self.assertNotIn('recording', (self.root / 'results/summary.md').read_text())

    def test_a_recording_that_does_not_start_says_why(self):
        flow = self.root / 'login.yaml'
        flow.touch()
        app = self.app()
        for says, line in (
            ('{"cmd":"record","message":"there is no room for another recording of yours","ok":false}',
             '- the recording did not start: there is no room for another recording of yours\n'),
            ('{"cmd":"record","message":"[x](https://example.com)","ok":false}',
             '- the recording did not start: \\[x\\]\\(https\\:\\/\\/example\\.com\\)\n'),
            ('no JSON at all', '- the recording did not start\n'),
        ):
            result = self.run_tests(FL_APP=app, FL_FLOWS=str(flow), FL_RECORD_SECONDS='20', FAKE_RECORD_SAYS=says)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(self.outputs()['recording'], '')
            self.assertEqual(self.outputs()['result'], 'passed')
            self.assertIn(line, (self.root / 'results/summary.md').read_text())
            self.assertIn(says, result.stderr)   # whole, in the step's log
            self.assertEqual(list((self.root / 'results').glob('recording*')), [])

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

    def test_each_xctest_target_named_is_a_run_and_a_row_of_its_own(self):
        result = self.run_tests(FL_XCT_PRODUCTS=str(self.root), FL_XCT_TARGETS='  UnitTests\n\nUI Tests \n', FAKE_JUNIT=PASS2, FL_RECORD_SECONDS='0')
        self.assertEqual(result.returncode, 0, result.stderr)
        out = self.root / 'results/xctest'
        self.assertEqual((self.root / 'log').read_text().splitlines()[:2],
                         [f'test xctest {self.root} --target {name} --evidence-dir {out}/{name}/run --junit {out}/{name}/junit.xml' for name in ('UnitTests', 'UI Tests')])
        summary = (self.root / 'results/summary.md').read_text()
        for name in ('UnitTests', 'UI Tests'):
            self.assertIn(f'| XCTest {name} | passed | 2 / 2 |', summary)
            self.assertTrue((out / name / 'junit.xml').is_file())

    def products(self, *names, file='App.xctestrun', enabled=True):
        import plistlib
        folder = self.root / 'products'
        folder.mkdir(exist_ok=True)
        (folder / file).write_bytes(plistlib.dumps({'__xctestrun_metadata__': {'FormatVersion': 2}, 'TestConfigurations': [
            {'Name': 'On', 'TestTargets': [{'BlueprintName': name, 'TestBundlePath': 'x'} for name in names]}, {'Name': 'Off', 'IsEnabled': False, 'TestTargets': [{'BlueprintName': 'Never'}]}]}))
        return folder

    def test_every_target_of_the_products_when_none_is_named(self):
        folder, out = self.products('UnitTests', 'UI Tests'), self.root / 'results/xctest'
        result = self.run_tests(FL_XCT_PRODUCTS=str(folder), FAKE_JUNIT=PASS2, FL_RECORD_SECONDS='0')
        self.assertEqual(result.returncode, 0, result.stderr)
        asked = [line for line in (self.root / 'log').read_text().splitlines() if line.startswith('test xctest')]
        self.assertEqual(asked, [f'test xctest {folder} --target {name} --evidence-dir {out}/{name}/run --junit {out}/{name}/junit.xml' for name in ('UnitTests', 'UI Tests')])
        self.assertIn('| XCTest UI Tests | passed | 2 / 2 |', (self.root / 'results/summary.md').read_text())

    def test_products_with_one_target_or_with_two_files_are_left_to_frostline(self):
        out = self.root / 'results/xctest'
        for file, names in (('App.xctestrun', ('UnitTests',)), ('Other.xctestrun', ('A', 'B')), ('App.xctestrun', ('../A', 'B'))):
            folder = self.products(*names, file=file)
            (self.root / 'log').unlink(missing_ok=True)
            self.run_tests(FL_XCT_PRODUCTS=str(folder), FAKE_JUNIT=PASS2, FL_RECORD_SECONDS='0')
            self.assertIn(f'test xctest {folder} --evidence-dir {out}/run --junit {out}/junit.xml', (self.root / 'log').read_text())
            if names[0] == 'A':
                (folder / file).unlink()

    def test_the_file_of_one_test_plan(self):
        self.products('Other')
        file, out = self.products('UnitTests', 'UITests', file='Few.xctestrun') / 'Few.xctestrun', self.root / 'results/xctest'
        self.run_tests(FL_XCT_PRODUCTS=str(file), FAKE_JUNIT=PASS2, FL_RECORD_SECONDS='0')
        for name in ('UnitTests', 'UITests'):
            self.assertIn(f'test xctest {file.parent} --xctestrun {file} --target {name} --evidence-dir {out}/{name}/run --junit {out}/{name}/junit.xml', (self.root / 'log').read_text())

    def test_a_named_xctest_target_that_ends_without_results_fails(self):
        result = self.run_tests(FL_XCT_PRODUCTS=str(self.root), FL_XCT_TARGETS='UITests', FAKE_RC='1', FL_RECORD_SECONDS='0')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.outputs()['result'], 'failed')
        self.assertIn('| XCTest UITests | failed | 0 / 1 |', (self.root / 'results/summary.md').read_text())

    def test_a_failed_test_is_told_with_its_reason_and_on_its_line(self):
        repo = self.root / 'repo'
        (repo / 'Tests').mkdir(parents=True)
        (repo / 'Tests/CartTests.swift').write_text('import XCTest\n')
        junit = ('<testsuites><testsuite><testcase classname="Shop.CartTests" name="testTotal"><failure message="/Users/runner/work/Shop/Shop/Tests/CartTests.swift:12: 3 is not 2">'
                 '/Users/runner/work/Shop/Shop/Tests/CartTests.swift:12: 3 is not 2</failure></testcase><testcase classname="Shop.CartTests" name="testEmpty"/></testsuite></testsuites>')
        result = self.run_tests(FL_XCT_PRODUCTS=str(self.root), FL_XCT_TARGETS='UnitTests\nMore', FAKE_JUNIT=junit, FAKE_RC='1', FL_RECORD_SECONDS='0', GITHUB_WORKSPACE=str(repo))
        self.assertEqual(result.returncode, 0, result.stderr)
        summary = (self.root / 'results/summary.md').read_text()
        self.assertIn('| XCTest UnitTests | failed | 1 / 2 |', summary)
        for target in ('UnitTests', 'More'):
            self.assertIn(f'- XCTest {target}: Shop\\.CartTests\\/testTotal failed: 3 is not 2 (Tests\\/CartTests\\.swift\\:12)\n', summary)
        # the same failure in two runs is one line of the pull request
        self.assertEqual([line for line in result.stdout.splitlines() if line.startswith('::')],
                         ['::error file=Tests/CartTests.swift,line=12,title=Shop.CartTests/testTotal::3 is not 2'])

    def test_blank_xctest_targets_are_none(self):
        result = self.run_tests(FL_XCT_PRODUCTS=str(self.root), FL_XCT_TARGETS=' \n\n', FAKE_JUNIT=PASS2, FL_RECORD_SECONDS='0')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.root / 'log').read_text().count('test xctest'), 1)
        self.assertNotIn('--target', (self.root / 'log').read_text())

    def test_run_refuses_bad_inputs(self):
        for case in (dict(), dict(FL_FLOWS='x.yaml'), dict(FL_XCT_PRODUCTS='p', FL_DEVICES='9'),
                     dict(FL_XCT_PRODUCTS='p', FL_RECORD_SECONDS='ten'), dict(FL_XCT_PRODUCTS='p', FL_OUT='rel'),
                     dict(FL_XCT_PRODUCTS='p', FL_XCT_TARGETS='../x'), dict(FL_FLOWS='x', FL_APP='y', FL_XCT_TARGETS='UITests')):
            with self.subTest(case=case):
                self.assertNotEqual(self.run_tests(**case).returncode, 0)

    def preview(self, **updates):
        updates = {'FL_OUT': str(self.root / 'preview'), 'FL_WORK': str(self.root / 'preview-work'), **updates}
        return subprocess.run(['bash', str(ROOT / PREVIEW)], env=self.env(**updates), text=True, capture_output=True)

    def test_preview_metadata_names_its_steps(self):
        text = (ROOT / 'preview/action.yml').read_text()
        for step in ('preflight', 'install'):
            self.assertIn(f'bash "$GITHUB_ACTION_PATH/../{INSTALL}" {step}', text)
        self.assertIn(f'bash "$GITHUB_ACTION_PATH/../{PREVIEW}"', text)
        # a fork's pull request: never pull_request_target, never a secret, and the comment only for this repository's branches
        self.assertNotIn('secrets.', text)
        self.assertIn('github.event.pull_request.head.repo.full_name == github.repository', text)

    def test_preview_refuses_bad_inputs(self):
        app = self.root / 'A.app'
        app.mkdir()
        for case in (dict(), dict(FL_BASE_APP=str(app)), dict(FL_RN_SHELL=str(app), FL_BASE_PROJECT='.'),
                     dict(FL_RN_SHELL=str(app), FL_BASE_APP=str(app), FL_BASE_PROJECT='.', FL_HEAD_PROJECT='.'),
                     dict(FL_BASE_APP=str(app), FL_HEAD_APP=str(app), FL_BASE_FLOW=str(self.root / 'none.yaml')),
                     dict(FL_BASE_APP=str(app), FL_HEAD_APP=str(app), FL_OUT='rel')):
            with self.subTest(case=case):
                result = self.preview(**case)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn('::error::', result.stderr)

    def test_preview_writes_its_smoke_flow_from_the_apps_bundle_id(self):
        import plistlib
        apps = []
        for side in ('base', 'head'):
            app = self.root / side / 'My App.app'
            app.mkdir(parents=True)
            with open(app / 'Info.plist', 'wb') as f:
                plistlib.dump({'CFBundleIdentifier': 'com.example.app', 'CFBundleDisplayName': '--My <%s>\n App' % side}, f, fmt=plistlib.FMT_BINARY)
            apps.append(app)
        # the fake device runs no flow: each side is a bundle of a run that broke before its first state, and the diff says so
        result = self.preview(FL_BASE_APP=str(apps[0]), FL_HEAD_APP=str(apps[1]))
        self.assertEqual(result.returncode, 0, result.stderr)
        flow = (self.root / 'preview-work/smoke-base.yaml').read_text()
        self.assertIn('appId: com.example.app', flow)
        self.assertIn('- takeScreenshot: launch', flow)
        log = (self.root / 'log').read_text()
        self.assertIn('app add %s --name preview-base --no-warm' % apps[0], log)
        self.assertRegex(log, r'\[pv-[0-9a-f]{10}\] up preview-head')
        # a broken run goes once more, and the page says so
        self.assertEqual(len(re.findall(r'\] up preview-base --status-bar-941\n', log)), 2)
        self.assertIn('the base flow broke on its first run', result.stdout)
        self.assertIn('was run once more', (Path(self.outputs()['page']) / 'summary.md').read_text())
        self.assertIn('"tries_head_s": 2', (self.root / 'preview/timings.json').read_text())
        out = self.outputs()
        self.assertEqual(out['verdict'], 'broken')
        for f in ('index.html', 'diff.json', 'summary.md'):
            self.assertTrue((Path(out['page']) / f).is_file(), f)
        self.assertIn('<h1>--My &lt;head&gt; App</h1>', (Path(out['page']) / 'index.html').read_text())   # the app's own name, not ours for it
        self.assertTrue((Path(out['bundles']) / 'head/bundle.json').is_file())
        self.assertIn('"preview_s"', (self.root / 'preview/timings.json').read_text())

    def native_apps(self):
        import plistlib
        apps = {}
        for side in ('base', 'head'):
            app = self.root / side / 'A.app'
            app.mkdir(parents=True)
            with open(app / 'Info.plist', 'wb') as f:
                plistlib.dump({'CFBundleIdentifier': 'com.example.app'}, f)
            apps['FL_%s_APP' % side.upper()] = str(app)
        return apps

    TYPES = json.dumps({'types': [{'id': 'iphone-17', 'name': 'iPhone 17', 'covers': ['iPhone 17 Pro']}, {'id': 'ipad-a16', 'name': 'iPad (A16)'},
                                  {'id': 'iphone-duo', 'name': 'iPhone Duo (open)', 'requires_runtime': '27.1'}]})

    def test_preview_runs_each_side_on_each_device_and_shows_them_on_one_page(self) -> None:
        python = self.bin / 'python3'
        python.write_text('#!/bin/bash\n[[ "$*" != *preview/diff.py* ]] || echo "compare $*" >> "$FAKE_LOG"\nexec %s "$@"\n' % sys.executable)
        python.chmod(0o755)
        result = self.preview(**self.native_apps(), FL_DEVICE_TYPES=' iphone-17,\niPad (A16)\n', FL_BEFORE_FLOW='echo "before $FL_SIDE $FL_DEVICE_TYPE" >> "$FAKE_LOG"',
                              FAKE_CACHE_READY='true', FAKE_TYPES=self.TYPES)
        self.assertEqual(result.returncode, 0, result.stderr)
        log = (self.root / 'log').read_text()
        self.assertEqual(log.count('app add '), 2)   # each side's app is made once
        ups = re.findall(r'\[(pv-[0-9a-f]{10}(?:-1)?)\] up (preview-\w+) --status-bar-941 --device-type (.*)', log)
        one, two = ups[0][0], ups[0][0] + '-1'       # a device of its own for each type: no data of an iPhone on the iPad
        self.assertEqual(ups, [(d, 'preview-' + s, t) for s in ('base', 'head') for d, t in ((one, 'iphone-17'), (two, 'iPad (A16)')) for _ in range(2)])
        self.assertEqual(re.findall('before (.*)', log)[:4], ['base iphone-17'] * 2 + ['base iPad (A16)'] * 2)
        out = self.outputs()
        self.assertEqual(sorted(p.name for p in Path(out['bundles']).iterdir()), ['base-ipad-a16', 'base-iphone-17', 'head-ipad-a16', 'head-iphone-17'])
        self.assertEqual(len(json.loads((Path(out['page']) / 'diff.json').read_text())['devices']), 2)
        self.assertEqual(re.findall(r'--(base|head) \S*/bundles/(\S+)', re.findall('compare (.*)', log)[0]),   # pairs, in the order the job named the devices
                         [(s, s + '-' + d) for s in ('base', 'head') for d in ('iphone-17', 'ipad-a16')])
        self.assertEqual(out['verdict'], 'broken')
        summary = (Path(out['page']) / 'summary.md').read_text()
        self.assertIn('on 2 devices', summary)
        self.assertEqual(re.findall(r'\| (Head: .*) \| [0-9.]+ \|', summary),   # in the order the job named them
                         ['Head: %s, %s' % (what, d) for d in ('iphone-17', 'ipad-a16') for what in ('up', 'flow')])
        self.assertIn('the base flow broke on its first run on iPad (A16)', result.stdout)
        self.assertEqual(len(json.loads((self.root / 'preview/timings.json').read_text())), len(re.findall('"[a-z_0-9-]+_s":', (self.root / 'preview/timings.json').read_text())))

    def test_preview_on_one_named_device_is_the_page_for_one(self) -> None:
        result = self.preview(**self.native_apps(), FL_DEVICE_TYPES='ipad-a16', FAKE_CACHE_READY='true', FAKE_TYPES='not json')   # an old kit: `up` says it
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertRegex((self.root / 'log').read_text(), r'\[pv-[0-9a-f]{10}\] up preview-base --status-bar-941 --device-type ipad-a16\n')
        self.assertEqual(sorted(p.name for p in Path(self.outputs()['bundles']).iterdir()), ['base', 'head'])
        self.assertNotIn('devices', json.loads((Path(self.outputs()['page']) / 'diff.json').read_text()))

    def test_preview_says_a_wrong_device_before_it_starts_anything(self) -> None:
        apps = self.native_apps()
        for given, said in (('iphone-17, iphone 17', 'names iphone 17 twice'), ('ipad;reboot', 'takes device types'), ('--dev', 'takes device types'),
                            ('iphone-17,ipad-mini', 'this kit has no device ipad-mini. It has: iphone-17, ipad-a16')):
            with self.subTest(given):
                (self.root / 'log').write_text('')
                result = self.preview(**apps, FL_DEVICE_TYPES=given, FAKE_TYPES=self.TYPES)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(said, result.stderr)
                self.assertNotIn(' up ', (self.root / 'log').read_text())
        for given in ('iPhone 17 Pro', 'IPAD_A16'):
            self.assertEqual(self.preview(**apps, FL_DEVICE_TYPES=given, FAKE_TYPES=self.TYPES, FAKE_CACHE_READY='true').returncode, 0, given)

    def test_preview_carries_the_apps_localhost_to_this_runners_server(self):
        import http.server
        import threading

        class Ping(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'pong ' + self.path.encode())

            def log_message(self, *args):
                pass
        server = http.server.HTTPServer(('127.0.0.1', 0), Ping)
        self.addCleanup(server.server_close)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        port = server.server_address[1]
        result = self.preview(**self.native_apps(), FL_FORWARD=' %d,\n' % port)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.root / 'log.forward').read_text(), 'pong /ping\n' * 4)
        log = (self.root / 'log').read_text()
        # one forward per run of a flow (each side ran twice here), on the preview's own device, and none is left behind
        self.assertEqual(len(re.findall(r'--device pv-[0-9a-f]{10} _forward-agent --id preview-%d --port %d --localhost' % (port, port), log)), 4)
        self.assertNotIn(str(self.root), subprocess.run(['pgrep', '-af', 'forward.py'], text=True, capture_output=True).stdout)

    def test_a_forward_that_ends_during_a_flow_is_said_on_the_page(self):
        flow = self.bin / 'frostline'
        flow.write_text(flow.read_text().replace('"test xctest"|"test flow")', '"test xctest"|"test flow")\n    sleep 1', 1))
        result = self.preview(**self.native_apps(), FL_FORWARD='3000', FAKE_SESSION_ENDS='1')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("::warning::the app lost this runner's servers during the head flow: the forward ended: port 3000: session-changed",
                      result.stdout)
        self.assertIn('servers during the base flow', (Path(self.outputs()['page']) / 'summary.md').read_text())

    def forward_to(self, server, **env):
        """forward.py for one listening socket, as the preview starts it"""
        process = subprocess.Popen(
            [sys.executable, '-I', str(ROOT / 'canon/ci/action/forward.py'), '--device', 'pv', '--ready', str(self.root / 'ready'),
             str(server.getsockname()[1])], env=self.env(**env), stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL)
        self.addCleanup(process.wait)
        self.addCleanup(process.terminate)
        return process

    def test_the_server_sees_the_app_hang_up(self):
        import socket
        with socket.create_server(('127.0.0.1', 0)) as server:
            server.settimeout(20)
            self.forward_to(server, FAKE_APP_HANGS_UP='1')
            held, _ = server.accept()
            with held:
                held.settimeout(5)   # a long poll: the server sends nothing, and waits for the app
                got = b''
                while data := held.recv(1000):
                    got += data
        self.assertEqual(got, b'GET /ping HTTP/1.0\r\n\r\n')

    def test_a_finished_connection_is_closed(self):
        import socket
        import time
        with socket.create_server(('127.0.0.1', 0)) as server:
            server.settimeout(20)
            process = self.forward_to(server)
            held, _ = server.accept()
            with held:
                held.settimeout(5)
                held.recv(1000)
                held.sendall(b'pong')
            deadline = time.monotonic() + 5

            def sockets():   # the agent's frames travel on pipes: a socket here is a connection to the server
                return [f.name for f in Path('/proc/%d/fd' % process.pid).iterdir() if os.path.islink(f) and os.readlink(f).startswith('socket:')]
            while sockets() and time.monotonic() < deadline:
                time.sleep(0.05)
            self.assertEqual(sockets(), [])

    def test_a_refused_second_launch_starts_no_forward_and_leaves_none(self):
        result = self.preview(**self.native_apps(), FL_FORWARD='3000', FAKE_CACHE_READY='true', FAKE_SECOND_UP_FULL='1')
        self.assertEqual(result.returncode, 0, result.stderr)
        log = (self.root / 'log').read_text()
        self.assertEqual((len(re.findall(r'\] up preview-', log)), log.count('_forward-agent')), (4, 2))   # one per launch that worked
        self.assertNotIn(str(self.root), subprocess.run(['pgrep', '-af', 'forward.py'], text=True, capture_output=True).stdout)

    def test_a_kit_that_cannot_map_localhost_forwards_the_devices_address(self):
        import time
        ready = self.root / 'ready'
        process = subprocess.Popen(
            [sys.executable, '-I', str(ROOT / 'canon/ci/action/forward.py'), '--device', 'pv', '--ready', str(ready), '3000'],
            env=self.env(FAKE_FORWARD_DIES='1'), stdout=subprocess.PIPE, text=True)
        self.addCleanup(process.kill)
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline and not ready.exists():
            time.sleep(0.05)
        answer = json.loads(ready.read_text())
        self.assertEqual((answer['ok'], answer['address'], answer['localhost']), (True, '127.150.2.3', False))
        self.assertIsNone(process.poll())
        process.terminate()
        process.communicate(timeout=20)
        self.assertEqual(process.returncode, 0)
        self.assertRegex((self.root / 'log').read_text().splitlines()[-1], r'--id preview-3000 --port 3000$')

    def test_preview_stops_when_the_app_cannot_reach_the_server(self):
        apps = self.native_apps()
        result = self.preview(**apps, FL_FORWARD='3000', FAKE_FORWARD_REFUSED='this box has no nftables')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('cannot reach this runner', result.stderr)
        self.assertIn('this box has no nftables', result.stderr)
        for bad in ('0', '70000', '3000;id', 'localhost:3000'):
            with self.subTest(bad=bad):
                result = self.preview(**apps, FL_FORWARD=bad)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn('forward takes port numbers', result.stderr)

    def test_preview_resets_the_backend_before_each_run_of_a_flow(self):
        apps = self.native_apps()
        result = self.preview(**apps, FL_BEFORE_FLOW='echo "before $FL_SIDE" >> "$FAKE_LOG"')
        self.assertEqual(result.returncode, 0, result.stderr)
        order = re.findall(r'before \w+|(?<=\] )up preview-\w+', (self.root / 'log').read_text())
        self.assertEqual(order, ['before base', 'up preview-base'] * 2 + ['before head', 'up preview-head'] * 2)
        result = self.preview(**apps, FL_BEFORE_FLOW='false; true')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('before-flow failed before the base flow', result.stderr)

    def test_preview_does_the_runners_one_time_work_before_the_apps_first_launch(self):
        apps = self.native_apps()

        def calls():
            text = (self.root / 'log').read_text()
            (self.root / 'log').unlink()
            return re.findall(r'up (?:settings|preview-\w+)|wait --for cache-ready', text)
        result = self.preview(**apps)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(calls(), ['up settings', 'wait --for cache-ready'] + ['up preview-base'] * 2 + ['up preview-head'] * 2)
        self.assertRegex(result.stdout, r'::warning::the base flow broke on its first run \(step ')
        self.assertIn('"warm_s"', (self.root / 'preview/timings.json').read_text())
        # a runner with the cache ready does none of it; a second launch that is refused keeps the first run's page
        result = self.preview(**apps, FAKE_CACHE_READY='true', FAKE_SECOND_UP_FULL='1')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(calls(), ['up preview-base'] * 2 + ['up preview-head'] * 2)
        self.assertIn('did not start a second time', (Path(self.outputs()['page']) / 'summary.md').read_text())
        result = self.preview(**apps, FAKE_CACHE_READY='true', FAKE_UP_FULL='1')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('the box is full', result.stderr)

    def summarize(self, **updates):
        """summary.sh as the action's always() step runs it; the job summary file's text"""
        summary = self.root / 'step-summary'
        summary.write_text('')
        result = subprocess.run(['bash', str(ROOT / SUMMARY)], env=self.env(GITHUB_STEP_SUMMARY=str(summary), **updates),
                                text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        return summary.read_bytes().decode()

    def test_the_summary_step_always_runs_last_before_the_failure(self):
        text = (ROOT / 'action.yml').read_text()
        step = text[text.index('- name: Write the job summary'):text.index('- name: Fail on a failed test')]
        self.assertIn('if: always()', step)
        self.assertIn(f'bash "$GITHUB_ACTION_PATH/{SUMMARY}"', step)
        for ref in ('steps.pre.outcome', 'steps.install.outcome', 'steps.rn.outcome', 'steps.run.outcome'):
            self.assertIn(ref, step)
        self.assertIn('id: install', text)
        self.assertEqual(text.count('FL_ERRORS: ${{ runner.temp }}/frostline-results/error.txt'), 5)   # every script step
        self.assertLess(text.index('- name: Comment on the pull request'), text.index('- name: Write the job summary'))
        self.assertNotIn('GITHUB_STEP_SUMMARY', (ROOT / RUN).read_text())   # one writer: summary.sh

    def test_the_tests_summary_with_its_links(self):
        xct = self.run_tests(FL_XCT_PRODUCTS=str(self.root), FAKE_JUNIT=PASS2, FL_RECORD_SECONDS='0', GITHUB_STEP_SUMMARY=str(self.root / 'x'))
        self.assertEqual(xct.returncode, 0, xct.stderr)
        self.assertFalse((self.root / 'x').exists())   # run.sh leaves the job summary to summary.sh
        text = self.summarize(FL_OUTCOME_PRE='success', FL_OUTCOME_INSTALL='success', FL_OUTCOME_RN='skipped',
                              FL_OUTCOME_RUN='success', FL_RESULTS_URL='https://example.test/r', FL_RECORDED='login.yaml',
                              FL_RECORDING_URL='https://example.test/v')
        self.assertTrue(text.startswith('### ✅ iOS tests passed'), text)
        self.assertIn('| XCTest | passed | 2 / 2 |', text)
        self.assertIn('\n[▶ Recording of login\\.yaml](https://example.test/v) · [Results](https://example.test/r)\n', text)

    def test_a_failed_install_still_writes_a_summary(self):
        text = self.summarize(FL_OUTCOME_PRE='success', FL_OUTCOME_INSTALL='failure', FL_OUTCOME_RN='skipped', FL_OUTCOME_RUN='skipped')
        self.assertIn('### ❌ iOS tests did not run', text)
        self.assertIn('- **Install Frostline** failed: its log says why', text)
        self.assertNotIn('Run the tests', text)
        self.assertIn('**Run the tests** was cancelled', self.summarize(FL_OUTCOME_RUN='cancelled'))

    def test_a_refusal_of_run_reaches_the_summary(self):
        self.assertNotEqual(self.run_tests(FL_XCT_PRODUCTS='p', FL_DEVICES='9').returncode, 0)
        text = self.summarize(FL_OUTCOME_RUN='failure')
        self.assertIn('- **Run the tests** failed', text)
        self.assertIn('> devices must be 1 to 8\\.', text)

    def test_a_refusal_of_install_or_the_rn_push_reaches_the_summary(self):
        self.assertNotEqual(self.install(GH_TOKEN='').returncode, 0)
        self.assertIn('> The token input is empty\\.', self.summarize(FL_OUTCOME_PRE='success', FL_OUTCOME_INSTALL='failure'))
        (self.root / 'results/error.txt').unlink()
        self.assertNotEqual(self.rn_push(FL_RN_OUT='rel').returncode, 0)
        text = self.summarize(FL_OUTCOME_RN='failure')
        self.assertIn('- **Put the JavaScript into the React Native build** failed', text)
        self.assertIn('> FL\\_RN\\_OUT must be an absolute path\\.', text)

    def test_a_relative_errors_path_keeps_no_refusal_and_writes_nowhere(self):
        result = subprocess.run(['bash', str(ROOT / RUN)], env=self.env(FL_XCT_PRODUCTS='p', FL_DEVICES='9', FL_ERRORS='rel'),
                                cwd=self.root, text=True, capture_output=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse((self.root / 'rel').exists())
        text = self.summarize(FL_ERRORS='rel', FL_OUTCOME_RUN='failure')
        self.assertIn('- **Run the tests** failed', text)
        self.assertNotIn('>', text)
        self.assertEqual(self.summarize(FL_OUT='rel', FL_OUTCOME_RUN='failure'), '')

    def test_no_summary_when_nothing_ran_or_no_summary_file(self):
        self.assertEqual(self.summarize(FL_OUTCOME_PRE='success', FL_OUTCOME_INSTALL='success', FL_OUTCOME_RUN='skipped'), '')
        result = subprocess.run(['bash', str(ROOT / SUMMARY)], env=self.env(FL_OUTCOME_RUN='failure'), text=True, capture_output=True)
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, '', ''))

    def test_a_summary_over_one_mib_is_cut_at_a_line(self):
        (self.root / 'results').mkdir()
        row = '| Flow `é—ü` | failed | 0 / 1 |\n'   # multi-byte, so a byte cut could split a character
        (self.root / 'results/summary.md').write_text('### ❌ iOS tests failed\n' + row * (2 * 1024 * 1024 // len(row.encode())))
        out = (self.root / 'step-summary')
        text = self.summarize(FL_RESULTS_URL='https://example.test/r')
        self.assertLessEqual(len(out.read_bytes()), 1024 * 1024)
        self.assertTrue(text.endswith('\n\n_The summary was cut here: GitHub keeps at most 1 MiB. The results artifact has all of it._\n'))
        kept = text.split('\n_The summary was cut')[0]
        self.assertTrue(kept.endswith(row), kept[-80:])


    # what a fork's pull request controls (flow and test names, the app's name and paths in a refusal) shows as
    # typed: no code span closed, no link, no HTML tag, no mention, no new line or table cell
    HOSTILE = 'x`](https:\\/\\/evil.example) [`|cell @octocat'

    def assert_inert(self, text):
        for raw in ('`](', '](https:\\/', '<b>', '</b>', '@octocat', '\nnext'):
            self.assertNotIn(raw, text)
        self.assertNotRegex(text, r'(?<!\\)\|cell')   # no new table cell
        self.assertIn('@&#8203;octocat', text)

    def test_untrusted_names_and_refusals_show_as_typed(self):
        (self.root / 'results').mkdir()
        (self.root / 'results/error.txt').write_text('frostline up ' + self.HOSTILE + ' failed: <b>bold</b>\nnext line\n')
        text = self.summarize(FL_OUTCOME_RUN='failure', FL_RECORDED=self.HOSTILE, FL_RECORDING_URL='https://example.test/v')
        self.assert_inert(text)
        quoted = [line for line in text.splitlines() if line.startswith('> ')]
        self.assertEqual(len(quoted), 2, text)
        self.assertIn('[▶ Recording of x\\`\\]\\(https', text)
        self.assertTrue(text.rstrip().endswith('](https://example.test/v)'), text)
        # a failed test's name in the tests' own summary
        bad = FAIL1.replace('login shows home', self.HOSTILE)
        self.assertEqual(self.run_tests(FL_XCT_PRODUCTS=str(self.root), FAKE_JUNIT=bad, FL_RECORD_SECONDS='0').returncode, 0)
        self.assert_inert(self.summarize(FL_OUTCOME_RUN='success'))

    def test_a_link_is_kept_only_to_a_plain_https_address(self):
        # the scheme alone drops each of the first five
        for url in ('javascript:alert%281%29', 'data:text/html,x', '//evil.example/x', 'HTTPS://example.test/r', 'http://example.test/r',
                    'javascript:alert(1)', 'https://example.test/a)b', 'https://example.test/a b'):
            with self.subTest(url=url):
                self.assertNotIn('Results', self.summarize(FL_OUTCOME_RUN='failure', FL_RESULTS_URL=url))

    # names a flow file can really have (no /), with HTML entities standing in for what it cannot
    FILE_NAMES = ('x`](https:&#47;&#47;evil.example) @octocat [`.yaml',
                  'x&#96;](https&#58;&#47;&#47;evil.example) &#64;octocat [&#96;.yaml')

    def comment(self, summary='### ✅ iOS tests passed\n', **updates):
        """the PR comment step's github-script, run by node with a stand-in context and github; the comment's body"""
        node = shutil.which('node')
        self.assertTrue(node, 'node is needed to run the comment step')
        text = (ROOT / 'action.yml').read_text()
        step = text[text.index('- name: Comment on the pull request'):text.index('- name: Write the job summary')]
        lines = step[step.index('script: |') + len('script: |'):].splitlines()[1:]
        (self.root / 'comment.js').write_text('\n'.join(line[10:] for line in lines) + '\n')
        (self.root / 'harness.js').write_text("""
const fs = require('fs');
const context = { serverUrl: 'https://github.example', repo: { owner: 'o', repo: 'r' }, runId: 7, payload: { pull_request: { number: 3 } } };
let posted = null;
const issues = { listComments() {}, createComment: async (a) => { posted = a.body; }, updateComment: async (a) => { posted = a.body; } };
const github = { paginate: async () => [], rest: { issues } };
const AsyncFunction = (async () => {}).constructor;
new AsyncFunction('require', 'context', 'github', fs.readFileSync(process.argv[2], 'utf8'))(require, context, github)
  .then(() => process.stdout.write(posted));
""")
        (self.root / 'summary.md').write_text(summary)
        env = dict(PATH=os.environ.get('PATH', ''), FL_SUMMARY=str(self.root / 'summary.md'), FL_JOB='ios', GITHUB_RUN_ATTEMPT='1', **updates)
        result = subprocess.run([node, str(self.root / 'harness.js'), str(self.root / 'comment.js')], env=env, text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def md_text_js(self, value):
        """the comment step's mdText, run by node"""
        text = (ROOT / 'action.yml').read_text()
        line = next(line.strip() for line in text.splitlines() if line.strip().startswith('const mdText = '))
        result = subprocess.run([shutil.which('node') or 'node', '-e', line + '; process.stdout.write(mdText(process.argv[1]))', value],
                                text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def md_text_sh(self, value):
        result = subprocess.run(['bash', '-c', f'. "{ROOT / "canon/ci/action/md.sh"}"; md_text "$1"', 'md', value], text=True, capture_output=True,
                                env=dict(PATH=os.environ.get('PATH', '')))
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def test_the_pr_comment_shows_the_recorded_name_as_typed(self):
        for name in self.FILE_NAMES + (self.HOSTILE,):
            with self.subTest(name=name):
                body = self.comment(FL_RECORDED=name, FL_RECORDING_URL='https://example.test/v')
                links = body.rstrip('\n').splitlines()[-1]
                self.assertEqual(links.count(']('), 2, links)   # the recording and the run, nothing else
                self.assertTrue(links.startswith('[▶ Recording of x'), links)
                self.assertIn('](https://example.test/v) · [Run](https://github.example/o/r/actions/runs/7)', links)
                label = links[len('[▶ Recording of '):links.index('](https://example.test/v)')]
                bare = re.sub(r'\\[!-/:-?\[-`{-~]', '', re.sub('@?&#8203;', '', label))   # every mark escaped, every @ broken
                self.assertIsNone(re.search(r'[!-/:-@\[-`{-~]', bare), label)
                self.assertNotIn('@octocat', links)
        self.assertTrue(self.comment(FL_RECORDING_URL='https://example.test/v').rstrip().splitlines()[-1].startswith('[▶ Recording](https://example.test/v)'))

    def test_a_long_summary_is_cut_to_fit_a_comment(self):
        short = self.comment(FL_RECORDING_URL='https://example.test/v')
        self.assertIn('### ✅ iOS tests passed\n\n[▶ Recording](https://example.test/v)', short)
        self.assertFalse('truncated' in short, short)
        row = '| login shows home ✅ | 1.2 s | ' + 'x' * 80 + ' |\n'
        for size in (60000, 70000, 200000, 2 * 1024 * 1024):
            with self.subTest(size=size):
                body = self.comment(summary='### ❌ iOS tests failed\n' + row * (size // len(row)), FL_RECORDING_URL='https://example.test/v')
                self.assertLessEqual(len(body), 65001)
                lines = body.rstrip('\n').splitlines()
                self.assertTrue(lines[-1].startswith('[▶ Recording](https://example.test/v) · [Run]('), lines[-1])
                if size > 65000:
                    self.assertEqual(lines[-3], '_Summary truncated: see the job summary for the rest._')
                    self.assertEqual(lines[-4], '')   # its own paragraph, not part of the last row
                    self.assertTrue(lines[-5].endswith(' |'), lines[-5][-40:])   # cut at a whole row
                else:
                    self.assertFalse('truncated' in body, len(body))
        one_line = self.comment(summary='y' * 100000)   # no line to cut at: only the note is left
        self.assertLessEqual(len(one_line), 65001)
        self.assertIn('_Summary truncated', one_line)
        # a short line, then one that crosses the room: the cut is at the last line break before the room, not the first after
        crossing = self.comment(summary='### ❌ iOS tests failed\n' + 'z' * 70000 + '\nlast\n')
        self.assertLessEqual(len(crossing), 65001)
        self.assertNotIn('z', crossing)
        self.assertIn('### ❌ iOS tests failed\n\n_Summary truncated', crossing)

    def test_the_comment_escapes_as_the_summary_does(self):
        for value in self.FILE_NAMES + (self.HOSTILE, 'a\nb\rc\td', '<b>&amp;</b> *x* _y_ ~z~ #1 | ! " $ % \' + , - . / : ; = ? \\ ^ { }', 'plain name', 'gh-1 GH-2 GH-x #3 \\#4 $5 $$x$$ \\$6 a@b#7'):
            with self.subTest(value=value):
                self.assertEqual(self.md_text_js(value), self.md_text_sh(value))

    # a line break or tab in a name folds to a space
    def test_md_text_folds_line_breaks_and_tabs(self):
        self.assertEqual(self.md_text_sh('a\nb\r\nc\td'), 'a b  c d')
        self.assertEqual(self.md_text_sh('# x\n| y'), '\\#&#8203; x \\| y')

    # MEASURED 2026-12-23 with GitHub's own renderer: a backslash or an entity stops none of these, a zero-width space all
    def test_words_that_github_reads_through_a_backslash_are_broken(self):
        for typed, shown in (('iPhone 17 #2', 'iPhone 17 \\#&#8203;2'), ('o/r#1', 'o\\/r\\#&#8203;1'), ('GH-1, gh-22', 'GH\\-&#8203;1\\, gh\\-&#8203;22'),
                             ('from $5 to $6', 'from &#8203;\\$&#8203;5 to &#8203;\\$&#8203;6'), ('\\$x$', '\\\\&#8203;\\$&#8203;x&#8203;\\$&#8203;'),
                             ('GH-x', 'GH\\-x')):
            with self.subTest(typed):
                self.assertEqual(self.md_text_sh(typed), shown)

    # a second use of the action in one job never shows the first one's summary or refusal
    def test_preflight_clears_the_last_summary_and_refusal(self):
        (self.root / 'results').mkdir()
        (self.root / 'results/summary.md').write_text('### ✅ iOS tests passed\n')
        (self.root / 'results/error.txt').write_text('an old refusal\n')
        result = self.install('preflight', FL_INSTALL='false')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse((self.root / 'results/summary.md').exists())
        self.assertFalse((self.root / 'results/error.txt').exists())
        text = self.summarize(FL_OUTCOME_PRE='success', FL_OUTCOME_INSTALL='failure')
        self.assertIn('### ❌ iOS tests did not run', text)
        self.assertNotIn('passed', text)
        self.assertNotIn('an old refusal', text)

    # a summary that cannot be written, or no temporary file, never fails the job
    def test_the_summary_never_fails_the_job(self):
        (self.root / 'results').mkdir()
        (self.root / 'results/summary.md').write_text('### ✅ iOS tests passed\n')
        for name, env in {
            'summary in a missing folder': dict(GITHUB_STEP_SUMMARY=str(self.root / 'missing/summary')),
            'summary is a folder': dict(GITHUB_STEP_SUMMARY=str(self.root / 'results')),
            'no temporary folder': dict(GITHUB_STEP_SUMMARY=str(self.root / 'step-summary'), TMPDIR=str(self.root / 'missing')),
        }.items():
            with self.subTest(name):
                result = subprocess.run(['bash', str(ROOT / SUMMARY)], env=self.env(FL_OUTCOME_RUN='success', **env), text=True,
                                        capture_output=True)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn('::warning::', result.stderr)
        # an unreadable summary.md: its read fails, and the step still ends 0 (under `set -e` it would end 1: M9)
        (self.root / 'results/summary.md').chmod(0)
        self.addCleanup((self.root / 'results/summary.md').chmod, 0o644)
        self.assertEqual(self.summarize(FL_OUTCOME_RUN='success', FL_RESULTS_URL='https://example.test/r').strip(),
                         '[Results](https://example.test/r)')

    # a linked or non-regular summary.md or error.txt is neither read nor written through; at most 4 KiB of
    # error.txt is quoted
    def test_links_and_odd_files_are_not_followed(self):
        secret = self.root / 'secret'
        secret.write_text('a secret line\n')
        results = self.root / 'results'
        results.mkdir()
        (results / 'error.txt').symlink_to(secret)
        (results / 'summary.md').symlink_to(secret)
        self.assertNotEqual(self.run_tests(FL_XCT_PRODUCTS='p', FL_DEVICES='9').returncode, 0)
        self.assertEqual(secret.read_text(), 'a secret line\n')   # fail() wrote nothing through the link
        text = self.summarize(FL_OUTCOME_RUN='failure')
        self.assertIn('- **Run the tests** failed', text)
        self.assertNotIn('secret', text)
        for f in ('error.txt', 'summary.md'):
            (results / f).unlink()
        (results / 'error.txt').mkdir()
        self.assertNotIn('>', self.summarize(FL_OUTCOME_RUN='failure'))
        (results / 'error.txt').rmdir()
        (results / 'error.txt').write_text('y' * 100 + '\n' + 'z' * 10000 + '\n')
        text = self.summarize(FL_OUTCOME_RUN='failure')
        quoted = ''.join(line[2:] for line in text.splitlines() if line.startswith('> '))
        self.assertEqual(quoted.count('y'), 100)
        self.assertEqual(quoted.count('z'), 4096 - 101)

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
