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
    KIT = {'stack/tools/a.py': 'old', 'stack/tools/same.py': 's', RUN: 'r', 'frostline/runtime/arm-display/host.m': 'm',
           'frostline/runtime/arm-dnssd/build.py': 'b', 'frostline/runtime/arm-hello/patches/2.patch': 'p'}

    def plan(self, tracked, added=(), changed=(), go=()):
        return kit.plan(tracked, set(added), set(changed), False, self.KIT, set(go))

    def not_run(self, path, content='edited', opened=None, go=()):
        """what the job says of a pull request that changes PATH (CONTENT None: deletes it); every kit file was opened"""
        plan = self.plan({} if content is None else {path: content}, changed=[path], go=go)
        return kit.not_run(plan, set(self.KIT) if opened is None else opened)

    def test_a_script_that_differs_goes_in_and_an_equal_one_does_not(self):
        got = self.plan({'canon/stack/tools/a.py': 'new', 'canon/stack/tools/same.py': 's'})
        self.assertEqual(got['scripts'], ['canon/stack/tools/a.py'])

    def test_a_new_script_goes_in_only_beside_the_kit_s_own(self):
        new = {'canon/stack/tools/b.py': 'n', 'canon/stack/lab/c.py': 'n'}
        self.assertEqual(self.plan(new, added=new)['scripts'], ['canon/stack/tools/b.py'])
        self.assertEqual(self.plan(new)['scripts'], [])

    def test_a_changed_script_ran_only_when_the_device_run_opened_it(self):
        path = 'canon/stack/tools/a.py'
        self.assertEqual(self.not_run(path), {})
        self.assertIn(path, self.not_run(path, opened={RUN}))

    def test_what_never_reaches_the_device_is_listed(self):
        for path in ('runtime/arm-hello/patches/2.patch', 'canon/darling/patches/1.patch', 'runtime/arm-display/host.m',
                     'canon/stack/kit/systemd/frostline-core.service', 'canon/stack/tools/resident-worker/ctrlplan.go',
                     'canon/stack/xct/xctconfig2.m', 'canon/stack/kit/install.sh', 'runtime/arm-dnssd/build.py',
                     'canon/valtools/paritylab/app/ParityLab/PilotScreens.swift', 'canon/go/cmd/schemagen/main.go'):
            self.assertIn(path, self.not_run(path), path)
        self.assertIn('runtime/app-runner/run.py', self.not_run('runtime/app-runner/run.py', None))   # deleted: the kit still has it

    def test_a_kind_of_file_nobody_thought_of_is_listed(self):
        for path in ('runtime/arm-display/table.bin', 'canon/newthing/x.zig', 'get.sh', 'canon/stack/newdir/a.py'):
            self.assertIn(path, self.not_run(path), path)

    def test_tests_docs_and_the_check_itself_are_not_device_code(self):
        for path in ('runtime/x/tests/t.c', 'canon/stack/tools/tests/test_a.py', 'runtime/x/README.md', 'docs/ci.md', 'review/map/map.py',
                     'canon/valtools/paritylab/floor.json', 'canon/ci/pr_check.py', 'canon/go/domain/tap/tap_test.go'):
            self.assertEqual(self.not_run(path), {}, path)

    def test_go_in_the_two_binaries_ran_and_a_source_equal_to_the_release_s_did_too(self):
        path = 'canon/go/domain/tap/tap.go'
        self.assertEqual(self.not_run(path, go=[path]), {})
        self.assertEqual(self.not_run('runtime/arm-display/host.m', 'm'), {})

    def test_a_build_script_stays_out_of_the_kit(self):
        """its content is part of a prebuilt helper's key: a new one makes the launch rebuild from archives a runner has not"""
        path = 'runtime/arm-dnssd/build.py'
        self.assertEqual(self.plan({path: 'edited'}, changed=[path])['scripts'], [])
        got = self.plan({path: 'moved on main'})
        self.assertEqual((got['scripts'], got['drifted']), ([], 1))

    def test_native_files_main_moved_since_the_release_are_counted(self):
        self.assertEqual(self.plan({'runtime/arm-display/host.m': 'edited'})['drifted'], 1)


class Judge(unittest.TestCase):
    FLOOR = 'canon/valtools/paritylab/floor.json'

    def test_what_decides_the_verdict_is_the_judge(self):
        for path in (self.FLOOR, 'canon/valtools/paritylab/gate.py', 'canon/valtools/paritylab/steps/pilot_v1.json', 'canon/ci/action/pr_kit.py',
                     'canon/valtools/paritylab/oracle/mac-ios26.5/as-built/tabs.json', '.github/workflows/paritylab.yml', 'action.yml'):
            self.assertTrue(kit.is_judge(path), path)
        for path in ('canon/valtools/paritylab/app/ParityLab/Info.plist', 'canon/valtools/paritylab/README.md', 'canon/stack/runner/launch.py',
                     'canon/valtools/paritylab/tests/test_gate.py'):
            self.assertFalse(kit.is_judge(path), path)

    def test_a_person_accepts_one_content_and_no_other(self):
        first, second = kit.judge_digest({self.FLOOR: 'one'}), kit.judge_digest({self.FLOOR: 'two'})
        self.assertNotEqual(first, second)

        def said(body, who='MEMBER'):
            return [{'author_association': who, 'body': body, 'user': {'login': 'someone'}}]
        self.assertEqual(kit.accepted_by(said(f'Read it.\r\n{kit.ACCEPT} {first}'), first), 'someone')
        for comments in ([], said(f'{kit.ACCEPT} {second}'), said(f'{kit.ACCEPT} {first}', 'CONTRIBUTOR'), said(f'> {kit.ACCEPT} {first}'),
                         said(f'do not {kit.ACCEPT} {first}')):
            self.assertIsNone(kit.accepted_by(comments, first), comments)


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
        plan.write_text('{"scripts": [], "go": false}')
        for uid, where in ((0, ''), (1000, 'github-hosted'), (0, 'self-hosted')):
            with mock.patch.object(kit.os, 'geteuid', return_value=uid), mock.patch.dict(kit.os.environ, {'RUNNER_ENVIRONMENT': where}), \
                    mock.patch.object(kit, 'apply') as apply, mock.patch('sys.stderr'):
                self.assertEqual(kit.main(['apply', '--plan', str(plan), '--home', str(self.home)]), 2)
                apply.assert_not_called()


if __name__ == '__main__':
    unittest.main()
