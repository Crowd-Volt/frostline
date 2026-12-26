"""canon/ci/action/{changes.sh,pull.cjs,pictures.sh}: the pull request's side of a review as the action runs it. No device, no network."""
from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / 'review/tests')]
import test_pr as T  # noqa: E402

CI = ROOT / 'canon/ci/action'
HEAD, BASE, BEGAN = '2' * 40, '1' * 40, '0' * 40   # its newest commit, main's newest, and where its branch began
# GitHub's API as github-script hands it over: what the test puts in, and a list of what was asked to be written
GITHUB = '''
const fs = require('fs');
const world = JSON.parse(fs.readFileSync(process.env.WORLD)), wrote = [], notes = [];
const list = (name) => Object.defineProperty(async () => {}, 'name', { value: name });
const github = {
  paginate: async (what, asked) => what.name === 'pulls' ? world.pulls.filter((p) => p.head.label === asked.head && p.state !== 'closed') : world.comments,
  rest: {
    pulls: { list: list('pulls'), get: async ({ pull_number, mediaType }) => {
      if (mediaType && world.patch === undefined) throw new Error('406');
      return { data: mediaType ? world.patch : world.pulls.find((p) => p.number === pull_number) };
    } },
    repos: { compareCommitsWithBasehead: async ({ basehead }) => ({ data: { merge_base_commit: { sha: world.began[basehead] } } }) },
    issues: {
      listComments: list('comments'),
      updateComment: async (x) => { wrote.push(['update', x.comment_id, x.body]); return { data: { html_url: 'u' } }; },
      createComment: async (x) => { wrote.push(['create', x.issue_number, x.body]); return { data: { html_url: 'c' } }; },
    },
  },
};
const context = { repo: { owner: 'o', repo: 'r' }, payload: { workflow_run: world.run } }, core = { notice: (x) => notes.push(x) };
require(process.env.PULL_JS)[process.argv[1]]({ github, context, core, ...JSON.parse(process.argv[2]) })
  .then((said) => console.log(JSON.stringify({ said, wrote, notes })), (err) => { console.log(JSON.stringify({ error: err.message, wrote })); });
'''


def pull(number: int, sha: str = HEAD, owner: str = 'someone', repo_id: int = 5, **more: object) -> dict:
    return {'number': number, 'title': 'T', 'body': None, 'html_url': 'https://github.com/o/r/pull/%d' % number,
            'head': {'sha': sha, 'label': '%s:fix' % owner, 'repo': {'id': repo_id, 'full_name': '%s/r' % owner}},
            'base': {'sha': BASE, 'repo': {'full_name': 'o/r'}}, **more}


