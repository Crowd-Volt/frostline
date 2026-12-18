"""lab 3 v161: the installer and `frostline doctor` refuse a kernel without PROCMAP_QUERY, with the package that fixes it.
Releases are the ones measured: 6.8.0-1073-azure (no app ever drew, lab 3 v160 VM) and the lab kernel 7.0.0-1017-azure."""
import errno
import os
import re
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
import frostline_hostcheck as HC   # noqa: E402

INSTALL = HERE.parent / 'kit' / 'install.sh'


def refusing(code):
    def ioctl(fd, request, buf, mutate):
        raise OSError(code, os.strerror(code))
    return ioctl


# MEASURED 12-18: Debian was told an Ubuntu package, Ubuntu 22.04 one it had (its newest kernel is 6.8)
ADVICE_ROWS = (
    ('6.8.0-1073-azure', {'ID': 'ubuntu', 'VERSION_ID': '24.04'}, 'sudo apt-get install -y linux-azure && sudo reboot'),
    ('6.8.0-151-generic', {'ID': 'ubuntu', 'VERSION_ID': '24.04'}, 'sudo apt-get install -y linux-generic-hwe-24.04 && sudo reboot'),
    ('6.8.0-12-generic', {'ID': 'ubuntu', 'VERSION_ID': '26.04'}, 'sudo apt-get install -y linux-generic && sudo reboot'),
    ('6.8.0-1073-aws', {'ID': 'ubuntu', 'VERSION_ID': '22.04'}, 'upgrade to Ubuntu 24.04 or newer'),
    ('6.12.122+deb13-cloud-arm64', {'ID': 'debian', 'VERSION_ID': '13', 'VERSION_CODENAME': 'trixie'},
     'add trixie-backports to the apt sources, then sudo apt-get install -y -t trixie-backports linux-image-cloud-arm64'),
    ('6.1.0-30-arm64', {'ID': 'debian', 'VERSION_ID': '12'}, 'upgrade to Debian 13 or newer'),
    ('6.12.120-145.amzn2023.aarch64', {'ID': 'amzn', 'VERSION_ID': '2023'}, 'boot Linux 6.13 or newer'),
    ('6.8.0', {}, 'boot Linux 6.13 or newer'))


def run_block(name: str, after: str, env: dict[str, str], python: tuple[str, int] | None = None) -> subprocess.CompletedProcess[str]:
    """install.sh's lines between `# >>> NAME` and `# <<< NAME`, run in bash with only ENV (and ok/bad/warn printing
    STATUS|ROW|TEXT); PYTHON (stdout, exit status) is a stand-in python3 first on PATH"""
    text = INSTALL.read_text()
    block = text[text.index(f'# >>> {name}\n'):text.index(f'# <<< {name}\n')]
    with tempfile.TemporaryDirectory() as tmp:
        if python is not None:
            fake = Path(tmp) / 'python3'
            fake.write_text('#!/bin/sh\nprintf "%s\\n" "$FAKE_OUT"; exit "$FAKE_RC"\n')
            fake.chmod(0o755)
        script = ('ok() { printf "ok|%s|%s" "$1" "$2"; }; bad() { printf "bad|%s|%s" "$1" "$2"; }; '
                  'warn() { printf "warn|%s|%s" "$1" "$2"; }\n' + block + after)
        fake_env = {'FAKE_OUT': python[0], 'FAKE_RC': str(python[1])} if python else {}
        return subprocess.run(['/bin/bash', '-c', script], env={'PATH': f'{tmp}:/usr/bin:/bin', **fake_env, **env},
                              capture_output=True, text=True, check=True, timeout=30)


