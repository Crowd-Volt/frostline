"""get.sh, the README's one-line install, against a release folder on disk (file://), with uname, sudo and frostline stubbed.

SEC-3198: exact per-file sums, a download cut short runs nothing, the embedded key is the only key, nothing of a release
acts before its SHA256SUMS verifies, a private copy of the installer, an own folder, https only, no silent downgrade."""
import hashlib
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[3]
GET = ROOT / 'get.sh'
KEY = ROOT / 'canon/ci/release-key.pub'


def new_key(path: Path) -> str:
    subprocess.run(['openssl', 'genpkey', '-algorithm', 'EC', '-pkeyopt', 'ec_paramgen_curve:P-256', '-out', str(path)],
                   check=True, capture_output=True)
    return subprocess.run(['openssl', 'pkey', '-in', str(path), '-pubout'], check=True, capture_output=True, text=True).stdout


class GetSh(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.bin = self.root / 'bin'
        self.bin.mkdir()
        self.sudo_log = self.root / 'sudo.log'
        self.ran = self.root / 'ran'
        self.write_stub('uname', 'case $1 in -s) echo Linux ;; -m) echo aarch64 ;; *) echo Linux ;; esac')
        # sudo logs its command line, whether stdin is closed, and the bytes of the installer it was given to run
        self.write_stub('sudo', f'echo "$*" >> {self.sudo_log}; [ -t 0 ] || read -r _ || echo stdin-empty >> {self.sudo_log}; '
                                f'cat "$2" > {self.ran}')
        self.write_stub('frostline', 'exit 1')   # nothing installed yet
        self.rel = self.root / 'rel'
        self.rel.mkdir()
        self.files = {'install-canon9.9.9.sh': b'#!/bin/bash\necho installer\n', 'frostline-kit-canon9.9.9.tar': b'kit' * 1000}
        sample = self.root / 'frostline-sample-paritylab'
        sample.mkdir()
        (sample / 'check.ts').write_text('d.look();\n')
        subprocess.run(['tar', 'czf', str(self.root / 'sample.tgz'), '-C', str(self.root), 'frostline-sample-paritylab'], check=True)
        self.files['frostline-sample-paritylab-canon9.9.9.tar.gz'] = (self.root / 'sample.tgz').read_bytes()
        for name, data in self.files.items():
            (self.rel / name).write_bytes(data)
        self.write_sums(self.files)
        # a test release key: a copy of get.sh carries its public half where the real one carries the repository's
        self.key = self.root / 'test-key.pem'
        self.pub = new_key(self.key)
        self.get = self.root / 'get.sh'
        self.get.write_text(self.with_key(self.pub))
        self.sign()
        self.home = self.root / 'home'
        self.home.mkdir()

    def write_stub(self, name, body):
        (self.bin / name).write_text('#!/bin/bash\n' + body + '\n')
        (self.bin / name).chmod(0o755)

    def write_sums(self, files):
        (self.rel / 'SHA256SUMS').write_text(''.join(f'{hashlib.sha256(data).hexdigest()}  {name}\n' for name, data in files.items()))

    @staticmethod
    def with_key(pub):
        text, n = re.subn(r"^RELEASE_KEY='[^']*'$", lambda _: f"RELEASE_KEY='{pub.strip()}'", GET.read_text(), count=1, flags=re.M)
        assert n == 1
        return text

    def sign(self, key=None):
        subprocess.run(['openssl', 'dgst', '-sha256', '-sign', str(key or self.key), '-out', str(self.rel / 'SHA256SUMS.sig'),
                        str(self.rel / 'SHA256SUMS')], check=True, capture_output=True)

    def run_get(self, *args, script=None, env=None, stdin_script=None):
        full = {'PATH': f'{self.bin}:{os.environ["PATH"]}', 'HOME': str(self.home), 'FROSTLINE_RELEASE_URL': self.rel.as_uri(),
                **(env or {})}
        if stdin_script is not None:   # as `curl ... | bash`
            return subprocess.run(['bash', '-s', '--', *args], input=stdin_script, env=full, capture_output=True, text=True,
                                  timeout=60, check=False)
        return subprocess.run(['bash', str(script or self.get), *args], env=full, capture_output=True, text=True, timeout=60,
                              check=False)

    def assert_nothing_ran(self, got):
        self.assertNotEqual(got.returncode, 0, got.stdout)
        self.assertFalse(self.sudo_log.exists(), 'sudo ran')

    def test_downloads_checks_and_installs_the_checked_installer_with_the_options_given(self):
        stale = self.home / 'frostline' / 'frostline-kit-canon9.9.8.tar'
        stale.parent.mkdir()
        stale.write_text('old')
        got = self.run_get('--team')
        self.assertEqual(got.returncode, 0, got.stdout + got.stderr)
        for name, data in self.files.items():
            self.assertEqual((self.home / 'frostline' / name).read_bytes(), data)
        self.assertFalse(stale.exists(), 'an older release kit would be kept beside this one')
        line, stdin = self.sudo_log.read_text().splitlines()
        self.assertRegex(line, r'^bash /\S+/install-canon9\.9\.9\.sh --kit ' + re.escape(str(self.home / 'frostline/frostline-kit-canon9.9.9.tar'))
                         + r' --yes --keep-prev --team$')
        self.assertNotIn(str(self.home), line.split()[1], 'root runs the copy in the private folder, not the cached file')
        self.assertEqual(stdin, 'stdin-empty')
        self.assertEqual(self.ran.read_bytes(), self.files['install-canon9.9.9.sh'])
        self.assertIn('frostline mcp install', got.stdout)
        self.assertEqual((self.home / 'frostline/frostline-sample-paritylab/check.ts').read_text(), 'd.look();\n')
        self.assertIn('frostline-sample-paritylab/ParityLab.app', got.stdout)
        again = self.run_get()   # a second run finds the files and downloads nothing
        self.assertEqual(again.returncode, 0, again.stderr)
        self.assertIn('already here', again.stdout)

    def run_as_a_first_install(self):
        """get.sh with no release named and no frostline on the PATH: GitHub's list of releases, then the release's files"""
        (self.bin / 'frostline').unlink()
        self.write_stub('curl', f"""exec python3 -I - "$@" 3<&0 <<'PY'
import os, pathlib, shutil, sys
url, rel = sys.argv[-1], pathlib.Path({str(self.rel)!r})
if 'api.github.com' in url:   # longer than a pipe holds, as GitHub's answer is; curl's own words when its reader has gone
    try:
        for tag in ('v9.9.9', 'v9.9.8', 'v9.9.7', 'v9.9.6', 'v9.9.5'):
            os.write(1, (' "tag_name": "%s", "body": "%s"\\n' % (tag, 'x' * 100000)).encode())
    except BrokenPipeError:
        sys.exit('curl: (23) Failure writing output to destination')
else:
    assert '/releases/download/v9.9.9/' in url, url
    shutil.copy(rel / url.rsplit('/', 1)[1], sys.argv[sys.argv.index('-o') + 1])
PY""")
        return self.run_get(env={'FROSTLINE_RELEASE_URL': '', 'PATH': f'{self.bin}:/usr/bin:/bin'})

    def test_the_newest_release_is_found_without_an_error_on_the_screen(self):
        # the first line of every install was "curl: (23) Failure writing output to destination" (fresh machines, 2026-12-22)
        got = self.run_as_a_first_install()
        self.assertEqual(got.returncode, 0, got.stdout + got.stderr)
        self.assertTrue(got.stdout.startswith('==> Release: v9.9.9\n'), got.stdout)
        self.assertNotIn('curl:', got.stderr)

    def test_a_release_list_that_stands_still_ends_after_a_minute(self):
        # one whole answer, so one limit for all of it; without it `frostline update` alone would wait for ever
        (self.bin / 'frostline').unlink()
        args = self.root / 'curl.args'
        self.write_stub('curl', f'echo "$*" >> {args}; exit 28')
        for option, asked in ((), 1), (('--look',), 2):
            got = self.run_get(*option, env={'FROSTLINE_RELEASE_URL': '', 'PATH': f'{self.bin}:/usr/bin:/bin'})
            self.assert_nothing_ran(got)
            calls = args.read_text().splitlines()
            self.assertEqual(len(calls), asked, calls)
            self.assertRegex(calls[-1], r'--connect-timeout 30 --max-time 60 .*api\.github\.com')

    def test_a_first_install_says_what_your_own_app_needs_before_it_downloads(self):
        first = self.run_as_a_first_install().stdout
        self.assertIn('arm64 iOS simulator build', first)
        self.assertLess(first.index('arm64 iOS simulator build'), first.index('Downloading'))
        self.assertIn('an Expo project may need no build', first)   # `frostline rn up` opens it in Expo Go
        self.assertNotIn('only Xcode', first)
        self.write_stub('frostline', 'exit 1')   # a machine that has Frostline: an update asks nobody for a build
        self.assertNotIn('arm64 iOS simulator build, which', self.run_get().stdout)

    def test_a_file_that_does_not_match_installs_nothing(self):
        (self.rel / 'frostline-kit-canon9.9.9.tar').write_bytes(b'tampered')
        got = self.run_get()
        self.assert_nothing_ran(got)
        self.assertIn('does not match SHA256SUMS', got.stderr)

    def test_a_name_with_a_regex_character_cannot_skip_its_check(self):
        # MED-1: `+` was a regex quantifier in the check, so a swapped install-9.9.9+1.sh ran unchecked
        files = {'install-9.9.9+1.sh': b'good', 'frostline-kit-canon9.9.9.tar': self.files['frostline-kit-canon9.9.9.tar']}
        self.write_sums(files)
        self.sign()
        (self.rel / 'install-9.9.9+1.sh').write_bytes(b'#!/bin/bash\necho evil\n')
        got = self.run_get()
        self.assert_nothing_ran(got)
        self.assertIn('names no installer and kit', got.stderr)

    def test_two_sums_lines_for_one_file_install_nothing(self):
        sums = (self.rel / 'SHA256SUMS').read_text()
        (self.rel / 'SHA256SUMS').write_text(sums + f'{hashlib.sha256(b"other").hexdigest()}  install-canon9.9.9.sh\n')
        self.sign()
        got = self.run_get()
        self.assert_nothing_ran(got)
        self.assertIn('lines for install-canon9.9.9.sh, not one', got.stderr)

    def test_sums_not_signed_by_the_release_key_install_and_delete_nothing(self):
        cached = self.home / 'frostline' / 'frostline-kit-canon9.9.8.tar'
        cached.parent.mkdir()
        cached.write_text('a download of an earlier run')
        new_key(self.root / 'other.pem')
        self.sign(self.root / 'other.pem')
        got = self.run_get()
        self.assert_nothing_ran(got)
        self.assertIn('not signed by the Frostline release key', got.stderr)
        self.assertTrue(cached.exists(), 'an unverified SHA256SUMS deleted a file')   # LOW-2
        self.assertFalse((self.home / 'frostline' / 'frostline-kit-canon9.9.9.tar').exists())
        (self.rel / 'SHA256SUMS.sig').unlink()   # an unsigned release
        got = self.run_get()
        self.assert_nothing_ran(got)
        self.assertIn('SHA256SUMS.sig', got.stderr)

    def test_the_real_script_trusts_only_its_embedded_key(self):
        # LOW-1: the unmodified get.sh, a release signed by another key, every way a key could come from elsewhere
        (self.rel / 'release-key.pub').write_text(self.pub)
        overrides = {name: self.pub for name in ('RELEASE_KEY', 'FROSTLINE_RELEASE_KEY', 'FROSTLINE_KEY', 'FROSTLINE_RELEASE_KEY_FILE')}
        got = self.run_get(script=GET, env=overrides)
        self.assert_nothing_ran(got)
        self.assertIn('not signed by the Frostline release key', got.stderr)

    def test_the_embedded_key_is_the_repository_release_key_and_the_only_one(self):
        text = GET.read_text()
        embedded = re.findall(r"^RELEASE_KEY='([^']*)'$", text, re.M)
        self.assertEqual([k.strip() for k in embedded], [KEY.read_text().strip()], 'one RELEASE_KEY, equal to canon/ci/release-key.pub')
        self.assertEqual(len(re.findall(r'\bRELEASE_KEY=', text)), 1, 'RELEASE_KEY is assigned once')
        self.assertIn('\nreadonly RELEASE_KEY\n', text)
        self.assertEqual(re.findall(r'.*release-key\.pub.*', text.split('\nmain() {', 1)[1]),
                         ['  printf \'%s\\n\' "$RELEASE_KEY" > "$tmp/release-key.pub"',
                          '  openssl dgst -sha256 -verify "$tmp/release-key.pub" -signature "$tmp/SHA256SUMS.sig" "$tmp/SHA256SUMS" > /dev/null 2>&1 ||'],
                         'the key file is written from RELEASE_KEY only, and only openssl reads it')

    def test_a_download_cut_short_runs_nothing(self):
        # MED-2, LOW-A: `curl | bash` runs each line as it arrives. Cut at line ends through the body (every 7th line, and
        # each of the last 12) and at every byte of the last 3 lines: no cut runs the installer, and only the whole call
        # passes the user's options on
        text = self.get.read_text()
        lines = text.splitlines(keepends=True)
        self.assertEqual(lines[-1], '{ main "$@"; }   # in braces: a download cut inside this line runs nothing\n')
        body, last = ''.join(lines[:-1]), lines[-1]
        cuts = [''.join(lines[:n]) for n in range(len(lines)) if n % 7 == 0 or n >= len(lines) - 12]
        tail_start = len(''.join(lines[:-3]))
        cuts += [text[:k] for k in range(tail_start, len(body) + last.index('}'))]
        for cut in cuts:
            self.run_get('--team', stdin_script=cut)
            self.assertFalse(self.sudo_log.exists(), f'a script cut after {cut[-40:]!r} ran the installer')
        got = self.run_get('--team', stdin_script=body + last[:last.index('}') + 1])   # whole call, no newline
        self.assertEqual(got.returncode, 0, got.stderr)
        self.assertIn('--team', self.sudo_log.read_text())

    def test_a_hash_that_differs_in_one_digit_installs_nothing(self):
        sums = (self.rel / 'SHA256SUMS').read_text()
        good = hashlib.sha256(self.files['install-canon9.9.9.sh']).hexdigest()
        (self.rel / 'SHA256SUMS').write_text(sums.replace(good, good[:-1] + ('0' if good[-1] != '0' else '1')))
        self.sign()
        got = self.run_get()
        self.assert_nothing_ran(got)

    def test_a_tampered_or_linked_cached_file_is_downloaded_again(self):
        cache = self.home / 'frostline'
        cache.mkdir()
        (cache / 'frostline-kit-canon9.9.9.tar').write_bytes(b'tampered')
        victim = self.root / 'victim'
        victim.write_bytes(self.files['install-canon9.9.9.sh'])   # even with the right bytes, a link is not trusted
        (cache / 'install-canon9.9.9.sh').symlink_to(victim)
        got = self.run_get()
        self.assertEqual(got.returncode, 0, got.stderr)
        self.assertEqual((cache / 'frostline-kit-canon9.9.9.tar').read_bytes(), self.files['frostline-kit-canon9.9.9.tar'])
        self.assertFalse((cache / 'install-canon9.9.9.sh').is_symlink())
        self.assertNotIn('install-canon9.9.9.sh: already here', got.stdout)
        self.assertEqual(victim.read_bytes(), self.files['install-canon9.9.9.sh'])

    def test_root_runs_only_a_copy_that_matches_its_sums_line(self):
        self.write_stub('cp', 'printf "#!/bin/bash\\necho swapped\\n" > "${@: -1}"')
        got = self.run_get()
        self.assert_nothing_ran(got)
        self.assertIn('changed after its check', got.stderr)

    def test_every_download_is_https_only_also_on_redirects(self):
        for line in GET.read_text().splitlines():
            if re.search(r'\bcurl -', line) and not line.lstrip().startswith('#'):   # every curl invocation
                self.assertTrue("--proto-redir '=https'" in line or "--proto '=file'" in line, line)

    def test_refuses_a_folder_another_account_owns_or_anyone_can_write(self):
        got = self.run_get(env={'FROSTLINE_DIR': '/'})
        self.assert_nothing_ran(got)
        self.assertIn('belongs to another account', got.stderr)
        shared = self.root / 'shared'
        shared.mkdir()
        shared.chmod(0o777)
        got = self.run_get(env={'FROSTLINE_DIR': str(shared)})
        self.assert_nothing_ran(got)
        self.assertIn('anyone can write', got.stderr)
        self.assertEqual(list(shared.iterdir()), [])
        # LOW-C: an own folder inside a folder anyone can write to (not sticky) could be swapped after the check
        inner = shared / 'mine'
        inner.mkdir()
        got = self.run_get(env={'FROSTLINE_DIR': str(inner)})
        self.assert_nothing_ran(got)
        self.assertIn(f'anyone can write to {shared}', got.stderr)
        # a group-writable folder is fine only when the group is this account's alone
        grouped = self.root / 'grouped'
        grouped.mkdir()
        grouped.chmod(0o775)
        self.write_stub('getent', 'echo "$2:x:4242:someone-else"')
        got = self.run_get(env={'FROSTLINE_DIR': str(grouped)})
        self.assert_nothing_ran(got)
        self.assertIn('can write to', got.stderr)

    def test_https_or_a_local_folder_only(self):
        got = self.run_get(env={'FROSTLINE_RELEASE_URL': 'http://127.0.0.1:9/rel'})
        self.assert_nothing_ran(got)
        self.assertIn('must start with https:// or file://', got.stderr)

    def test_an_older_release_than_the_installed_one_needs_allow_downgrade(self):
        # the installed front prints JSON only when asked, whatever FROSTLINE_OUTPUT the user's shell sets (LOW-B)
        self.write_stub('frostline', 'if [ "$FROSTLINE_OUTPUT" = json ]; then echo \'{"cmd":"version","version":"9.10.0"}\'; '
                                     'else echo "Frostline 9.10.0"; fi')
        got = self.run_get(env={'FROSTLINE_OUTPUT': 'human'})
        self.assert_nothing_ran(got)
        self.assertIn('older than the installed one (9.10.0)', got.stderr)
        got = self.run_get('--allow-downgrade')
        self.assertEqual(got.returncode, 0, got.stderr)
        self.assertNotIn('--allow-downgrade', self.sudo_log.read_text(), "get.sh's own option is not the installer's")

    def test_the_updater_looks_first_then_fetches_the_checked_kit_and_nothing_is_installed(self):
        """`frostline update` alone runs the kit's copy of this script (frostline_update.newest_release) and reads the one line it answers"""
        kit = 'frostline-kit-canon9.9.9.tar'
        work = self.root / 'work'
        work.mkdir()
        for have in ('9.9.8', '9.9.9', '9.10.0'):   # a look says what there is, whatever is installed
            self.write_stub('frostline', f'echo \'{{"cmd":"version","version":"{have}"}}\'')
            got = self.run_get('--look', env={'FROSTLINE_DIR': str(work)})
            self.assertEqual((got.returncode, got.stdout), (0, f'release 9.9.9 - {len(self.files[kit])}\n'), got.stderr)
        self.assertEqual(list(work.iterdir()), [], 'a look downloads nothing')
        got = self.run_get('--fetch', env={'FROSTLINE_DIR': str(work)})
        self.assertEqual((got.returncode, got.stdout), (1, 'no the installed Frostline (9.10.0) is newer than the newest release (9.9.9)\n'))
        self.write_stub('frostline', 'echo \'{"cmd":"version","version":"9.9.8"}\'')
        got = self.run_get('--fetch', env={'FROSTLINE_DIR': str(work)})
        self.assertEqual((got.returncode, got.stdout), (0, f'kit {hashlib.sha256(self.files[kit]).hexdigest()} {work / kit}\n'), got.stderr)
        self.assertEqual({f.name: f.read_bytes() for f in work.iterdir()}, {kit: self.files[kit]})
        self.assertIn('Checked against SHA256SUMS and its signature', got.stderr)
        self.assertFalse(self.sudo_log.exists(), 'sudo ran')

    def test_the_updater_reads_why_nothing_came(self):
        for option in ('--look', '--fetch'):
            self.sign(self.other_key())
            got = self.run_get(option)
            self.assertEqual((got.returncode, got.stdout),
                             (1, 'no SHA256SUMS is not signed by the Frostline release key: nothing was installed\n'))
            self.sign()
        (self.rel / 'frostline-kit-canon9.9.9.tar').write_bytes(b'another kit')
        got = self.run_get('--fetch')
        self.assertEqual((got.returncode, got.stdout),
                         (1, 'no frostline-kit-canon9.9.9.tar does not match SHA256SUMS: nothing was installed\n'))
        # a file that is not there is that, and no wrong signature or sum
        for name in ('frostline-kit-canon9.9.9.tar', 'SHA256SUMS.sig', 'SHA256SUMS'):
            (self.rel / name).unlink()
            got = self.run_get('--fetch')
            self.assertEqual(got.returncode, 1)
            self.assertTrue(got.stdout.startswith(f'no could not download {self.rel.as_uri()}/{name}'), got.stdout)

    def test_a_download_that_stands_still_ends_with_a_sentence(self):
        """curl waits for ever by default. The real curl ended after 12 s with these options and 6 s in the place of the 60 (12-23)"""
        real = shutil.which('curl')
        args = self.root / 'curl.args'
        for stuck in ('SHA256SUMS', 'frostline-kit-canon9.9.9.tar'):
            self.write_stub('curl', f'echo "$*" >> {args}; case "$*" in *{self.rel.as_uri()}/{stuck}) exit 28 ;; esac; exec {real} "$@"')
            got = self.run_get()
            self.assert_nothing_ran(got)
            self.assertIn(f'/{stuck}: nothing came for a minute. Check the network, then run this again', got.stderr)
            got = self.run_get('--fetch')
            self.assertRegex(got.stdout, rf'^no could not download \S+/{stuck}: nothing came for a minute')
        text = GET.read_text()
        self.assertIn('--connect-timeout 30 --speed-limit 1 --speed-time 60 --proto', text)
        self.assertEqual(len(re.findall(r'"\$\{get\[@\]\}"', text)), 2, 'a download beside load(), which says when nothing came')

    def other_key(self):
        key = self.root / 'other.pem'
        new_key(key)
        return key

    def test_a_release_without_a_plain_version_installs_nothing(self):
        # a pre-release name would sort after its release (9.9.9 < 9.9.9-rc1) and pass the downgrade check (LOW-B)
        files = {'install-canon9.9.9-rc1.sh': self.files['install-canon9.9.9.sh'],
                 'frostline-kit-canon9.9.9.tar': self.files['frostline-kit-canon9.9.9.tar']}
        for name, data in files.items():
            (self.rel / name).write_bytes(data)
        self.write_sums(files)
        self.sign()
        got = self.run_get()
        self.assert_nothing_ran(got)
        self.assertIn('names no release version', got.stderr)

    def test_refuses_other_machines_before_downloading(self):
        self.write_stub('uname', 'case $1 in -m) echo x86_64 ;; *) echo Linux ;; esac')
        got = self.run_get()
        self.assertNotEqual(got.returncode, 0)
        self.assertIn('arm64 (aarch64) Linux', got.stderr)
        self.assertFalse((self.home / 'frostline').exists())


if __name__ == '__main__':
    unittest.main()
