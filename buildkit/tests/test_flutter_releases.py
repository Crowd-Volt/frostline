"""Which release of Flutter a project gets, which folder is the app, and how a newer release gets its sums. No network, no Flutter."""
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import time
import urllib.request
from unittest.mock import patch

from support import ROOT, Case, unittest
from test_flutter import COMMIT, ENGINE, Flutter, flb, lock, packed

import listen
from flutter import pin_release, releases


class WhichRelease(Flutter):
    def of(self, dart='^3.4.0', flutter='', day=None, locked=None, **files):
        root = self.project(dart=dart, flutter=flutter, **files)
        if locked:
            self.file(root / 'pubspec.lock', locked)
        with patch.object(releases, 'last_change', return_value=day):
            return releases.choose(root)

    def test_the_one_that_it_names(self):
        fvm = self.file('app/.fvmrc', '{"flutter": "3.24.1"}')
        self.assertEqual(self.of(locked=lock('3.24.5')), ('3.24.1', 'the project names it'))
        got, why = self.of(locked=lock('3.38.10', '3.38.0'))
        self.assertEqual((got, why), ('3.38.10', 'its pubspec.lock was written by Flutter 3.38. The project names 3.24.1, but its pubspec.lock needs 3.38.0 or newer'))
        fvm.unlink()
        (self.dir / 'app/pubspec.lock').unlink()
        self.assertEqual(self.of(flutter='3.22.1'), ('3.22.1', 'the project names it'))

    def test_the_places_of_a_name(self):
        root = self.project('repo/packages/one', flutter='>=3.0.0')
        (self.dir / 'repo/.git').mkdir()
        self.file('.flutter-version', '3.10.0')                     # above the repository: not the project's
        self.assertIsNone(releases.named(root))
        for name, text, want in (('.fvmrc', '{"flutter": "stable"}', None), ('.fvmrc', '[]', None), ('.fvmrc', '{', None), ('.fvmrc', '{"flutter": "3.47.8"}', '3.47.8'),
                                 ('.fvm/fvm_config.json', '{"flutterSdkVersion": "3.7.12"}', '3.7.12'), ('flutter-version.txt', '3.47.9\n', '3.47.9'), ('.flutter-version', 'beta', None)):
            with self.subTest(name=name, text=text):
                made = self.file('repo/' + name, text)
                self.assertEqual(releases.named(root), want)
                made.unlink()

    def test_flutter_as_a_submodule_that_is_not_checked_out(self):
        root, commit = self.project(), releases.held()['releases']['3.41.9']['commit']
        subprocess.run(['git', 'init', '-q', str(root)], check=True)
        text = '[submodule "toolkit"]\n path = vendor/toolkit\n url = https://github.com/%s.git\n'
        self.file(root / '.gitmodules', text % 'flutter/flutter')
        subprocess.run(['git', '-C', str(root), 'update-index', '--add', '--cacheinfo', '160000,%s,vendor/toolkit' % commit], check=True)
        self.assertEqual(releases.choose(root), ('3.41.9', 'the project names it'))
        self.file(root / '.gitmodules', text % 'someone/other')
        self.assertIsNone(releases.submodule(root))

    def test_a_projects_own_git_settings_run_nothing(self):
        root, program = self.project('repo/app'), self.stand_in(self.dir / 'program')
        repository = root.parent

        def git(*words, **more):
            return subprocess.run(['git', '-C', str(repository), '-c', 'user.name=t', '-c', 'user.email=t@t', *words], check=True, capture_output=True, text=True, **more).stdout.strip()
        git('init', '-q')
        self.file(repository / '.gitattributes', '*.yaml filter=mine\n')
        git('add', '.')
        git('commit', '-qm', 'x')
        signed = 'tree %s\nauthor t <t@t> 1700000000 +0000\ncommitter t <t@t> 1700000000 +0000\ngpgsig -----BEGIN PGP SIGNATURE-----\n \n abcd\n -----END PGP SIGNATURE-----\n\nx\n'
        git('update-ref', 'HEAD', git('hash-object', '-t', 'commit', '-w', '--stdin', input=signed % git('rev-parse', 'HEAD^{tree}')))
        for key, value in {'core.fsmonitor': program, 'log.showSignature': 'true', 'gpg.program': program, 'filter.mine.clean': program}.items():
            git('config', key, str(value))
        self.assertEqual(releases.last_change(root), '2023-11-14')
        self.assertIn('app/pubspec.yaml', releases.git(repository, 'ls-files', '--stage'))
        os.utime(root / 'pubspec.yaml', (1000, 1000))                # Git reads the file again, and here that means through the filter
        releases.git(root, 'status')
        self.assertEqual(self.said(program), [])

    def test_the_day_of_the_last_change(self):
        """in a clone with --depth and in a second work tree too, and none without a commit or a repository"""
        root = self.project('repo/app')

        def git(*words, day='2024-05-06'):
            subprocess.run(['git', '-C', str(root), '-c', 'user.name=t', '-c', 'user.email=t@t', *map(str, words)], check=True, capture_output=True, env=dict(os.environ, GIT_COMMITTER_DATE=day + 'T12:00:00Z'))
        self.assertIsNone(releases.last_change(root))
        git('init', '-q', root.parent)
        self.assertIsNone(releases.last_change(root))
        git('add', '.')
        git('commit', '-qm', 'x')
        git('commit', '-qm', 'y', '--allow-empty', day='2024-07-08')
        self.assertEqual(releases.last_change(root), '2024-05-06')
        with patch.dict(os.environ, GIT_DIR=str(self.dir), GIT_INDEX_FILE='none'):      # flb that a hook of Git's starts
            self.assertEqual(releases.last_change(root), '2024-05-06')
        git('worktree', 'add', '-q', '--detach', self.dir / 'second')
        self.assertEqual(releases.last_change(self.dir / 'second/app'), '2024-05-06')
        git('clone', '-q', '--depth', 1, root.parent.as_uri(), self.dir / 'short')
        self.assertEqual(releases.last_change(self.dir / 'short/app'), '2024-07-08', 'all that such a clone knows')

    def test_the_lock_file_shows_the_line_that_wrote_it(self):
        for version in releases.held()['releases']:
            line = releases.line_of(version)
            if line not in ('3.29', '3.32'):                    # these two fix the same versions: the next test
                with self.subTest(version):
                    got, why = self.of(dart='>=2.12.0 <4.0.0', locked=lock(version, '2.5.0'))
                    self.assertEqual((releases.line_of(got), why), (line, 'its pubspec.lock was written by Flutter ' + line))
        self.assertEqual(self.of(locked=lock('3.24.5', meta='9.9.9')), ('3.24.5', 'its pubspec.lock was written by Flutter 3.24'), 'one package that an override moved')
        self.assertEqual(self.of(locked=lock('3.24.1'))[0], '3.24.5', 'the newest of the line')
        self.assertIn('GUESS', self.of(locked=lock('3.24.5', meta='9.9.9', characters='9.9.9', collection='9.9.9'), day='2024-10-02')[1], 'less than 0.7 of them')

    def test_the_release_that_the_projects_own_checks_take(self):
        checks, steps = 'app/.github/workflows/%s', '    - uses: subosito/flutter-action@v2\n      with:\n        flutter-version: %s\n'
        lock_of = 'its pubspec.lock was written by Flutter 3.24'
        named = ', and the workflows of its repository take %s'
        for texts, locked, want, why in (
                ((steps % "'3.24.1'",), '3.24.0', '3.24.1', lock_of + named % '3.24.1'),
                (('env:\n  FLUTTER_VERSION: "3.24.1"   # pinned\n' + steps % '${{ env.FLUTTER_VERSION }}', steps % '3.24.1'), '3.24.0', '3.24.1', lock_of + named % '3.24.1'),
                ((steps % '3.24.1', steps % '3.19.6'), '3.24.0', '3.24.1', lock_of + named % '3.24.1'),             # the other one is not of this line
                ((steps % '3.24.1', steps % '3.24.3'), '3.24.5', '3.24.5', lock_of),                               # two: no answer
                ((steps % '3.24.x', '#        flutter-version: 3.24.1\n'), '3.24.5', '3.24.5', lock_of),
                ((steps % '3.24.1',), '3.24.5', '3.24.5', lock_of),                                                # the lock needs a newer Dart
                ((steps % '3.24.99',), '3.24.5', '3.24.5', lock_of),                                               # never stable
                ((steps % '3.32.1',), '3.29.3', '3.32.1', 'its pubspec.lock was written by Flutter 3.29 or 3.32, which fix the same versions' + named % '3.32.1'),
                ((steps % '3.27.1',), None, '3.27.1', 'the workflows of its repository take it'),
                ((steps % '3.10.6',), None, '3.24.5', None)):                                                      # older than what the project asks for
            for index, text in enumerate(texts):
                self.file(checks % ('%d.yml' % index), text)
            with self.subTest(texts=texts, locked=locked):
                root = self.dir / 'app'
                (root / '.git').mkdir(exist_ok=True)
                (root / 'pubspec.lock').unlink(missing_ok=True)
                got, said = self.of(dart='^3.4.0', day='2024-10-02', locked=locked and lock(locked, '3.0.0'))
                self.assertEqual(got, want, said)
                self.assertEqual(said, why) if why else self.assertIn('GUESS', said)
            for index in range(len(texts)):
                (self.dir / (checks % ('%d.yml' % index))).unlink()

    def test_two_lines_that_fix_the_same_versions(self):
        both = 'its pubspec.lock was written by Flutter 3.29 or 3.32, which fix the same versions'
        for day, line in (('2025-03-20', '3.29'), ('2025-08-01', '3.32'), ('2025-12-01', '3.32'), (None, '3.29'), ('2020-01-01', '3.29')):
            got, why = self.of(locked=lock('3.29.3'), day=day)
            self.assertEqual((releases.line_of(got), why), (line, both), day)
        self.assertEqual(self.of(locked=lock('3.32.8'))[0], '3.32.8', '3.29 has not the Dart that it needs')

    def test_the_intl_of_a_project_shows_which_release_can_build_it(self):
        """flutter_localizations fixes the version of intl, and `pub get` refuses a project that asks for another one."""
        def of(intl, more='', uses='  flutter_localizations:\n    sdk: flutter\n', **words):
            root = self.project(dart='>=3.3.0 <4.0.0')
            path = root / 'pubspec.yaml'
            path.write_text(re.sub(r'(?m)^dependencies:\n', lambda found: found[0] + uses + '  intl: %s\n' % intl, path.read_text()) + more)
            self.file(root / 'pubspec.lock', words.get('locked', ''))
            with patch.object(releases, 'last_change', return_value=words.get('day')):
                return releases.choose(root)
        self.assertEqual(of('^0.20.2', locked=lock('3.29.3')), ('3.32.8', 'its pubspec.lock was written by Flutter 3.32'))
        self.assertEqual(of('^0.19.0', locked=lock('3.29.3'))[0], '3.29.3')
        for intl, line in (('0.20.2', '3.44'), ('"0.20.2"', '3.44'), ('^0.20.2', '3.50'), ('^0.20.3', '3.50'), ("'>=0.19.0 <0.20.0'", '3.29'), ('any', '3.50'), ('^9.0.0', '3.50')):
            got, why = of(intl, day='2027-06-01')
            self.assertEqual((releases.line_of(got), 'GUESS' in why), (line, True), intl)
        self.assertEqual(releases.line_of(of('0.20.2', uses='', day='2027-06-01')[0]), '3.50', 'without flutter_localizations any version goes')
        self.assertEqual(releases.line_of(of('0.20.2', '\ndependency_overrides:\n  intl: 0.19.0\n', day='2027-06-01')[0]), '3.50', 'an override goes over it')

    def test_a_guess_says_that_it_is_one(self):
        for day, line, because in (('2024-10-02', '3.24', 'It was current when pubspec.yaml was last changed (2024-10-02)'), ('2024-08-20', '3.22', 'It was current'),
                                   ('2019-01-01', '3.22', 'It is the oldest that has what pubspec.yaml asks for'), (None, '3.22', 'It is the oldest')):
            got, why = self.of(day=day)
            self.assertEqual(releases.line_of(got), line, day)
            for words in ('this is a GUESS', because, '--flutter X.Y.Z', '.fvmrc'):
                self.assertIn(words, why)
        self.assertEqual(releases.line_of(self.of(dart='^3.6.0', day='2024-10-02')[0]), '3.27', 'never older than what it asks for')
        self.assertEqual(releases.line_of(self.of(dart='>=2.12.0 <4.0.0')[0]), '2.8', 'without a day the oldest')
        self.assertEqual(releases.line_of(self.of(flutter='>=3.35.0', day='2024-10-02')[0]), '3.35')
        self.assertIn('GUESS', self.of(locked='packages:\n  meta:\n    dependency: transitive\n    version: "1.15.0"\n', day='2024-10-02')[1], 'one package shows nothing')

    def test_a_lock_file_from_before_every_release_here_takes_the_oldest(self):
        old = dict(collection='1.14.11', matcher='0.12.6', meta='1.1.8', test_api='0.2.11', vector_math='2.0.8', characters='1.0.0')
        got, why = self.of(dart='>=2.4.0 <3.0.0', locked=lock('2.8.1', '1.12.13', **old), day='2024-09-19')
        self.assertEqual(releases.line_of(got), '2.8')
        self.assertIn('because pubspec.lock is from a still older one', why)
        self.assertEqual(releases.line_of(self.of(dart='>=2.4.0 <3.0.0', locked=lock('2.8.1', '1.12.13', **dict(old, meta='1.9.1')), day='2024-09-19')[0]), '3.7', 'one that is newer: the day decides')

    def test_what_a_project_asks_for(self):
        self.of(dart='>=2.12.0 <3.0.0')
        self.assertIsNone(releases.asked(self.dir / 'app')['below'], 'Dart 3 takes a package with null safety that says this')
        self.assertEqual(self.of(dart='>=2.7.0 <3.0.0', day='2024-10-02')[0], '3.7.12', 'one from before null safety gets the newest with Dart 2, whatever the day')
        with self.assertRaisesRegex(listen.Fail, r'Dart 2.7.0 or newer, and a Dart below 2.12.0; flb knows Flutter 2.8.0 to .*none of them fits. --flutter'):
            self.of(dart='>=2.7.0 <2.12.0')
        with self.assertRaisesRegex(listen.Fail, 'none of them fits'):
            self.of(dart='^9.0.0')

    def test_a_release_that_was_never_stable(self):
        with self.assertRaisesRegex(listen.Fail, r'main or beta channel \(flutter: >=3\.50\.0-1\.0\.pre-219\).*--flutter X'):
            self.of(flutter='>=3.50.0-1.0.pre-219')

    def test_a_member_of_a_workspace_has_the_lock_above_it(self):
        member = self.dir / 'repo/apps/one'
        (self.dir / 'repo/.git').mkdir(parents=True)
        self.file('repo/pubspec.lock', lock('3.27.4'))
        for text, want in (('resolution: workspace\n', lock('3.27.4')), ('', '')):
            self.file(member / 'pubspec.yaml', 'name: x\n%senvironment:\n  sdk: ^3.5.0\n' % text)
            self.assertEqual(releases.lock(member), want)

    def test_the_list(self):
        known = releases.held()
        self.assertEqual({one['engine'] for one in known['releases'].values()}, set(known['engines']))
        for version, one in known['releases'].items():
            self.assertRegex(' '.join((version, one['commit'], one['engine'], one['dart'], one['date'], one['intl'])), r'^\d+\.\d+\.\d+ [0-9a-f]{40} [0-9a-f]{40} [23]\.\d+\.\d+ 202\d-\d\d-\d\d \^?0\.\d+\.\d+$')
            self.assertGreaterEqual(len(one['fixes']), 3)
        may_lack = {known['archives'].index(name) for name in ('flutter_gpu.zip', 'engine_stamp.json', 'linux-x64/artifacts.zip')}
        for engine, sums in known['engines'].items():
            self.assertEqual(len(sums), len(known['archives']))
            for index, one in enumerate(sums):
                self.assertTrue(re.fullmatch('[0-9a-f]{64}', one or '') or (one is None and index in may_lack), (engine, index))
        self.assertEqual(pin_release.text(known), releases.LIST.read_text(), 'pin_release.py writes the same file')


    def test_what_is_fetched_is_in_the_notice(self):
        notice, kinds = (ROOT / 'NOTICE').read_text().partition('FETCHED BY flb')[2], {'fonts': 'Fonts, from', 'gradle-wrapper': "Gradle's wrapper, from"}
        for path in releases.held()['others']:
            kind = next((one for one in path.split('/') if one in kinds), None)
            self.assertIn(kinds.get(kind, 'a new kind of file: ' + path), notice)

    def test_the_page_names_the_program_of_the_installed_tools(self):
        """setup.sh copies swb into the kit, and flb reads the list there: a release that is added in the checkout is not known to it"""
        self.assertIn('`python3 ~/buildkit-tc/swb/flutter/pin_release.py X.Y.Z`', (ROOT / 'docs/flutter.md').read_text())