class ProcmapQueryCheck(unittest.TestCase):
    def test_a_6_8_kernel_is_refused_with_the_flavour_package(self):
        # v6.8 proc_pid_maps_operations has no unlocked_ioctl, so vfs_ioctl answers ENOTTY
        got = HC.procmap_query_check('6.8.0-1073-azure', ioctl=refusing(errno.ENOTTY))
        self.assertEqual(got['status'], 'fail')
        self.assertIn('6.8.0-1073-azure has no PROCMAP_QUERY ioctl (ENOTTY)', got['saw'])
        self.assertTrue(got['fix'].startswith('sudo apt-get install -y linux-azure && sudo reboot'), got['fix'])

    def test_kernel_advice_per_distribution(self) -> None:
        # MEASURED 12-18: Debian was told an Ubuntu package, Ubuntu 22.04 one it had (its newest kernel is 6.8)
        for release, osr, want in ADVICE_ROWS:
            with self.subTest(release=release, osr=osr):
                self.assertTrue(HC.kernel_upgrade(release, osr).startswith(want), HC.kernel_upgrade(release, osr))

    def test_installer_kernel_advice_matches_doctor(self) -> None:
        # SEC-3442 F3: install.sh's own block, run in bash, gives what doctor gives, for every row (and F5: no control character)
        # SEC-3442 delta FU-A: the last two rows print VERSION_ID and VERSION_CODENAME, so each of the three sanitisers is needed
        hostile = (('6.12.1-cloud-arm64', {'ID': 'debian', 'VERSION_ID': '13\x1b[2J', 'VERSION_CODENAME': 'tri\x07xie'}, ''),
                   ('6.8.0-1073-aws', {'ID': 'ubuntu', 'VERSION_ID': '22.04\x1b[2J'}, 'no kernel for Ubuntu 22.042J is new'),
                   ('6.12.1-cloud-arm64', {'ID': 'debian', 'VERSION_ID': '13', 'VERSION_CODENAME': 'tri\x07xie'},
                    'add trixie-backports to the apt sources'))
        for release, osr, shown in ADVICE_ROWS + hostile:
            with self.subTest(release=release, osr=osr):
                env = {'kv': release, **osr}
                got = run_block('kernel advice', 'printf %s "$kfix"', env).stdout
                self.assertEqual(got, HC.kernel_upgrade(release, osr))
                self.assertNotRegex(got, r'[\x00-\x1f\x7f]')
                self.assertIn(shown, got)

    def test_doctor_kernel_row_is_the_installers_6_12_floor(self) -> None:
        # SEC-3442 delta FU-B: doctor's `kernel` row fails below 6.12, as install.sh does, with the distribution's fix
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / 'state').mkdir()
            cfg = types.SimpleNamespace(state=f'{tmp}/state', cache=f'{tmp}/state', stack=str(HERE.parent), installed=False)
            for release, want in (('6.11.9-generic', 'fail'), ('6.12.0-generic', 'ok'), ('7.0.0-1021-aws', 'ok'), ('5.15.0', 'fail')):
                with self.subTest(release=release), mock.patch.object(HC.platform, 'release', return_value=release):
                    row = next(c for c in HC.run(cfg)['checks'] if c['name'] == 'kernel')
                    self.assertEqual(row['status'], want, row)
                    if want == 'fail':
                        self.assertIn('needs Linux 6.12 or newer', row['fix'])

    def test_installer_refuses_unless_the_kernel_says_landlock_abi_6(self) -> None:
        # SEC-3442 F1: anything but an ABI number 6 or more refuses, a python that cannot ask included; its own error is shown
        for out, rc, want, shown in (('7', 0, 'ok', 'ABI 7'), ('6', 0, 'ok', 'ABI 6'), ('5', 0, 'bad', 'Landlock ABI 5'),
                                     ('off:Operation not supported', 0, 'bad', 'lsm='), ('6x', 0, 'bad', 'could not ask'),
                                     ('', 0, 'bad', 'could not ask'), ('unknown', 0, 'bad', 'could not ask'),
                                     ("ModuleNotFoundError: No module named '_ctypes'", 1, 'bad', "No module named '_ctypes'"),
                                     ('\x1b[31m7', 0, 'bad', 'could not ask')):
            with self.subTest(out=out, rc=rc):
                row = run_block('landlock row', '', {'kv': '6.12.1', 'kfix': 'FIX'}, python=(out, rc)).stdout
                self.assertTrue(row.startswith(want + '|kernel Landlock|'), row)
                self.assertIn(shown, row)
                self.assertNotIn('\x1b', row)
        self.assertIn('r=l.syscall(444,None,ctypes.c_size_t(0),ctypes.c_uint(1))', INSTALL.read_text())   # version query
        self.assertIn('sys.version_info<(3,12)', INSTALL.read_text())

    def test_package_per_flavour(self):
        for release, package in (('6.8.0-151-generic', 'linux-generic-hwe-24.04'), ('6.8.0-1070-aws', 'linux-aws'),
                                 ('6.8.0-1074-gcp', 'linux-gcp'), ('6.8.0-1050-oracle', 'linux-oracle'),
                                 ('6.8.0-1073-azure', 'linux-azure'), ('6.8.12', 'linux-generic-hwe-24.04')):
            self.assertEqual(HC.kernel_package(release), package, release)

    def test_the_query_is_the_v6_11_abi(self):
        seen = {}

        def ioctl(fd, request, buf, mutate):
            seen.update(request=request, size=len(buf), head=bytes(buf[:24]))
        self.assertEqual(HC.procmap_query_check('7.0.0-1017-azure', ioctl=ioctl)['status'], 'ok')
        self.assertEqual(seen['request'], (3 << 30) | (104 << 16) | (ord('f') << 8) | 17)   # _IOWR('f', 17, 104 bytes)
        self.assertEqual(seen['size'], 104)
        self.assertEqual(seen['head'][:8], (104).to_bytes(8, 'little'))

    def test_other_errors_warn_and_never_refuse(self):
        for args in ({'ioctl': refusing(errno.EPERM)}, {'maps': '/nonexistent/maps'}):
            with self.subTest(args=args):
                row = HC.procmap_query_check('7.0.0', **args)
                self.assertEqual(row['status'], 'warn')
                self.assertIn('frostline doctor', row['fix'])

    @unittest.skipUnless(sys.platform.startswith('linux'), 'Linux procfs')
    def test_this_kernel(self):
        got = HC.procmap_query_check()
        major, minor = (int(x) for x in re.match(r'(\d+)\.(\d+)', os.uname().release).groups())
        if (major, minor) >= (6, 11):
            self.assertEqual(got['status'], 'ok', got)
        else:
            self.assertIn(got['status'], ('ok', 'fail'), got)   # a backport answers

    def test_installer_probes_the_same_ioctl_and_flavours(self):
        text = INSTALL.read_text()
        self.assertIn('0xC0686611', text)
        self.assertIn('struct.pack("<QQQ",104,0x10,0)+bytes(80)', text)
        case = re.search(r'case "\$\{kv##\*-\}" in (.*?)esac', text).group(1)
        table = dict(re.findall(r'(\w+)\) kpkg=([\w.-]+);;', case))
        self.assertEqual(table, {k: v for k, v in HC.KERNEL_PACKAGES.items()})
        self.assertIn('*) kpkg=linux-generic-hwe-24.04', case)
        self.assertRegex(text, r'missing\) bad "kernel PROCMAP_QUERY"')


if __name__ == '__main__':
    unittest.main()
