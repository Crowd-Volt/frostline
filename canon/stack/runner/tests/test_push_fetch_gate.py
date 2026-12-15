"""device push: DisplayHost's fetch gate (CVPushFetches in runtime/arm-frontboard-provider/host_scene.m), compiled on the host with
cc, ASan and UBSan straight from the source between its "push fetch gate" markers, so no copy can drift. A content-available
payload wakes the app only after an engine outcome the core reports as a push: after one it reports as failed (rejected, failed,
no-engine, ...) the caller pushes again, and the app would run its fetch twice. No Apple frameworks or
Darling."""
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[3]
SOURCE = REPO / 'runtime/arm-frontboard-provider/host_scene.m'   # in the repository; a buildkit-only copy has none
VERB = REPO / 'canon/go/service/verbs/observe/devicepush.go'
BEGIN = '/* push fetch gate (begin)'
END = '/* push fetch gate (end) */'
PUSHED = ('offered', 'banner', 'not-authorized', 'silent')

HARNESS = r'''
#include <stdio.h>
#include <string.h>
@GATE@
int main(int argc, char **argv) {
    for (int i = 1; i < argc; i++) printf("%s=%d\n", argv[i], CVPushFetches(argv[i]));
    return 0;
}
'''


def gate_source():
    text = SOURCE.read_text()
    start = text.index(BEGIN)
    return text[text.index('\n', start) + 1:text.index(END)]


@unittest.skipUnless(SOURCE.is_file() and VERB.is_file() and shutil.which('cc'), 'needs the runtime tree and cc')
class PushFetchGateTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.TemporaryDirectory()
        src = Path(cls.dir.name) / 'harness.c'
        cls.exe = Path(cls.dir.name) / 'h'
        src.write_text(HARNESS.replace('@GATE@', gate_source()))
        build = subprocess.run(['cc', '-std=gnu11', '-O1', '-g', '-Wall', '-Wextra', '-Werror', '-fsanitize=address,undefined',
                                '-fno-sanitize-recover=all', str(src), '-o', str(cls.exe)], capture_output=True, text=True)
        if build.returncode:
            raise AssertionError(build.stderr)

    @classmethod
    def tearDownClass(cls):
        cls.dir.cleanup()

    def gate(self, *outcomes):
        p = subprocess.run([str(self.exe), *outcomes], capture_output=True, text=True, timeout=60)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        return dict(line.rsplit('=', 1) for line in p.stdout.splitlines())

    def test_only_an_outcome_the_core_reports_as_a_push_wakes_the_app(self):
        refused = ('rejected', 'failed', 'no-engine', 'unsupported', 'malformed', 'not-running', 'engine-busy', '', 'Offered',
                   'offered ', 'silent2', 'banne')
        got = self.gate(*PUSHED, *refused)
        self.assertEqual({k for k, v in got.items() if v == '1'}, set(PUSHED))
        self.assertEqual({k for k, v in got.items() if v == '0'}, set(refused))

    def test_the_core_reports_the_same_outcomes_as_a_push(self):
        # the push verb's switch: these outcomes fall through to a reply with ok true; every other one returns a failure
        text = VERB.read_text()
        verb = text[text.index('func (v *Verbs) push('):text.index('\nfunc pushFetch(')]
        ok = set()
        for case in re.finditer(r'\n\tcase ([^:\n]+):\n(.*?)(?=\n\tcase |\n\tdefault:)', verb, re.S):
            if 'return r.failed(fail(' not in case.group(2):
                ok |= set(re.findall(r'"([a-z-]+)"', case.group(1)))
        self.assertEqual(ok, set(PUSHED))


if __name__ == '__main__':
    unittest.main()