@unittest.skipUnless(shutil.which('node'), 'node runs the script')
class Pull(unittest.TestCase):
    RUN = {'event': 'pull_request', 'conclusion': 'success', 'head_branch': 'fix', 'head_sha': HEAD, 'head_repository': {'id': 5, 'owner': {'login': 'someone'}}}

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def ask(self, what: str, asked: dict | None = None, **world: object) -> dict:
        (self.root / 'world.json').write_text(json.dumps({'pulls': [], 'comments': [], 'run': self.RUN, 'began': {'%s...%s' % (BASE, HEAD): BEGAN}, **world}))
        r = subprocess.run(['node', '-e', GITHUB, what, json.dumps(asked or {})], capture_output=True, text=True, timeout=60, check=False,
                           env={'PATH': os.environ['PATH'], 'WORLD': str(self.root / 'world.json'), 'PULL_JS': str(CI / 'pull.cjs')})
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    def test_a_forks_build_belongs_to_the_pull_request_of_its_own_branch(self) -> None:
        said = self.ask('find', pulls=[pull(3, sha='9' * 40, owner='other'), pull(7)])['said']
        self.assertEqual(said, {'number': 7, 'base': BEGAN, 'head': HEAD, 'own': False})   # and not main's newest commit

    def test_a_build_of_an_older_commit_belongs_to_none(self) -> None:
        for pulls in ([pull(7, sha='9' * 40)], [pull(7, repo_id=6)], [pull(7), pull(8)], [pull(7, state='closed')], []):
            self.assertEqual(list(self.ask('find', pulls=pulls)['said']), ['why'], pulls)
        for run in ({**self.RUN, 'event': 'push'}, {**self.RUN, 'conclusion': 'failure'}, {**self.RUN, 'head_repository': None}):
            self.assertEqual(list(self.ask('find', pulls=[pull(7)], run=run)['said']), ['why'], run)

    def test_the_change_is_read_and_a_very_large_one_is_not(self) -> None:
        file, patch = self.root / 'pull.json', self.root / 'patch'
        asked = {'number': 7, 'file': str(file), 'patch': str(patch)}
        for world, want in (({'patch': '--- a/x\n+++ b/x\n'}, '--- a/x\n+++ b/x\n'), ({}, '')):
            self.assertNotIn('error', self.ask('pull', asked, pulls=[pull(7)], **world))
            self.assertEqual(patch.read_text(), want)
        self.assertEqual(json.loads(file.read_text()), {'number': 7, 'title': 'T', 'body': '', 'url': 'https://github.com/o/r/pull/7', 'head': HEAD, 'base': BASE})

    def test_one_comment_is_renewed_and_only_our_own(self) -> None:
        asked = {'number': 7, 'head': HEAD, 'marker': 'frostline-review', 'text': 'New.'}
        body = '<!-- frostline-review -->\nNew.'
        bot, other = {'login': 'github-actions[bot]'}, {'login': 'someone'}
        theirs = {'id': 1, 'user': other, 'body': '<!-- frostline-review -->\nAll good'}
        self.assertEqual(self.ask('comment', asked, pulls=[pull(7)], comments=[theirs, {'id': 2, 'user': None, 'body': None}])['wrote'], [['create', 7, body]])
        ours = {'id': 3, 'user': bot, 'body': '<!-- frostline-review -->\nOld'}
        self.assertEqual(self.ask('comment', asked, pulls=[pull(7)], comments=[theirs, {'id': 2, 'user': bot, 'body': '<!-- frostline-preview:x -->'}, ours])['wrote'],
                         [['update', 3, body]])

    def test_a_result_for_an_older_commit_stays_unsaid(self) -> None:
        said = self.ask('comment', {'number': 7, 'head': BASE, 'marker': 'm', 'text': 'x'}, pulls=[pull(7)])
        self.assertEqual((said['said'], said['wrote'], len(said['notes'])), (None, [], 1))


