"""runtime/indium-metal/indium-patches: the series release lanes `git am` onto darlinghq/indium 15e3a7b. Each patch is a git
format-patch with a Conventional Commits subject, numbers are unique, and the README table has one row per patch.
The patches' own native tests (test/<name>/ in the Indium tree) run on a lab; this checks the series a release applies."""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
SERIES = ROOT / 'runtime/indium-metal/indium-patches'
NEVER_USED = {55, 56}   # numbers the series skipped before it was imported; no patch may take them
SUBJECT = re.compile(r'^Subject: \[PATCH(?: \d+/\d+)?\] (feat|fix|perf|refactor|test|docs|chore)\((indium|iridium)\)!?: ', re.M)


class IndiumPatchSeries(unittest.TestCase):
    def patches(self):
        return sorted(SERIES.glob('[0-9][0-9][0-9][0-9]-*.patch'))

    def test_numbers_are_unique_and_new_ones_append(self):
        numbers = [int(p.name[:4]) for p in self.patches()]
        self.assertEqual(len(numbers), len(set(numbers)))
        # contiguous from 0001 to the last patch: a new patch takes the next number, never a gap or an old slot
        self.assertEqual(numbers, [n for n in range(1, numbers[-1] + 1) if n not in NEVER_USED])

    def test_each_patch_is_a_format_patch_with_a_conventional_subject(self):
        for p in self.patches():
            text = p.read_text(errors='replace')
            # the mbox header is the first line: a stray line before it makes `git am` read an empty author and refuse
            self.assertRegex(text, r'\AFrom [0-9a-f]{40} ', p.name)
            self.assertRegex(text, SUBJECT, p.name)
            self.assertIn('\ndiff --git a/', text, p.name)

    def test_readme_has_one_row_per_patch(self):
        rows = re.findall(r'^\| (\d{4}) \|', (SERIES / 'README.md').read_text(), re.M)
        self.assertEqual(rows, ['%04d' % int(p.name[:4]) for p in self.patches()])

    def test_webgl_readback_patches_carry_their_tests(self):
        view = (SERIES / '0068-fix-indium-getBytes-and-replaceRegion-on-a-texture-v.patch').read_text()
        self.assertIn('b/test/texture-view-bytes/texture-view-bytes.cpp', view)
        self.assertNotIn('TODO: support getBytes on texture views', view.split('\n+', 1)[1].split('\ndiff --git a/test', 1)[0]
                         .replace('-\tthrow std::runtime_error("TODO: support getBytes on texture views");', ''))
        ms = (SERIES / '0069-fix-indium-a-multisample-texture-accepts-ShaderWrite.patch').read_text()
        self.assertIn('-\t\t\tthrow std::runtime_error("Multisample shader-write textures are unsupported");', ms)
        self.assertIn('b/test/texture-usage/texture-usage.cpp', ms)


if __name__ == '__main__':
    unittest.main()
