"""pr_kit.py: what of a checkout goes into a release kit, and that the re-pinned kit is one the launcher accepts."""
import hashlib
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

spec = importlib.util.spec_from_file_location('pr_kit', Path(__file__).resolve().parents[1] / 'action/pr_kit.py')
kit = importlib.util.module_from_spec(spec)
spec.loader.exec_module(kit)

RUN = 'frostline/runtime/app-runner/run.py'


class Plan(unittest.TestCase):
    KIT = {'stack/tools/a.py': 'old', 'stack/tools/same.py': 's', RUN: 'r', 'frostline/runtime/arm-display/host.m': 'm'}

    def plan(self, tracked, added=(), changed=()):
        return kit.plan(tracked, set(added), set(changed), False, self.KIT)

    def test_a_script_that_differs_goes_in_and_an_equal_one_does_not(self):
        got = self.plan({'canon/stack/tools/a.py': 'new', 'canon/stack/tools/same.py': 's'})
        self.assertEqual(got['scripts'], ['canon/stack/tools/a.py'])

    def test_a_new_script_goes_in_only_beside_the_kit_s_own(self):
        new = {'canon/stack/tools/b.py': 'n', 'canon/stack/lab/c.py': 'n'}
        self.assertEqual(self.plan(new, added=new)['scripts'], ['canon/stack/tools/b.py'])
        self.assertEqual(self.plan(new)['scripts'], [])

    def test_native_sources_are_named_when_the_pull_request_changes_them(self):
        host, patch = 'runtime/arm-display/host.m', 'canon/darling/patches/1.patch'
        got = self.plan({host: 'edited', patch: 'p'}, changed=[host, patch])
        self.assertEqual((got['not_covered'], got['drifted']), ([patch, host], 0))
        got = self.plan({host: 'edited'})
        self.assertEqual((got['not_covered'], got['drifted']), ([], 1))
        self.assertEqual(self.plan({}, changed=[host])['not_covered'], [host])   # a deleted one too

    def test_tests_and_docs_are_neither(self):
        paths = {'runtime/x/tests/t.c': 'n', 'canon/stack/tools/tests/test_a.py': 'n', 'runtime/x/README.md': 'n'}
        got = self.plan(paths, added=paths, changed=paths)
        self.assertEqual((got['scripts'], got['not_covered']), ([], []))


class Apply(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.home, self.repo, self.built = self.root / 'kit', self.root / 'repo', self.root / 'built'
        files = {'stack/tools/a.py': b'old', RUN: b'run', 'stack/runner/run.py': b'entry', 'libexec/frostline-core': b'core',
                 'libexec/frostline-core.sha256': b'x', 'libexec/frostline-client/frostline-linux-arm64': b'front',
                 'libexec/frostline-client/linux-arm64.sha256': b'x'}
        for rel, data in files.items():
            self.write(self.home / rel, data)
        digests = {rel: kit.sha(data) for rel, data in files.items()}
        self.write(self.home / 'stack/KIT-FILES.json', json.dumps({'files': digests, 'content_sha256': kit.content_sha(digests)}).encode())
        runner = {'path': '${HOME}/stack/runner/run.py', 'sha256': 'x', 'implementation_sha256': 'x'}
        self.write(self.home / 'stack/core.json', json.dumps({'kit': {'recipe_content_sha256': 'x'}, 'runner': runner}).encode())
        self.machine = self.root / 'machine.json'
        self.write(self.machine, b'{"kit_recipe_sha256": "x"}')
        self.write(self.repo / 'canon/stack/tools/a.py', b'new')
        self.write(self.repo / 'runtime/app-runner/run.py', b'new run')
        self.write(self.built / 'frostline-core', b'new core')
        self.write(self.built / 'frostline-linux-arm64', b'new front')

    def write(self, path, data):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)

    def test_every_pin_follows_the_new_files(self):
        inode = self.machine.stat().st_ino
        content = kit.apply(self.home, self.machine, ['canon/stack/tools/a.py', 'runtime/app-runner/run.py'], self.built, self.repo)
        record = json.loads((self.home / 'stack/KIT-FILES.json').read_text())
        for rel, digest in record['files'].items():
            self.assertEqual(hashlib.sha256((self.home / rel).read_bytes()).hexdigest(), digest, rel)
        core = json.loads((self.home / 'stack/core.json').read_text())
        self.assertEqual({content, record['content_sha256'], kit.content_sha(record['files']), core['kit']['recipe_content_sha256'],
                          json.loads(self.machine.read_text())['kit_recipe_sha256']}, {content})
        self.assertEqual(core['runner']['implementation_sha256'], kit.sha(b'new run'))
        self.assertEqual((self.home / 'libexec/frostline-core.sha256').read_text().strip(), kit.sha(b'new core'))
        self.assertEqual(self.machine.stat().st_ino, inode)   # the account's namespace binds it by inode

    def test_a_kit_that_is_not_its_own_inventory_is_not_touched(self):
        path = self.home / 'stack/KIT-FILES.json'
        path.write_text(json.dumps({**json.loads(path.read_text()), 'content_sha256': 'other'}))
        with self.assertRaises(SystemExit):
            kit.apply(self.home, self.machine, ['canon/stack/tools/a.py'], None, self.repo)
        self.assertEqual((self.home / 'stack/tools/a.py').read_bytes(), b'old')

    def test_apply_refuses_any_machine_but_a_hosted_runner(self):
        plan = self.root / 'plan.json'
        plan.write_text('{"scripts": [], "go": false, "not_covered": []}')
        for uid, where in ((0, ''), (1000, 'github-hosted'), (0, 'self-hosted')):
            with mock.patch.object(kit.os, 'geteuid', return_value=uid), mock.patch.dict(kit.os.environ, {'RUNNER_ENVIRONMENT': where}), \
                    mock.patch.object(kit, 'apply') as apply, mock.patch('sys.stderr'):
                self.assertEqual(kit.main(['apply', '--plan', str(plan), '--home', str(self.home)]), 2)
                apply.assert_not_called()


if __name__ == '__main__':
    unittest.main()
