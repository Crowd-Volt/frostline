"""gpu trial: the CPU feature check (frostline_hostcheck.cpu_check, selftest cpu_features, install.sh preflight).
MEASURED on AWS g5g (Graviton2, Neoverse N1): mldr died with SIGILL at dyld's first stlur. The samples are real Features lines."""
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import frostline_hostcheck as HC   # noqa: E402

N1 = ('CPU implementer\t: 0x41\nCPU part\t: 0xd0c\n'
      'Features\t: fp asimd evtstrm aes pmull sha1 sha2 crc32 atomics fphp asimdhp cpuid asimdrdm lrcpc dcpop asimddp\n')
N2 = ('CPU implementer\t: 0x41\nCPU part\t: 0xd49\n'
      'Features\t: fp asimd evtstrm aes pmull sha1 sha2 crc32 atomics fphp asimdhp cpuid asimdrdm jscvt fcma lrcpc dcpop sha3 sm3 sm4 '
      'asimddp sha512 sve asimdfhm uscat ilrcpc flagm sb paca pacg dcpodp sve2 sveaes svebitperm svesha3 svesm4 flagm2 frint svei8mm '
      'svebf16 i8mm bf16\n')
V84 = N2.replace(' flagm2', '').replace(' frint', '')


def check(text):
    with tempfile.NamedTemporaryFile('w', suffix='.cpuinfo') as f:
        f.write(text)
        f.flush()
        return HC.cpu_check(f.name)


class CpuFeatures(unittest.TestCase):
    def test_neoverse_n1_fails_with_the_reason(self):
        c = check(N1)
        self.assertEqual(c['status'], 'fail')
        self.assertEqual(c['missing_required'], ['ilrcpc', 'jscvt'])
        self.assertIn('Neoverse N1', c['saw'])
        self.assertIn('Graviton2', c['fix'])

    def test_neoverse_n2_is_ok(self):
        c = check(N2)
        self.assertEqual((c['status'], c['missing_required'], c['missing_expected']), ('ok', [], []))

    def test_no_sha2_fails_with_the_reason(self) -> None:   # DisplayHost hashes scene images with the sha2 instructions (scene_tap.h)
        c = check(N2.replace(' sha2 ', ' '))
        self.assertEqual((c['status'], c['missing_required']), ('fail', ['sha2']))
        self.assertIn('SHA-256', c['fix'])

    def test_missing_expected_only_warns(self):
        c = check(V84)
        self.assertEqual(c['status'], 'warn')
        self.assertEqual(c['missing_expected'], ['flagm2', 'frint'])

    def test_no_feature_list_warns(self):
        self.assertEqual(check('processor : 0\n')['status'], 'warn')
        self.assertEqual(HC.cpu_check('/nonexistent/cpuinfo')['status'], 'warn')

    def test_installer_list_matches(self):
        sh = (Path(__file__).resolve().parents[2] / 'kit/install.sh').read_text()
        line = next(l for l in sh.splitlines() if l.strip().startswith('for f in ilrcpc'))
        self.assertEqual(line.split(' in ')[1].split(';')[0].split(), [n for n, _ in HC.CPU_REQUIRED])


if __name__ == '__main__':
    unittest.main()
