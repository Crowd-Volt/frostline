"""The ParityLab job: a pull request is judged by the base commit's check, and opened.py sees what a run opens."""
import os
import re
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
WORKFLOW = REPO / '.github/workflows/paritylab.yml'
FLOOR = 'canon/valtools/paritylab/floor.json'


def take_steps():
    """the script of every `Take the check from the base commit` step"""
    return [textwrap.dedent(body) for body in
            re.findall(r'- name: Take the check from the base commit\n        run: \|\n((?:          .*\n)+)', WORKFLOW.read_text())]


class BaseJudges(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root, self.repo = Path(folder.name), Path(folder.name) / 'repo'
        self.repo.mkdir()
        self.git('init', '-q', '-b', 'main')

    def git(self, *args):
        env = {**os.environ, 'GIT_AUTHOR_NAME': 't', 'GIT_AUTHOR_EMAIL': 't@example.com', 'GIT_COMMITTER_NAME': 't',
               'GIT_COMMITTER_EMAIL': 't@example.com', 'GIT_CONFIG_GLOBAL': '/dev/null'}
        return subprocess.run(['git', '-C', str(self.repo), *args], check=True, capture_output=True, text=True, env=env).stdout.strip()

    def commit(self, **files):
        for name, text in files.items():
            path = self.repo / {'floor': FLOOR, 'opened': 'canon/ci/action/opened.py', 'action': 'action.yml', 'other': 'other'}[name]
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        self.git('add', '-A')
        self.git('commit', '-qm', 'c')
        return self.git('rev-parse', 'HEAD')

    def take(self, script, base):
        env = {**os.environ, 'FL_BASE': base, 'FL_JUDGE': str(self.root / 'judge'), 'GITHUB_ENV': str(self.root / 'env')}
        done = subprocess.run(['bash', '-euo', 'pipefail', '-c', script], cwd=self.repo, env=env, capture_output=True, text=True, check=True)
        return (self.root / 'judge' / FLOOR).read_text(), (self.root / 'env').read_text().strip(), done.stdout

    def test_both_jobs_take_the_same_step_and_run_nothing_of_the_pull_request_s_check(self):
        steps = take_steps()
        self.assertEqual((len(steps), len(set(steps))), (2, 1))
        text = WORKFLOW.read_text()
        for name in ('paritylab.sh', 'pr_kit.py'):
            for line in text.splitlines():
                if name in line and 'run:' in line or 'python3 -B' in line and name in line:
                    self.assertIn('"$FL_JUDGE/canon/ci/action/', line)
        self.assertIn('uses: ./.paritylab-judge\n', text)

    def test_a_loosened_floor_does_not_judge_its_own_pull_request(self):
        old = self.commit(floor='26 probes', opened='x', action='a')
        self.git('switch', '-qc', 'pull')
        self.commit(floor='1 probe')
        self.git('switch', '-q', 'main')
        moved = self.commit(other='main moved after the event')
        self.git('merge', '-q', '--no-ff', '-m', 'merge', 'pull')
        floor, env, _ = self.take(take_steps()[0], old)
        self.assertEqual((floor, env), ('26 probes', 'FL_BASE=' + moved))

    def test_a_base_without_the_check_says_that_the_pull_request_judges_itself(self):
        base = self.commit(action='a')
        self.git('switch', '-qc', 'pull')
        self.commit(floor='26 probes', opened='x')
        floor, _, said = self.take(take_steps()[0], base)
        self.assertEqual(floor, '26 probes')
        self.assertIn('::warning::The base commit has no ParityLab check yet', said)


class Opened(unittest.TestCase):
    def test_only_what_was_opened_while_it_watched_is_listed(self):
        with tempfile.TemporaryDirectory() as folder:
            root, out = Path(folder) / 'kit', Path(folder) / 'opened.txt'
            (root / 'a/b').mkdir(parents=True)
            for name in ('a/b/read.py', 'a/idle.py', 'a/before.py'):
                (root / name).write_text('x')
            (root / 'a/before.py').read_text()
            watcher = subprocess.Popen([sys.executable, '-B', str(REPO / 'canon/ci/action/opened.py'), str(root), str(out)])
            try:
                ready = Path(f'{out}.ready')
                for _ in range(200):
                    if ready.exists() or watcher.poll() is not None:
                        break
                    try:
                        watcher.wait(0.05)
                    except subprocess.TimeoutExpired:
                        pass
                (root / 'a/b/read.py').read_text()
                Path(f'{out}.stop').write_text('')
                self.assertEqual(watcher.wait(20), 0)
            finally:
                if watcher.poll() is None:
                    watcher.kill()
                    watcher.wait()
            self.assertEqual(out.read_text().splitlines(), ['a/b/read.py'])


if __name__ == '__main__':
    unittest.main()
