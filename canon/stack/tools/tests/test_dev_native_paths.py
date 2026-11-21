"""R11 (c): a `native:` path/glob list in the project file. When `dev --ref` switches to a commit that changes a path the list
covers, dev refuses the JavaScript reload and asks for a native rebuild (--build) instead of silently running the app on a
stale native bundle. Unit: parsing, matching, the git diff; integration: real repositories through `dev_from_source`
(the Remote harness of test_dev_ref).
Run: python3 canon/ci/pr_check.py --suite canon/stack/tools --only test_dev_native_paths"""
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import test_dev_ref as TDR
import frostline_project as P
import frostline_devsource as DS

PLAIN_PROJECT = TDR.PROJECT
NATIVE_PROJECT = PLAIN_PROJECT + 'build: touch native-built\nnative:\n  - ios/**\n  - native/src\n'
IDENT = ['-c', 'user.name=Test', '-c', 'user.email=test@example.invalid']


def sh(*args):
    return subprocess.run(list(args), check=True, capture_output=True, text=True).stdout.strip()


class Parsing(unittest.TestCase):
    def summary(self, text):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        root = Path(d.name)
        (root / '.frostline').mkdir()
        (root / '.frostline' / 'project.yaml').write_text(text)
        return P.summary(root, home=root / 'home')

    def test_a_native_list_is_read_and_shown(self):
        sm = self.summary('app: MyApp\nnative:\n  - ios/**\n  - native/src\n')
        self.assertEqual(sm['native'], ['ios/**', 'native/src'])
        self.assertEqual(sm['settings_problems'], [])
        self.assertEqual(P.public(sm)['native_paths'], ['ios/**', 'native/src'])

    def test_no_section_reads_as_empty(self):
        sm = self.summary('app: MyApp\n')
        self.assertEqual((sm['native'], sm['settings_problems']), ([], []))
        self.assertNotIn('native_paths', P.public(sm))

    def test_bad_entries_are_problems_not_crashes(self):
        for text in ('native:\n  - /abs/path\n', 'native:\n  - ../up\n', 'native:\n  - 5\n', 'native: ios\n',
                     'native:\n  - !ios/ignore.m\n', 'native:\n  - ./!ios/ignore.m\n',
                     'native:\n  - %s\n' % ('x' * 201), 'native:\n  - a\n  - b\n  - c\n  - d\n  - e\n  - f\n  - g\n  - h\n'
                       '  - i\n  - j\n  - k\n  - l\n  - m\n  - n\n  - o\n  - p\n  - q\n  - r\n  - s\n  - t\n  - u\n'):
            with self.subTest(text=text.splitlines()[1] if len(text.splitlines()) > 1 else text):
                sm = self.summary('app: MyApp\n' + text)
                self.assertEqual(sm['native'], [])
                self.assertTrue(sm['settings_problems'])

    def test_matching(self):
        patterns = ['ios/**', 'native/src', 'fonts/*.ttf']
        changed = ['App.js', 'ios/App/x.png', 'native/src/a.m', 'native/srcx/b.m', 'fonts/A.ttf', 'fonts/sub/B.ttf']
        self.assertEqual(sorted(P.native_hits(changed, patterns)), sorted(['ios/App/x.png', 'native/src/a.m', 'fonts/A.ttf', 'fonts/sub/B.ttf']))
        self.assertEqual(P.native_hits(['App.js', 'src/one.js'], patterns), [])


    def test_root_globstar_and_relative_glob(self):
        sm = self.summary('app: MyApp\nnative:\n  - ./*.m\n  - "**/src/**/*.h"\n')
        self.assertEqual(P.native_hits(['Foo.m', 'src/file.h', 'top/src/sub/file.h'], sm['native']),
                         ['Foo.m', 'src/file.h', 'top/src/sub/file.h'])
        self.assertTrue(self.summary('native: ["."]\n')['settings_problems'])

    def test_oversized_and_nonregular_native_files_report_problems(self):
        sm = self.summary('native: [ios]\n#' + 'x' * P.MAX_PROJECT_BYTES)
        self.assertTrue(any('native:' in err for err in sm['settings_problems']))
        project = Path(sm['project']).joinpath(*P.PROJECT_FILE)
        project.unlink()
        project.mkdir()
        self.assertTrue(P.read_native(sm['project'])[1])


