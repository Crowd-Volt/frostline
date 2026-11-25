"""lab 3 v161: the installer and `frostline doctor --host` refuse a kernel without PROCMAP_QUERY, with the package that fixes it.
Releases are the ones measured: 6.8.0-1073-azure (no app ever drew, lab 3 v160 VM) and the lab kernel 7.0.0-1017-azure."""
import errno
import os
import re
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
import frostline_hostcheck as HC   # noqa: E402

INSTALL = HERE.parent / 'kit' / 'install.sh'


def refusing(code):
    def ioctl(fd, request, buf, mutate):
        raise OSError(code, os.strerror(code))
    return ioctl


class ProcmapQueryCheck(unittest.TestCase):
    def test_a_6_8_kernel_is_refused_with_the_flavour_package(self):
        # v6.8 proc_pid_maps_operations has no unlocked_ioctl, so vfs_ioctl answers ENOTTY
        got = HC.procmap_query_check('6.8.0-1073-azure', ioctl=refusing(errno.ENOTTY))
        self.assertEqual(got['status'], 'fail')
        self.assertIn('6.8.0-1073-azure has no PROCMAP_QUERY ioctl (ENOTTY)', got['saw'])
        self.assertTrue(got['fix'].startswith('sudo apt-get install -y linux-azure && sudo reboot'), got['fix'])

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
                self.assertIn('frostline doctor --host', row['fix'])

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
