"""The page's own tests: every *.test.ts of the canvas and *.test.mjs of the drawn scene, under node --test.

They need no package and no build: Node (22.18 or later) reads the types away. pr_check brings the Node they run on."""
import shutil
import subprocess
import unittest
from pathlib import Path

REVIEW = Path(__file__).resolve().parents[1]


class NodeTests(unittest.TestCase):
    def run_all(self, folder: str, pattern: str) -> None:
        files = sorted(str(p.relative_to(REVIEW)) for p in (REVIEW / folder).glob(pattern))
        self.assertTrue(files, f'no {pattern} in review/{folder}')
        node = shutil.which('node')
        self.assertTrue(node, 'no node on PATH: python3 canon/ci/pr_check.py --suite review brings one')
        r = subprocess.run([str(node), '--test', *files], cwd=REVIEW, capture_output=True, text=True, errors='replace', timeout=300)
        self.assertEqual(r.returncode, 0, (r.stdout + r.stderr)[-6000:])

    def test_the_canvas(self) -> None:
        self.run_all('canvas/tests', '*.test.ts')

    def test_the_drawn_scene(self) -> None:
        self.run_all('live/scene/tools', '*.test.mjs')


if __name__ == '__main__':
    unittest.main()