class LongFiles(unittest.TestCase):
    """flb reads every pubspec.yaml below a folder. One pattern for a whole block ran for minutes over a few dozen lines without the entry."""
    def test_long_blocks_without_the_entry(self):
        packages = ''.join('  dep%d:   ^1.0.%d   \n  \n' % (one, one) for one in range(5000))
        values = ''.join('    key%d:   value  %d   x\n' % (one, one) for one in range(5000))

        def app_in(text):
            return releases.in_block(text, 'dependencies', releases.IS_APP, blank_lines=True)

        def name_in(text):
            return releases.in_block(text, 'environment', releases.NAMES, blank_lines=False)
        began = time.monotonic()
        self.assertIsNone(app_in('name: x\ndependencies:\n' + packages + 'dev_dependencies:\n  test: any\n'))
        self.assertIsNone(name_in('environment:\n' + values + 'name: x\n'))
        self.assertTrue(app_in('dependencies:\n' + packages + '  flutter:\n    sdk: flutter\n'))
        for blank in ('\n', ' \n', '\r\n', '\t\n\n'):              # every empty line is a place where the block may begin
            self.assertIsNone(app_in('dependencies:' + blank * 20000 + 'name: x\n'))
            self.assertIsNone(name_in('environment:' + blank * 20000 + 'name: x\n'))
            self.assertTrue(app_in('dependencies:' + blank * 20000 + '  flutter:\n    sdk: flutter\n'))
        self.assertLess(time.monotonic() - began, 10)
        self.assertEqual(name_in('environment:\n\n  flutter: 3.1.0\n')[1], '3.1.0')