class Diff(unittest.TestCase):
    def test_changed_paths_between_two_commits(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        repo = Path(d.name)
        sh('git', 'init', '-q', '-b', 'main', str(repo))
        (repo / 'App.js').write_text('one')
        (repo / 'ios' / 'r').mkdir(parents=True)
        (repo / 'ios' / 'r' / 'asset.bin').write_text('bin')
        sh('git', '-C', str(repo), 'add', '-A')
        sh('git', '-C', str(repo), *IDENT, 'commit', '-qm', 'base')
        base = sh('git', '-C', str(repo), 'rev-parse', 'HEAD')
        (repo / 'App.js').write_text('two')
        sh('git', '-C', str(repo), 'add', '-A')
        sh('git', '-C', str(repo), *IDENT, 'commit', '-qm', 'js only')
        js = sh('git', '-C', str(repo), 'rev-parse', 'HEAD')
        (repo / 'ios' / 'r' / 'asset.bin').write_text('bin2')
        sh('git', '-C', str(repo), 'add', '-A')
        sh('git', '-C', str(repo), *IDENT, 'commit', '-qm', 'native change')
        native = sh('git', '-C', str(repo), 'rev-parse', 'HEAD')
        work = Path(d.name) / 'w'
        work.mkdir()
        sh('git', 'clone', '-q', str(repo), str(work))
        self.assertEqual(DS.changed_paths(work, base, js, 8 << 20, lambda line: None), ['App.js'])
        self.assertEqual(DS.changed_paths(work, js, native, 8 << 20, lambda line: None), ['ios/r/asset.bin'])
        self.assertEqual(P.native_hits(DS.changed_paths(work, base, native, 8 << 20, lambda line: None), ['ios/**']), ['ios/r/asset.bin'])

    def test_changed_paths_covers_renames_symlinks_and_submodules(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        root = Path(d.name)
        sub = root / 'sub'
        sub.mkdir()
        sh('git', 'init', '-q', '-b', 'main', str(sub))
        (sub / 'lib.m').write_text('v1')
        sh('git', '-C', str(sub), 'add', '-A')
        sh('git', '-C', str(sub), *IDENT, 'commit', '-qm', 'sub v1')
        repo = root / 'repo'
        repo.mkdir()
        sh('git', 'init', '-q', '-b', 'main', str(repo))
        (repo / 'ios' / 'r').mkdir(parents=True)
        (repo / 'ios' / 'r' / 'asset.bin').write_text('same-content-for-rename-detection\n' * 10)
        (repo / 'shared').mkdir()
        (repo / 'shared' / 'impl.m').write_text('impl v1\n')
        (repo / 'ios' / 'link.m').symlink_to('../shared/impl.m')
        sh('git', '-C', str(repo), '-c', 'protocol.file.allow=always', 'submodule', '-q', 'add', str(sub), 'ios/vendor')
        sh('git', '-C', str(repo), 'add', '-A')
        sh('git', '-C', str(repo), *IDENT, 'commit', '-qm', 'base')
        base = sh('git', '-C', str(repo), 'rev-parse', 'HEAD')
        # 1. Rename out of ios/** must report both old and new paths and match ios/**.
        sh('git', '-C', str(repo), 'mv', 'ios/r/asset.bin', 'moved.bin')
        sh('git', '-C', str(repo), *IDENT, 'commit', '-qm', 'rename out')
        renamed = sh('git', '-C', str(repo), 'rev-parse', 'HEAD')
        # 2. Unchanged symlink ios/link.m whose in-repo target shared/impl.m changes must hit ios/**.
        (repo / 'shared' / 'impl.m').write_text('impl v2\n')
        sh('git', '-C', str(repo), 'add', '-A')
        sh('git', '-C', str(repo), *IDENT, 'commit', '-qm', 'symlink target change')
        sym = sh('git', '-C', str(repo), 'rev-parse', 'HEAD')
        # 3. Submodule update at ios/vendor must match ios/vendor/** even when git config ignores submodules.
        (sub / 'lib.m').write_text('v2')
        sh('git', '-C', str(sub), 'add', '-A')
        sh('git', '-C', str(sub), *IDENT, 'commit', '-qm', 'sub v2')
        sh('git', '-C', str(repo / 'ios' / 'vendor'), 'pull', '-q', 'origin', 'main')
        sh('git', '-C', str(repo), 'add', 'ios/vendor')
        sh('git', '-C', str(repo), *IDENT, 'commit', '-qm', 'bump submodule')
        bumped = sh('git', '-C', str(repo), 'rev-parse', 'HEAD')
        sh('git', '-C', str(repo), 'config', 'diff.ignoreSubmodules', 'all')

        ren_paths, _ = DS.changed_paths_detail(repo, base, renamed, 8 << 20, lambda _: None)
        self.assertIn('ios/r/asset.bin', ren_paths)
        self.assertIn('moved.bin', ren_paths)
        self.assertEqual(P.native_hits(ren_paths, ['ios/**']), ['ios/r/asset.bin'])

        sym_paths, _ = DS.changed_paths_detail(repo, renamed, sym, 8 << 20, lambda _: None)
        self.assertIn('ios/link.m', sym_paths)
        self.assertEqual(P.native_hits(sym_paths, ['ios/**']), ['ios/link.m'])

        sub_paths, subs = DS.changed_paths_detail(repo, sym, bumped, 8 << 20, lambda _: None)
        self.assertIn('ios/vendor', subs)
        self.assertEqual(P.native_hits(sub_paths, ['ios/vendor/**'], submodules=subs), ['ios/vendor'])
        self.assertEqual(P.native_hits(sub_paths, ['ios/vendor/**/*.m'], submodules=subs), ['ios/vendor'])
        self.assertEqual(P.native_hits(sub_paths, ['ios/vendor'], submodules=subs), ['ios/vendor'])
        self.assertEqual(P.native_hits(sub_paths, ['android/**'], submodules=subs), [])


class Native(TDR.Remote):
    """the project file lists `native: [ios/**, native/src]`"""

    def setUp(self):
        keep = patch.object(TDR, 'PROJECT', NATIVE_PROJECT)
        keep.start()
        self.addCleanup(keep.stop)
        super().setUp()
        sh('git', '-C', str(self.remote), 'checkout', '-q', '-b', 'prnat')
        self.prnat = TDR.commit(self.remote, {'ios/App/Resources/asset.bin': 'bin'})
        sh('git', '-C', str(self.remote), 'update-ref', 'refs/pull/10/head', self.prnat)
        sh('git', '-C', str(self.remote), 'checkout', '-q', 'main')

    def run_dev(self, **more):
        return self.dev(**dict(dict(app='MyApp', backend='https://api.test.example/v1?token=secret'), **more))

    def test_an_app_up_js_only_switch_still_reloads(self):
        rc, out = self.run_dev(ref='7', trust_source=self.pr7)
        self.assertEqual(rc, 0, out)
        self.box.calls.clear()
        rc, out = self.run_dev(ref='8', trust_source=self.pr8)
        self.assertEqual(rc, 0, out)
        self.assertIn('restart-app', self.box.verbs())
        self.assertNotIn('native', {s['stage'] for s in out['stages']})

    def test_an_app_up_native_switch_refuses_the_reload(self):
        rc, out = self.run_dev(ref='7', trust_source=self.pr7)
        self.assertEqual(rc, 0, out)
        self.box.calls.clear()
        rc, out = self.run_dev(ref='10', trust_source=self.prnat)
        self.assertEqual((rc, out['error'], out['stopped_at']), (2, 'native-rebuild-needed', 'native'), out)
        self.assertEqual(out['native_paths'], ['ios/App/Resources/asset.bin'])
        self.assertIn('--build', out['message'])
        self.assertNotIn('restart-app', self.box.verbs(), 'the native switch must not reload')
        self.assertNotIn('up', self.box.verbs())

    def test_a_cold_native_switch_refuses_before_anything_starts(self):
        self.run_dev(ref='7', trust_source=self.pr7)   # a first full dev; then the app is down
        self.box.session = None
        self.box.calls.clear()
        rc, out = self.run_dev(ref='10', trust_source=self.prnat)
        self.assertEqual((rc, out['error']), (2, 'native-rebuild-needed'), out)
        self.assertNotIn('up', self.box.verbs())

    def test_build_advances_baseline_only_after_the_build_runs(self):
        self.run_dev(ref='7', trust_source=self.pr7)
        rc, out = self.run_dev(ref='10', trust_source=self.prnat, build=True, dry_run=True)
        self.assertEqual(rc, 0, out)
        rc, out = self.run_dev(ref='10', trust_source=self.prnat)
        self.assertEqual(out['error'], 'native-rebuild-needed')
        rc, out = self.run_dev(ref='10', trust_source=self.prnat, build=True)
        self.assertEqual(rc, 0, out)
        self.assertTrue((self.worktree / 'native-built').is_file())
        self.assertTrue(next(s for s in out['stages'] if s['stage'] == 'build')['ok'])
        receipt = DS.visible('d1')
        self.assertEqual(DS.read(DS.native_state_path(receipt, 'MyApp'))['native_built_commit'], self.prnat)
        self.assertEqual(self.run_dev(ref='10', trust_source=self.prnat)[0], 0)

    def test_native_refusal_survives_retry_and_down(self):
        self.run_dev(ref='7', trust_source=self.pr7)
        for _ in range(2):
            rc, out = self.run_dev(ref='10', trust_source=self.prnat)
            self.assertEqual((rc, out['error']), (2, 'native-rebuild-needed'), out)
        self.box.session = None
        with patch('frostline_svc.names', return_value=[]):
            DS.remove('d1')
        self.assertTrue(DS.visible('d1')['kept'])
        rc, out = self.run_dev(ref='10', trust_source=self.prnat)
        self.assertEqual((rc, out['error']), (2, 'native-rebuild-needed'), out)
        with patch('frostline_svc.names', return_value=[]):
            DS.remove('d1', purge=True)
        self.assertIsNone(DS.visible('d1'))
        rc, out = self.run_dev(ref='10', trust_source=self.prnat)
        self.assertEqual((rc, out['error']), (2, 'native-rebuild-needed'), out)

    def test_native_refusal_survives_js_only_hop_and_removed_declaration(self):
        self.run_dev(ref='7', trust_source=self.pr7, build=True)
        self.assertEqual(self.run_dev(ref='10', trust_source=self.prnat)[1]['error'], 'native-rebuild-needed')
        sh('git', '-C', str(self.remote), 'checkout', '-q', 'prnat')
        candidate = TDR.commit(self.remote, {'App.js': 'js only', '.frostline/project.yaml': PLAIN_PROJECT})
        sh('git', '-C', str(self.remote), 'update-ref', 'refs/pull/11/head', candidate)
        rc, out = self.run_dev(ref='11', trust_source=candidate)
        self.assertNotIn('native:', (self.worktree / '.frostline' / 'project.yaml').read_text())
        self.assertEqual((rc, out['error']), (2, 'native-rebuild-needed'), out)

    def test_failed_add_does_not_advance_native_baseline(self):
        bundle_proj = (PLAIN_PROJECT + 'bundle: build/MyApp.app\n'
                       'build: sh -c "mkdir -p build/MyApp.app && echo v2 > build/MyApp.app/Info.plist"\n'
                       'native:\n  - ios/**\n')
        self.run_dev(ref='7', trust_source=self.pr7)
        sh('git', '-C', str(self.remote), 'checkout', '-q', 'prnat')
        pr_bundle = TDR.commit(self.remote, {'.frostline/project.yaml': bundle_proj, 'ios/App/Resources/asset.bin': 'bin2'})
        sh('git', '-C', str(self.remote), 'update-ref', 'refs/pull/12/head', pr_bundle)
        self.box.session = None
        orig_box = self.box

        def reject_add(args):
            if args and args[0] == 'add':
                orig_box.calls.append(list(args))
                return 1, {'ok': False, 'error': 'add-failed', 'message': 'fake device rejected add'}
            return orig_box(args)

        with patch.object(self, 'box', reject_add):
            rc, out = self.run_dev(ref='12', trust_source=pr_bundle, build=True)
        self.assertNotEqual(rc, 0)
        self.assertEqual(out.get('stopped_at'), 'bundle')
        receipt = DS.visible('d1')
        state = DS.read(DS.native_state_path(receipt, 'MyApp'))
        self.assertNotEqual(state.get('native_built_commit'), pr_bundle)
        with patch('frostline_svc.names', return_value=[]):
            DS.remove('d1', purge=True)
        rc2, out2 = self.run_dev(ref='12', trust_source=pr_bundle)
        self.assertEqual((rc2, out2['error']), (2, 'native-rebuild-needed'), out2)

    def test_switch_to_checkout_without_project_returns_no_project(self):
        self.run_dev(ref='7', trust_source=self.pr7)
        sh('git', '-C', str(self.remote), 'rm', '.frostline/project.yaml')
        candidate = TDR.commit(self.remote, {'App.js': 'no project'})
        sh('git', '-C', str(self.remote), 'update-ref', 'refs/pull/11/head', candidate)
        rc, out = self.run_dev(ref='11', trust_source=candidate)
        self.assertEqual((rc, out['error']), (2, 'no-project'), out)

    def test_a_dry_run_names_the_native_paths_instead_of_refusing(self):
        self.run_dev(ref='7', trust_source=self.pr7)
        rc, out = self.run_dev(ref='10', trust_source=self.prnat, dry_run=True)
        self.assertEqual(rc, 0, out)
        self.assertTrue(any('native paths changed' in line and 'asset.bin' in line for line in out['would']), out['would'])
        rc, out = self.run_dev(ref='10', trust_source=self.prnat)
        self.assertEqual((rc, out['error']), (2, 'native-rebuild-needed'), out)


class JsOnlyProject(TDR.Remote):
    """A project with no `native:` declaration must never need the old baseline commit object after purge/force-push."""

    def test_js_only_project_switches_after_purge_without_old_baseline_object(self):
        rc, out = self.dev(ref='7', trust_source=self.pr7, app='MyApp', backend='https://api.test.example/v1')
        self.assertEqual(rc, 0, out)
        self.box.session = None
        with patch('frostline_svc.names', return_value=[]):
            DS.remove('d1', purge=True)
        # Rewrite PR #7 to a new commit and prune the old PR #7 commit completely from the remote.
        sh('git', '-C', str(self.remote), 'checkout', '-q', 'main')
        sh('git', '-C', str(self.remote), 'branch', '-D', 'pr7')
        sh('git', '-C', str(self.remote), 'checkout', '-q', '-b', 'pr7-rewritten')
        rewritten = TDR.commit(self.remote, {'App.js': 'rewritten pr7\n'})
        sh('git', '-C', str(self.remote), 'update-ref', 'refs/pull/7/head', rewritten)
        sh('git', '-C', str(self.remote), 'reflog', 'expire', '--expire=now', '--all')
        sh('git', '-C', str(self.remote), 'gc', '--prune=now', '-q')
        # Confirm the old commit is truly gone from the remote, then dev must succeed without fetching it.
        check = subprocess.run(['git', '-C', str(self.remote), 'cat-file', '-e', self.pr7 + '^{commit}'], capture_output=True)
        self.assertNotEqual(check.returncode, 0, 'old baseline commit should be pruned from remote')
        rc2, out2 = self.dev(ref='7', trust_source=rewritten, app='MyApp', backend='https://api.test.example/v1')
        self.assertEqual(rc2, 0, out2)


if __name__ == '__main__':
    unittest.main()