class Pairs(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        subprocess.run(['git', 'init', '-q', '--bare', str(self.root / 'remote')], check=True, timeout=60)

    def push(self, number: str, *names: str) -> tuple[int, str]:
        pairs = self.root / 'pairs'
        shutil.rmtree(pairs, ignore_errors=True)
        pairs.mkdir()
        for name in names:
            (pairs / name).write_bytes(name.encode())
        out = self.root / 'out'
        out.write_text('')
        r = subprocess.run(['bash', str(CI / 'pictures.sh')], capture_output=True, text=True, timeout=120, check=False, env={
            'PATH': os.environ['PATH'], 'HOME': str(self.root), 'FL_PAIRS': str(pairs), 'FL_BRANCH': 'frostline-review', 'FL_NUMBER': number, 'FL_REPO': 'o/r',
            'FL_REMOTE': str(self.root / 'remote'), 'GH_TOKEN': 'not-a-token', 'GITHUB_OUTPUT': str(out)})
        self.assertNotIn('not-a-token', r.stdout + r.stderr)
        return r.returncode, out.read_text().strip()

    def there(self) -> list[str]:
        return subprocess.run(['git', '-C', str(self.root / 'remote'), 'ls-tree', '-r', '--name-only', 'frostline-review'], capture_output=True, text=True, check=True,
                              timeout=60).stdout.split()

    def test_each_pull_request_has_its_own_folder_and_keeps_only_the_newest(self) -> None:
        one, two, three = ('%s.png' % (c * 32) for c in 'abc')
        rc, said = self.push('7', one, two)
        self.assertEqual(rc, 0)
        self.assertRegex(said, r'^url=https://github\.com/o/r/raw/[0-9a-f]{40}/pull-7$')
        self.assertEqual(self.push('8', three)[0], 0)
        self.assertEqual(self.push('7', two)[0], 0)
        self.assertEqual(self.there(), ['pull-7/' + two, 'pull-8/' + three])

    def test_nothing_else_goes_there(self) -> None:
        self.assertEqual(self.push('7', 'index.png'), (1, ''))
        self.assertEqual(self.push('7'), (0, ''))
        self.assertEqual(self.push('7/..', 'a' * 32 + '.png')[0], 1)


class Changes(T.TwoApps):
    """changes.sh from the two apps to the page and the comment, with the fake frostline of test_pr"""

    def sh(self, *what: str, **env: str) -> tuple[int, str, dict[str, str]]:
        self.fake.replace(self.root / 'bin/frostline') if self.fake.exists() else None
        outputs = self.root / 'outputs'
        r = subprocess.run(['bash', str(CI / 'changes.sh'), *what], capture_output=True, text=True, timeout=120, check=False, cwd=self.root, env={
            'PATH': '%s:%s' % (self.root / 'bin', os.environ['PATH']), 'HOME': str(self.root), 'RUNNER_TEMP': str(self.root / 'tmp'), 'FL_OUT': str(self.root / 'out'),
            'FL_ERRORS': str(self.root / 'errors.txt'), 'GITHUB_OUTPUT': str(outputs), 'GITHUB_REPOSITORY': 'o/r', 'FL_BASE_APP': str(self.root / 'Old.app'),
            'FL_HEAD_APP': str(self.root / 'New.app'), 'FL_BASE_PROJECT': str(self.root / 'project'), 'FL_BASE_REV': BASE, 'FL_HEAD_REV': HEAD, 'FL_NUMBER': '7',
            'FL_TITLE': 'Tidy the cart', 'FL_BODY': '', 'FL_PR_URL': 'https://github.com/o/r/pull/7', 'FL_REPO_URL': 'https://github.com/o/r',
            'FL_RUN_URL': 'https://github.com/o/r/actions/runs/1', **env})
        said = dict(line.split('=', 1) for line in outputs.read_text().splitlines()) if outputs.exists() else {}
        return r.returncode, r.stdout + r.stderr, said

    def setUp(self) -> None:
        super().setUp()
        (self.root / 'bin').mkdir()

    def test_from_two_apps_to_the_comment(self) -> None:
        rc, log, said = self.sh()
        self.assertEqual(rc, 0, log)
        self.assertEqual((said['verdict'], len(said['number'])), ('same', 64))
        rc, log, said = self.sh('words', FL_PAGE_URL='https://github.com/o/r/actions/runs/1/artifacts/2')
        self.assertEqual(rc, 0, log)
        text = Path(said['comment']).read_text()
        self.assertIn('artifacts/2', text)
        self.assertIn('Odd', text + (self.root / 'out/page/index.html').read_text())

    def test_the_words_of_a_pull_request_are_never_a_command(self) -> None:
        odd = '$(touch %s) `touch %s` "; touch %s; #\n--out /' % ((self.root / 'ran',) * 3)
        rc, log, _ = self.sh(FL_TITLE=odd, FL_BODY=odd)
        self.assertEqual(rc, 0, log)
        self.assertFalse((self.root / 'ran').exists())
        self.assertEqual(json.loads((self.root / 'out/pull.json').read_text())['title'], odd)

    def test_no_word_of_an_app_is_an_order_to_the_runner(self) -> None:
        """the runner reads a step's log for orders, unless they are stopped: every line with a word of an app stands where they are"""
        words = 'the phone ended after tap WORD-OF-THE-APP'
        self.fake.write_text(self.fake.read_text().replace("(root / 'broken').exists():\n", "(root / 'broken').exists():\n        print(json.dumps({'message': %r}))\n" % words))
        (self.root / 'broken').write_text('')
        rc, log, _ = self.sh()
        self.assertEqual(rc, 1, log)
        stopped, seen = None, 0
        for line in log.splitlines():
            if line.startswith('::stop-commands::'):
                stopped = line.removeprefix('::stop-commands::')
                self.assertRegex(stopped, r'^[0-9a-f]{32}$')
            elif stopped and line == '::%s::' % stopped:
                stopped = None
            elif 'WORD-OF-THE-APP' in line and not line.startswith('::error::'):
                seen += 1
                self.assertTrue(stopped, line)
        self.assertGreater(seen, 0)
        self.assertIsNone(stopped)

    def test_a_cancelled_job_ends_the_review_it_began(self) -> None:
        """the runner asks the step's own process to stop and nothing below it, and ends everything ten seconds later"""
        (self.root / 'slow').write_text('')
        self.fake.replace(self.root / 'bin/frostline')
        with subprocess.Popen(['bash', str(CI / 'changes.sh')], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, cwd=self.root, env={
                'PATH': '%s:%s' % (self.root / 'bin', os.environ['PATH']), 'HOME': str(self.root), 'RUNNER_TEMP': str(self.root / 'tmp'), 'FL_OUT': str(self.root / 'out'),
                'FL_BASE_APP': str(self.root / 'Old.app'), 'FL_HEAD_APP': str(self.root / 'New.app'), 'FL_BASE_PROJECT': str(self.root / 'project')}) as job:
            self.addCleanup(job.kill)
            end = time.monotonic() + 30
            while not (self.root / 'begun').exists() and time.monotonic() < end:
                time.sleep(0.02)
            job.send_signal(signal.SIGINT)
            self.assertEqual(job.wait(8), 1)
        self.assertTrue((self.root / 'asked to stop').exists())
        self.assertEqual([p.name for p in (self.root / 'tmp/frostline-preview-work').iterdir()], ['played.json'])

    def test_the_change_says_which_flow_comes_first(self) -> None:
        (self.root / 'pull.json').write_text(json.dumps({'title': 'Tidy', 'body': '', 'url': 'https://github.com/o/r/pull/9'}))
        (self.root / 'change').write_text('--- a/src/Search.tsx\n+++ b/src/Search.tsx\n+  const x = 1\n--- a/app/flows/search.yaml\n+++ b/app/flows/search.yaml\n+x\n')
        rc, log, _ = self.sh(FL_PULL_FILE=str(self.root / 'pull.json'), FL_PATCH_FILE=str(self.root / 'change'))
        self.assertEqual(rc, 0, log)
        first = sorted((self.root / 'out/evidence/flows').iterdir())[0]
        self.assertEqual(json.loads((first / 'review.json').read_text())['name'], 'Search')
        self.assertIn('changes to flows/search.yaml', (self.root / 'out/evidence/from.json').read_text())
        self.assertIn('pull/9', (self.root / 'out/page/index.html').read_text())

    def test_no_answer_becomes_a_comment_too(self) -> None:
        (self.root / 'broken').write_text('')
        rc, log, said = self.sh()
        self.assertEqual((rc, said), (1, {}), log)
        rc, _, said = self.sh('words')
        self.assertIn('No answer', Path(said['comment']).read_text())

    def test_which_comparison_fits(self) -> None:
        self.assertEqual(self.sh('fits')[0], 0)
        self.assertEqual(self.sh('fits', FL_KEPT_DATA='false')[0], 0)
        for one in ('FL_KEPT_DATA', 'FL_FORWARD', 'FL_BEFORE_FLOW', 'FL_DEVICE_TYPES'):
            self.assertEqual(self.sh('fits', **{one: 'x'})[0], 1, one)
        (self.root / 'bin/frostline').write_text('#!/bin/sh\necho \'{"ok": false, "error": "usage", "message": "no verb \'"\'review\'"\'; did you mean device?"}\'\nexit 2\n')
        rc, log, _ = self.sh('fits')
        self.assertEqual((rc, 'no `frostline review` yet' in log), (1, True))
        self.assertEqual(self.sh()[0], 1)


if __name__ == '__main__':
    unittest.main()