class WhichProject(Flutter):
    def test_an_app(self):
        root = self.project()
        (root / 'ios/Runner.xcworkspace').mkdir()
        self.file(root / 'ios/Podfile')
        for path in ('', 'ios', 'ios/Runner.xcodeproj', 'ios/Runner.xcworkspace'):
            with self.subTest(path):
                self.assertEqual(flb.kind_of(root / path), ('flutter', root))

    def test_what_is_none(self):
        with self.assertRaisesRegex(flb.Fail, 'has no folder ios.*flutter create --platforms ios'):
            flb.kind_of(self.project('no', ios=False))
        package = self.project('package')
        for text in ('name: x\ndependencies:\n  http: any\n', 'name: x\ndependencies:\n  meta: any\ndev_dependencies:\n  flutter_test:\n    sdk: flutter\n'):
            self.file(package / 'pubspec.yaml', text)
            with self.assertRaisesRegex(flb.Fail, 'holds no Xcode project itself.*ios/Runner.xcodeproj'):
                flb.kind_of(package)

    def test_a_repository_with_an_app_below(self):
        self.file('repo/pubspec.yaml', 'name: all\nworkspace:\n  - apps/one\n')
        self.project('repo/apps/one')
        with self.assertRaisesRegex(flb.Fail, 'is no Flutter app itself.*: apps/one$'):
            flb.kind_of(self.dir / 'repo')


class Pinning(Case):
    """pin_release.py: what a release is, read once from Flutter's own places"""
    def setUp(self):
        super().setUp()
        self.list = self.file('releases.json', json.dumps({'about': 'x', 'archives': ['a.zip', 'flutter_gpu.zip', pin_release.X64], 'engines': {}, 'others': {}, 'releases': {}}))
        self.data, self.commit, self.shaders = b'archive', COMMIT, None
        self.rows = [dict(channel=channel, version=version, dart_sdk_version='3.5.4 (build 3.5.4)', release_date=day) for channel, version, day in (
            ('stable', '3.24.5', '2024-11-14T1'), ('stable', '3.24.5', '2024-11-13T9'), ('beta', '3.25.0', '2024-11-20'), ('stable', '3.9.0', '2023-01-01'), ('stable', '3.24.0-1.0.pre', '2024-01-01'))]

    def read(self, url):
        if url.endswith('releases_linux.json'):
            return json.dumps(dict(releases=self.rows))
        self.assertIn(self.commit, url)
        if url.endswith('engine.version'):
            return ENGINE + '\n'
        if url.endswith('.version'):
            return 'shared/%s\n' % url.rsplit('/', 1)[1]
        if 'packages/flutter_localizations/' in url:
            return 'dependencies:\n  flutter:\n    sdk: flutter\n  intl: 0.19.0\n'
        return 'dependencies:\n  meta: 1.15.0\n  characters: "1.3.0"\n  sky_engine:\n    sdk: flutter\n' if 'packages/flutter/' in url else 'dependencies:\n  test_api: 0.7.2 # fixed\n  meta: 1.15.0\n  boolean_selector: 2.1.1\n'

    def pin(self, *words):
        with patch.multiple(pin_release, read=self.read, shaders=lambda engine: self.shaders, digest=lambda path, may_lack=False: None if may_lack else hashlib.sha256(self.data + path.encode()).hexdigest(),
                            tags=lambda: {row['version']: self.commit for row in self.rows}), patch.object(sys, 'argv', ['pin_release.py', *words, '--list', str(self.list)]), patch('sys.stdout', io.StringIO()):
            pin_release.main()
        return json.loads(self.list.read_text())

    def test_a_release_is_added_once(self):
        found = self.pin('--since', '3.10')
        self.assertEqual(found['releases'], {'3.24.5': {'commit': COMMIT, 'engine': ENGINE, 'dart': '3.5.4', 'date': '2024-11-13', 'intl': '0.19.0', 'fixes': {'characters': '1.3.0', 'meta': '1.15.0', 'test_api': '0.7.2'}}})
        self.assertEqual([bool(one) for one in found['engines'][ENGINE]], [True, False, False])
        self.assertEqual(sorted(found['others']), ['shared/gradle_wrapper.version', 'shared/material_fonts.version'])
        before = self.list.read_text()
        self.pin('3.24.5')
        self.assertEqual(self.list.read_text(), before)
        for version in ('3.25.0', '3.24.9'):
            with self.assertRaisesRegex(SystemExit, 'not among Flutter.s stable releases: ' + version):
                self.pin(version)

    def test_one_that_is_another_since_stays_as_it_was(self):
        self.pin('3.24.5')
        before = self.list.read_text()
        for name, value in (('data', b'other'), ('commit', 'd' * 40)):
            with self.subTest(name), patch.object(self, name, value), self.assertRaisesRegex(SystemExit, 'it is not what releases.json has, which stays as it was: 3.24.5'):
                self.pin('3.24.5')
            self.assertEqual(self.list.read_text(), before)

    def test_the_files_of_the_shader_compiler(self):
        self.shaders = '1' * 64
        self.assertEqual(self.pin('3.9.0')['engines'][ENGINE][2], '1' * 64)
        self.list.write_text(json.dumps(dict(json.loads(self.list.read_text()), engines={}, releases={})))
        self.assertIsNone(self.pin('3.24.5')['engines'][ENGINE][2], 'from 3.10 on the archive for arm64 has them')
        x64 = packed(impellerc='', shader_lib__a='')
        for what, arm, other, want in (('3.7', packed(impellerc=''), x64, hashlib.sha256(x64).hexdigest()), ('3.10', x64, x64, None), ('3.3', packed(impellerc=''), packed(impellerc=''), None), ('3.0', packed(more=''), packed(more=''), None)):
            with self.subTest(what), patch.object(urllib.request, 'urlopen', lambda url, timeout, arm=arm, other=other: io.BytesIO(arm if 'arm64' in url else other)):
                self.assertEqual(pin_release.shaders(ENGINE), want)

    def test_the_commit_of_a_tag(self):
        said = '1111\trefs/tags/3.24.5\n2222\trefs/tags/3.24.5^{}\n3333\trefs/tags/3.27.4\n'
        with patch.object(subprocess, 'run', return_value=unittest.mock.Mock(stdout=said)):
            self.assertEqual(pin_release.tags(), {'3.24.5': '2222', '3.27.4': '3333'})


if __name__ == '__main__':
    unittest.main()
