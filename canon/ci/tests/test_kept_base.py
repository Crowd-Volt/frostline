"""The preview's kept base (keep-base): one input changed alone is another name, only a whole and right bundle is taken, and the job
never stops for it. Runs the action's own scripts against a fake frostline whose flow passes."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT / 'review/preview'), str(ROOT / 'review')]
import diff  # noqa: E402

REV, OTHER = 'a' * 40, 'b' * 40
FROSTLINE = r'''#!/bin/bash
echo "$*" >> "$FAKE_LOG"
case "$1 ${2:-}" in
  "version --json") echo "{\"version\":\"9.9.9\",\"kit_content\":\"${FAKE_KIT-k1}\",\"ok\":true}" ;;
  "status --json") echo "{\"shared_cache\":{\"ready\":true},\"device_type\":{\"name\":\"iPhone 17\"}}" ;;
  "device types") echo '{"types":[{"id":"iphone-17","name":"iPhone 17"},{"id":"ipad-a16","name":"iPad (A16)"},{"id":"iphone-duo","name":"iPhone Duo (open)","requires_runtime":"27.1"}]}' ;;
  "up "*) [[ ${FAKE_NO_START:-} != "$2" ]] || exit 1; echo "$2" > "$FAKE_LOG.up" ;;
  "test flow")
    prev=; for a in "$@"; do [[ $prev == --output ]] && out=$a; prev=$a; done
    exec python3 -I "$(dirname "$0")/fake-flow" "$out" "$(cat "$FAKE_LOG.up")" ;;
esac
exit 0
'''
# a flow of three steps whose one state shows the text FAKE_SHOWS (the head's: "HEAD"), as `frostline test flow --observe` leaves it
FLOW = r'''
import json, os, pathlib, sys
out, app = pathlib.Path(sys.argv[1]), sys.argv[2]
(out / 'observe').mkdir(parents=True)
broken = os.environ.get('FAKE_BREAKS') == app
steps = [{'n': '1', 'cmd': 'launchApp', 'arg': None, 'status': 'passed'}, {'n': '2', 'cmd': 'waitForAnimationToEnd', 'arg': None, 'status': 'passed'},
         {'n': '3', 'cmd': 'takeScreenshot', 'arg': 'launch', 'status': 'failed' if broken else 'passed'}]
(out / 'report.json').write_text(json.dumps({'ok': not broken, 'name': 'Launch', 'appId': 'com.example.app', 'file': '/somewhere/flow.yaml', 'steps': steps}))
(out / 'launch.png').write_bytes(b'\x89PNG\r\n\x1a\n' + b'\0\0\0\rIHDR' + (1206).to_bytes(4, 'big') + (2622).to_bytes(4, 'big'))
text = 'HEAD' if app == 'preview-head' else os.environ.get('FAKE_SHOWS', 'BASE')
if not os.environ.get('FAKE_NO_TREE'):
    (out / 'observe/003.json').write_text(json.dumps({'w': 402, 'h': 874, 'rows': [{'label': text, 'role': 'text', 'c': [100, 300], 'f': [50, 290, 100, 20]}]}))
sys.exit(broken)
'''
FFMPEG = '#!/bin/bash\nif [[ ${!#} == - ]]; then head -c 72 /dev/zero; else echo picture > "${!#}"; fi\n'


class Case(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.bin = self.root / 'bin'
        self.bin.mkdir()
        for name, text in (('frostline', FROSTLINE), ('ffmpeg', FFMPEG), ('fake-flow', FLOW), ('sudo', '#!/bin/bash\nexit 1\n')):
            (self.bin / name).write_text(text)
            (self.bin / name).chmod(0o755)
        self.apps = {}
        for side in ('base', 'head'):
            app = self.root / side / 'A.app'
            app.mkdir(parents=True)
            (app / 'Info.plist').write_text('<?xml version="1.0"?><plist version="1.0"><dict><key>CFBundleIdentifier</key><string>com.example.app</string></dict></plist>')
            (app / 'A').write_text('program')
            (app / 'link').symlink_to('A')
            self.apps[side] = app
        self.flow = self.root / 'flows' / 'flow.yaml'
        self.flow.parent.mkdir()
        self.flow.write_text('appId: com.example.app\n---\n- launchApp\n- waitForAnimationToEnd\n- takeScreenshot: launch\n')
        self.kept = self.root / 'kept'

    def env(self, **more: str) -> dict[str, str]:
        return {'PATH': '%s:%s' % (self.bin, os.environ['PATH']), 'HOME': str(self.root / 'the-runners-home'), 'RUNNER_TEMP': str(self.root), 'TZ': 'UTC',
                'FAKE_LOG': str(self.root / 'log'), **more}

    def tool(self, *args: object, root: Path = ROOT, **more: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run([sys.executable, '-I', str(root / 'canon/ci/action/kept_base.py'), *map(str, args)], env=self.env(**more), text=True, capture_output=True)

    def name(self, *up: str, rev: str = REV, app: Path | None = None, forward: tuple[str, ...] = (), data: str = 'fixtures', root: Path = ROOT, **more: str) -> str:
        r = self.tool('name', '--revision', rev, '--app', app or self.apps['base'], '--flow', self.flow, *[w for f in forward for w in ('--forward', f)],
                      '--data', data, '--', *(up or ('--status-bar-941', '--device-type', 'iphone-17')), root=root, **more)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertRegex(r.stdout, r'^[0-9a-f]{64}\n$')
        return r.stdout.strip()


class Name(Case):
    def test_each_input_changed_alone_is_another_name(self) -> None:
        first = self.name()
        self.assertEqual(self.name(), first)
        self.assertEqual(self.name(FROSTLINE_DEVICE='pv-1'), first)   # the runner's name for the device says nothing of what it shows
        seen = {'as it was': first}

        def other(what: str, name: str) -> None:
            self.assertNotIn(name, seen.values(), what)
            seen[what] = name
        other('commit', self.name(rev=OTHER))
        other('device', self.name('--status-bar-941', '--device-type', 'ipad-a16'))
        other('no device named', self.name('--status-bar-941'))
        other('status bar', self.name('--device-type', 'iphone-17'))
        other('text size', self.name('--status-bar-941', '--device-type', 'iphone-17', '--text-size', 'large'))
        other('port', self.name(forward=('3000',)))
        other('ports', self.name(forward=('3000', '4000')))
        other('before-flow', self.name(FL_BEFORE_FLOW='node seed.mjs'))
        other('data', self.name(data='fixtures 2'))
        other('kit of the same version', self.name(FAKE_KIT='k2'))
        other("Frostline's own switch", self.name(FROSTLINE_CPU_BUDGET='2'))
        core = [k for k in json.loads((ROOT / 'canon/stack/tools/verbs.json').read_text())['env_keep'] if k.startswith('DARLING')]
        self.assertIn('DARLING_NETPATH', core)
        for switch in core:
            other(switch, self.name(**{switch: '0'}))
            other(switch + ', another value', self.name(**{switch: '1'}))
        other('time zone', self.name(TZ='Asia/Tokyo'))
        app = self.apps['base']

        def changed(what: str, do, undo) -> None:
            do()
            other(what, self.name())
            undo()
            self.assertEqual(self.name(), first, what)
        changed("app's program", lambda: (app / 'A').write_text('Program'), lambda: (app / 'A').write_text('program'))
        changed("app's new file", lambda: (app / 'B').write_text(''), lambda: (app / 'B').unlink())
        changed("app's file not runnable", lambda: (app / 'A').chmod(0o755), lambda: (app / 'A').chmod(0o644))
        changed("app's link", lambda: ((app / 'link').unlink(), (app / 'link').symlink_to('B')), lambda: ((app / 'link').unlink(), (app / 'link').symlink_to('A')))
        text = self.flow.read_text()
        changed('flow', lambda: self.flow.write_text(text + '- back\n'), lambda: self.flow.write_text(text))
        self.assertEqual(len(seen), 18 + 2 * len(core))

    def test_a_script_of_the_preview_changed_alone_is_another_name(self) -> None:
        root = self.root / 'checkout'
        for part in ('canon/ci/action', 'review', 'preview'):
            shutil.copytree(ROOT / part, root / part, ignore=shutil.ignore_patterns('__pycache__', 'tests'))
        first = self.name(root=root)
        self.assertEqual(first, self.name())   # where the checkout lies, and its tests, do not count
        for script in ('canon/ci/action/preview.sh', 'canon/ci/action/forward.py', 'review/capture.py', 'review/pack.py', 'preview/action.yml'):
            with self.subTest(script=script):
                was = (root / script).read_bytes()
                (root / script).write_bytes(was + b'\n')
                self.assertNotEqual(self.name(root=root), first)
                (root / script).write_bytes(was)
        self.assertEqual(self.name(root=root), first)

    def test_the_other_files_a_flow_can_read_count(self) -> None:
        beside = self.flow.with_name('login.yaml')
        beside.write_text('- tapOn: A\n')
        alone = self.name()
        beside.write_text('- tapOn: B\n')
        self.assertEqual(self.name(), alone)   # this flow runs no other
        self.flow.write_text(self.flow.read_text() + '- runFlow: login.yaml\n')
        with_b = self.name()
        beside.write_text('- tapOn: A\n')
        self.assertNotEqual(self.name(), with_b)
        folder = self.root / 'flows' / '.maestro'   # Frostline brings a .maestro folder whole
        folder.mkdir()
        self.flow = shutil.copy(self.flow, folder / 'flow.yaml')
        (folder / 'x.yaml').write_text('- tapOn: A\n')
        a = self.name()
        (folder / 'x.yaml').write_text('- tapOn: B\n')
        self.assertNotEqual(self.name(), a)

    def test_a_flow_that_reads_the_runner_has_no_name(self) -> None:
        for text in ('${PASSWORD}', 'x ${ "}" + PASSWORD }', "${output.a + (PASSWORD)}", '${PASSWORD'):
            with self.subTest(text=text):
                self.flow.write_text('---\n- inputText: %s\n' % text)
                r = self.tool('name', '--revision', REV, '--app', self.apps['base'], '--flow', self.flow, PASSWORD='hunter2')
                self.assertEqual((r.returncode, r.stdout), (3, ''))
                self.assertEqual(r.stderr, "flow.yaml reads the runner's own PASSWORD\n")
        self.flow.write_text('env:\n  WORD: a\n---\n- inputText: ${WORD}\n')   # the flow's own
        self.assertTrue(self.name())
        self.flow.write_text('---\n- runFlow: login.yaml\n')
        self.flow.with_name('login.yaml').write_text('- inputText: ${PASSWORD}\n')
        r = self.tool('name', '--revision', REV, '--app', self.apps['base'], '--flow', self.flow, PASSWORD='hunter2')
        self.assertEqual((r.returncode, r.stderr), (3, "login.yaml reads the runner's own PASSWORD\n"))

    def test_a_server_of_the_job_needs_a_name_for_its_data(self) -> None:
        base = ('name', '--revision', REV, '--app', self.apps['base'], '--flow', self.flow)
        for more, env, what in ((('--forward', '3000'), {}, 'forward'), ((), {'FL_BEFORE_FLOW': 'node seed.mjs'}, 'before-flow')):
            for data in ('', 'true'):
                with self.subTest(what=what, data=data):
                    r = self.tool(*base, *more, '--data', data, **env)
                    self.assertEqual((r.returncode, r.stdout), (3, ''))
                    self.assertEqual(r.stderr, 'the app talks to a server of this job (%s), and keep-base does not name its data\n' % what)
            self.assertEqual(self.tool(*base, *more, '--data', '3f2a', **env).returncode, 0)
        self.assertEqual(self.tool(*base, '--data', 'true').returncode, 0)

    def test_what_is_not_known_has_no_name(self) -> None:
        for given, env, why in ((dict(rev='main'), {}, 'no commit'), (dict(rev=''), {}, 'no commit'), ({}, {'FAKE_KIT': ''}, 'content')):
            with self.subTest(why=why):
                r = self.tool('name', '--revision=' + given.get('rev', REV), '--app', self.apps['base'], '--flow', self.flow, **env)
                self.assertEqual((r.returncode, r.stdout), (3, ''))
                self.assertIn(why, r.stderr)

    def test_a_device_with_an_ios_of_the_runner_s_choice_has_no_name(self) -> None:
        for device in ('iphone-duo', 'iPhone Duo (open)'):
            r = self.tool('name', '--revision', REV, '--app', self.apps['base'], '--flow', self.flow, '--', '--status-bar-941', '--device-type', device)
            self.assertEqual((r.returncode, r.stderr), (3, "iphone-duo runs an iOS that is not the kit's own\n"))

    def event(self, head: object = 'some/app', base: object = 'some/app') -> str:
        path = self.root / 'event.json'
        path.write_text(json.dumps({'pull_request': {'head': {'repo': None if head is None else {'full_name': head}}, 'base': {'repo': None if base is None else {'full_name': base}}}}))
        return str(path)

    def test_a_run_after_the_merge_or_without_a_pull_request_s_own_ref_keeps_nothing(self) -> None:
        given = dict(GITHUB_JOB='preview', FL_BASE_REV=REV, GITHUB_EVENT_NAME='pull_request', GITHUB_EVENT_PATH=self.event())
        self.assertIn('key=', self.tool('where', GITHUB_REF='refs/pull/7/merge', **given).stdout)
        for ref in ('refs/heads/main', 'refs/heads/refs/pull/7/merge', 'refs/pull/7/head', 'refs/pull/7/merge2', 'refs/pull//merge', 'refs/tags/v1', ''):
            with self.subTest(ref=ref):
                r = self.tool('where', GITHUB_REF=ref, **given)
                self.assertEqual((r.returncode, r.stdout), (3, ''))
                self.assertIn('not the run of an open pull request', r.stderr)

    def test_a_pull_request_from_a_fork_keeps_nothing(self) -> None:
        given = dict(GITHUB_JOB='preview', FL_BASE_REV=REV, GITHUB_EVENT_NAME='pull_request', GITHUB_REF='refs/pull/7/merge')
        for head, base in (('stranger/app', 'some/app'), ('some/app', 'other/app'), (None, 'some/app'), (None, None), ('', '')):   # a fork that is gone has none
            with self.subTest(head=head, base=base):
                r = self.tool('where', GITHUB_EVENT_PATH=self.event(head, base), **given)
                self.assertEqual((r.returncode, r.stdout), (3, ''))
        self.assertEqual(self.tool('where', GITHUB_EVENT_PATH=self.event('stranger/app'), **given).stderr, 'the pull request comes from a fork\n')
        for path in ('', '/nowhere', str(self.flow)):
            self.assertEqual(self.tool('where', GITHUB_EVENT_PATH=path, **given).returncode, 3)

    def test_yes_is_no_name_for_the_data_and_no_keeps_nothing(self) -> None:
        base = ('name', '--revision', REV, '--app', self.apps['base'], '--flow', self.flow)
        given = dict(GITHUB_JOB='preview', FL_BASE_REV=REV, GITHUB_EVENT_NAME='pull_request', GITHUB_REF='refs/pull/7/merge', GITHUB_EVENT_PATH=self.event())
        plain = self.tool(*base, '--data', 'true').stdout
        for word in ('true', 'True', 'TRUE', 'yes', 'Yes', 'y', 'on', 'ON', '1', ' true '):
            with self.subTest(word=word):
                r = self.tool(*base, '--forward', '3000', '--data', word)
                self.assertEqual((r.returncode, r.stdout), (3, ''))
                self.assertIn('does not name its data', r.stderr)
                self.assertEqual(self.tool(*base, '--data', word).stdout, plain)
                self.assertIn('key=', self.tool('where', FL_KEPT_DATA=word, **given).stdout)
        for word in ('false', 'False', 'no', 'No', 'n', 'off', 'OFF', '0', '', ' '):
            with self.subTest(word=word):
                r = self.tool('where', FL_KEPT_DATA=word, **given)
                self.assertEqual((r.returncode, r.stdout, r.stderr), (0, '', ''))
                self.assertEqual(self.tool(*base, '--forward', '3000', '--data', word).returncode, 3)

    def test_only_a_pull_request_keeps(self) -> None:
        given = dict(GITHUB_JOB='pre view', FL_BASE_REV=REV, FL_ARTIFACT='one', GITHUB_REF='refs/pull/7/merge', GITHUB_EVENT_PATH=self.event())
        r = self.tool('where', GITHUB_EVENT_NAME='pull_request', **given)
        self.assertEqual(r.returncode, 0, r.stderr)
        folder, key = re.fullmatch(r'dir=(.*)\nkey=(.*)\n', r.stdout).groups()   # type: ignore[union-attr]
        self.assertTrue(folder.startswith(str(self.root) + '/'))
        self.assertRegex(key, r'^frostline-preview-base-1-pre-view-[0-9a-f]{12}-%s-$' % REV)
        self.assertNotIn(folder, self.tool('where', GITHUB_EVENT_NAME='pull_request', **{**given, 'FL_ARTIFACT': 'two'}).stdout)
        for event in ('pull_request_target', 'workflow_run', 'push', 'issue_comment', ''):
            with self.subTest(event=event):
                r = self.tool('where', GITHUB_EVENT_NAME=event, **given)
                self.assertEqual((r.returncode, r.stdout), (3, ''))
        self.assertEqual(self.tool('where', GITHUB_EVENT_NAME='pull_request', **{**given, 'FL_BASE_REV': 'main'}).returncode, 3)


class Preview(Case):
    checkout = ROOT

    def preview(self, ends: int = 0, **more: str) -> subprocess.CompletedProcess[str]:
        (self.root / 'log').write_text('')
        (self.root / 'output').write_text('')
        given = {'FL_BASE_APP': str(self.apps['base']), 'FL_HEAD_APP': str(self.apps['head']), 'FL_BASE_FLOW': str(self.flow), 'FL_HEAD_FLOW': str(self.flow),
                 'FL_BASE_REV': REV, 'FL_HEAD_REV': OTHER, 'FL_OUT': str(self.root / 'out'), 'FL_WORK': str(self.root / 'work'), 'GITHUB_OUTPUT': str(self.root / 'output'),
                 'FL_KEPT_DIR': str(self.kept), 'FL_KEPT_KEY': 'start-', 'FL_KEPT_DATA': 'true', 'GITHUB_RUN_ID': '51390532670', 'GITHUB_RUN_ATTEMPT': '2', 'RUNNER_NAME': 'the-runners-name', **more}
        r = subprocess.run(['bash', str(self.checkout / 'canon/ci/action/preview.sh')], env=self.env(**given), text=True, capture_output=True)
        self.assertEqual(r.returncode, ends, r.stderr)   # whatever the kept base is, the job never stops for it
        return r

    def ups(self) -> list[str]:
        return re.findall(r'^up (preview-\w+)', (self.root / 'log').read_text(), re.M)

    def key(self) -> str | None:
        return dict(x.split('=', 1) for x in (self.root / 'output').read_text().splitlines()).get('kept-key')

    def summary(self) -> str:
        return (self.root / 'out/page/summary.md').read_text().replace('\\', '')

    def first(self, **more: str) -> Path:
        """a run that keeps its base; the kept bundle's folder"""
        self.preview(**more)
        self.assertEqual(self.ups(), ['preview-base', 'preview-head'])
        self.assertRegex(self.key() or '', r'^start-[0-9a-f]{32}-51390532670-2$')
        self.assertNotIn('did not run', self.summary())
        [kept] = self.kept.iterdir()
        return kept

    def test_the_second_run_takes_the_base_and_says_so(self) -> None:
        kept = self.first()
        recorded = json.loads((kept / 'bundle.json').read_text())['created']
        said = json.loads((self.root / 'out/page/diff.json').read_text())
        r = self.preview(FAKE_SHOWS='never shown', GITHUB_RUN_ID='51393749587', FL_REPO_URL='https://github.com/some/app')
        self.assertEqual(self.ups(), ['preview-head'])
        self.assertNotIn('app add %s' % self.apps['base'], (self.root / 'log').read_text())
        self.assertIsNone(self.key())   # nothing new to keep
        words = ('The base did not run in this job. %%s of this pull request recorded its screens on %s at %s UTC, at commit %s, with the same app, '
                 'flow, device and Frostline.' % (recorded[:10], recorded[11:16], REV[:12]))
        run = 'https://github.com/some/app/actions/runs/51390532670'      # the run that recorded it, not the one that shows it
        self.assertIn(words % '[Run 51390532670](%s)' % run, self.summary())
        self.assertIn(words % '<a href="%s">Run 51390532670</a>' % run, (self.root / 'out/page/index.html').read_text())
        self.assertIn(words % 'Run 51390532670', json.loads((self.root / 'out/page/diff.json').read_text())['notes'])
        self.assertIn('::notice::keep-base: the base did not run in this job', r.stdout)
        again = json.loads((self.root / 'out/page/diff.json').read_text())
        self.assertEqual({k: again[k] for k in ('verdict', 'sentence', 'summary', 'states', 'base')}, {k: said[k] for k in ('verdict', 'sentence', 'summary', 'states', 'base')})
        self.assertEqual(said['verdict'], 'changed')
        times = json.loads((self.root / 'out/timings.json').read_text())
        self.assertIn('kept_base_s', times)
        self.assertNotIn('flow_base_s', times)
        self.assertIn('| Base: kept |', self.summary())

    def test_another_input_records_the_base_again(self) -> None:
        self.first()
        self.flow.write_text(self.flow.read_text() + '# a word more\n')
        self.preview(FAKE_SHOWS='BASE 2')
        self.assertEqual(self.ups(), ['preview-base', 'preview-head'])
        self.assertIn('BASE 2', json.dumps(json.loads((self.root / 'out/page/diff.json').read_text())['states']))
        self.assertIsNotNone(self.key())
        self.assertEqual(len(list(self.kept.iterdir())), 1)   # the older one goes

    def test_each_device_is_taken_alone_and_keeps_its_place(self) -> None:
        self.first(FL_DEVICE_TYPES='iphone-17')
        self.preview(FL_DEVICE_TYPES='ipad-a16, iphone-17')
        self.assertEqual(self.ups(), ['preview-base', 'preview-head', 'preview-head'])
        self.assertEqual(len(list(self.kept.iterdir())), 2)
        at = r'\(run 51390532670 recorded it on \d{4}-\d\d-\d\d at \d\d:\d\d UTC\)'
        end = 'Its screens were recorded by earlier runs of this pull request, at commit %s, with the same app' % REV[:12]
        self.assertRegex(self.summary(), 'The base did not run in this job on iphone-17 %s. %s' % (at, end))
        self.preview(FL_DEVICE_TYPES='ipad-a16, iphone-17')
        self.assertEqual(self.ups(), ['preview-head'] * 2)
        self.assertRegex(self.summary(), 'The base did not run in this job on ipad-a16 %s, iphone-17 %s. %s' % (at, at, end))
        self.assertEqual(self.summary().count('did not run'), 1)
        self.assertEqual(sorted(p.name for p in (self.root / 'out/bundles').iterdir()), ['base-ipad-a16', 'base-iphone-17', 'head-ipad-a16', 'head-iphone-17'])

    def test_a_kept_base_that_is_not_right_is_not_taken(self) -> None:
        kept = self.first()
        whole = self.root / 'whole'
        shutil.copytree(kept, whole)

        def sums(change) -> None:
            """a change that agrees with its own list of sums"""
            run = json.loads((kept / 'bundle.json').read_text())
            change(run)
            (kept / 'bundle.json').write_text(json.dumps(run))
            sys.path.insert(0, str(ROOT / 'review'))
            import bundle_store
            bundle_store.write_sums(kept)
        cases = {
            'digest mismatch: cp/launch.png': lambda: (kept / 'cp/launch.png').write_bytes(b'x'),
            'missing file: cp/launch.jpg': lambda: (kept / 'cp/launch.jpg').unlink(),
            'no SHA256SUMS': lambda: (kept / 'SHA256SUMS').unlink(),
            'missing file: bundle.json': lambda: ((kept / 'bundle.json').unlink(), (kept / 'bundle.json').symlink_to(whole / 'bundle.json')),
            'files not in SHA256SUMS: more': lambda: (kept / 'more').write_text('x'),
            'it is of another commit': lambda: sums(lambda run: run['source'].update(revision=OTHER)),
            'its flow broke': lambda: sums(lambda run: run['flow'].update(result='broken')),
            'it does not say when it was recorded': lambda: sums(lambda run: run.update(created='today')),
            'it does not say which run recorded it': lambda: sums(lambda run: run['source'].update(run='77/../x')),
            'NoneType': lambda: sums(lambda run: run.update(created=None)),
            'bundle.json is not frostline.review/1': lambda: sums(lambda run: run.update(format='x')),
            'Not a directory': lambda: (shutil.rmtree(kept), kept.write_text('')),
        }
        for why, damage in cases.items():
            with self.subTest(why=why):
                if kept.is_file():
                    kept.unlink()
                shutil.rmtree(kept, ignore_errors=True)
                shutil.copytree(whole, kept)
                damage()
                r = self.preview()
                self.assertEqual(self.ups(), ['preview-base', 'preview-head'])
                self.assertIn(why, r.stdout)
                self.assertRegex(self.summary(), r'The kept base could not be used \(.*\), so the base ran in this job\.')
                self.assertNotIn(str(self.root), self.summary())
                self.assertIsNotNone(self.key())   # the new one takes its place
                self.assertEqual(json.loads((kept / 'bundle.json').read_text())['source']['revision'], REV)

    def test_only_a_whole_base_is_kept(self) -> None:
        for env, why in (({'FAKE_BREAKS': 'preview-base'}, 'its flow broke'), ({'FAKE_NO_TREE': '1'}, 'it has no accessibility tree'),
                         ({'FL_KEPT_DIR': '/dev/null/x'}, ''), ({'FL_BASE_REV': 'main'}, 'the base has no commit'), ({'GITHUB_RUN_ID': ''}, 'it does not say which run recorded it')):
            with self.subTest(why=why):
                r = self.preview(**env)
                self.assertRegex(r.stdout, '::notice::keep-base: the base is .*not kept: .*' + re.escape(why))
                self.assertIsNone(self.key())
        self.assertFalse(self.kept.exists() and list(self.kept.iterdir()))

    def test_a_base_with_a_server_whose_data_has_no_name_is_not_kept(self) -> None:
        r = self.preview(FL_BEFORE_FLOW='true')
        self.assertIn('::notice::keep-base: the base is recorded in this job and not kept: the app talks to a server of this job (before-flow)', r.stdout)
        self.assertIsNone(self.key())

    def test_the_ports_count_and_a_base_that_lost_its_server_is_not_kept(self) -> None:
        self.checkout = self.root / 'checkout'
        for part in ('canon/ci/action', 'review'):
            shutil.copytree(ROOT / part, self.checkout / part, ignore=shutil.ignore_patterns('__pycache__', 'tests'))
        (self.checkout / 'preview').mkdir()
        (self.checkout / 'canon/ci/action/forward.py').write_text(   # carries nothing; it ends at once when the run's server is to be lost
            'import os, sys, time\nopen(sys.argv[sys.argv.index("--ready") + 1], "w").write(\'{"ok": true, "localhost": true}\')\n'
            'print("the server went away", flush=True)\ntime.sleep(0 if os.environ.get("FAKE_LOST") else 60)\n')
        given = dict(FL_KEPT_DATA='seed 1')
        r = self.preview(FL_FORWARD='3000', FAKE_LOST='1', **given)
        self.assertIn("::notice::keep-base: the base is not kept: the app lost this runner's servers during its flow", r.stdout)
        self.assertIsNone(self.key())
        self.first(FL_FORWARD='3000', **given)
        self.preview(FL_FORWARD='3000', **given)
        self.assertEqual(self.ups(), ['preview-head'])
        self.preview(FL_FORWARD='4000', **given)
        self.assertEqual(self.ups(), ['preview-base', 'preview-head'])

    def test_a_head_that_breaks_or_never_starts_does_not_lose_the_base(self) -> None:
        self.preview(FAKE_BREAKS='preview-head')
        self.assertIsNotNone(self.key())
        shutil.rmtree(self.kept)
        self.preview(ends=1, FAKE_NO_START='preview-head')
        self.assertIsNotNone(self.key())

    def test_off_is_as_before(self) -> None:
        r = self.preview(FL_KEPT_DIR='', FL_KEPT_KEY='')
        self.assertEqual(self.ups(), ['preview-base', 'preview-head'])
        self.assertNotIn('keep-base', r.stdout + r.stderr + self.summary())
        self.assertIsNone(self.key())

    def test_what_is_kept_is_the_bundle_and_nothing_of_the_runner(self) -> None:
        kept = self.first(SECRET_TOKEN='hunter2-secret', FL_BEFORE_FLOW='true hunter2-before', FL_KEPT_DATA='seed 1', GITHUB_REPOSITORY='some/repository')
        files = sorted(p.relative_to(kept).as_posix() for p in kept.rglob('*') if p.is_file())
        self.assertEqual(files, ['SHA256SUMS', 'bundle.json', 'cp/launch.jpg', 'cp/launch.png', 'cp/launch.thumb.jpg', 'cp/launch.tree.json'])
        uploaded = self.root / 'out/bundles/base'
        self.assertEqual({f: (kept / f).read_bytes() for f in files}, {f: (uploaded / f).read_bytes() for f in files})   # what the job uploads anyway
        text = b''.join((kept / f).read_bytes() for f in files).decode('utf-8', 'replace')
        for word in (str(self.root), 'the-runners-home', 'the-runners-name', 'hunter2', '/somewhere/'):
            self.assertNotIn(word, text)

    def test_a_run_s_number_is_a_link_only_to_a_plain_address(self) -> None:
        text = 'Run 51390532670 of <this> pull request, 12 runs, run 7'
        link = '_[Run 51390532670](https://github.com/some/app/actions/runs/51390532670) of \\<this\\> pull request\\, 12 runs\\, run 7_'
        for repo, said in (('https://github.com/some/app', link), ('https://github.com/some/app/', link), (None, None), ('', None),
                           ('javascript:alert(1)//', None), ('http://github.com/some/app', None), ('https://a.b/c)[x](https://d.e', None), ('https://a.b/"c', None)):
            with self.subTest(repo=repo):
                self.assertEqual(diff.note_md(text, {'repo_url': repo}), said or '_Run 51390532670 of \\<this\\> pull request\\, 12 runs\\, run 7_')

    def test_the_action_asks_for_it_and_only_for_a_pull_request(self) -> None:
        text = (ROOT / 'preview/action.yml').read_text()
        self.assertRegex(text, r"keep-base:\n(    .*\n)*    default: 'false'")
        self.assertIn("if: inputs.keep-base != '' && inputs.keep-base != 'false'\n", text)
        [look] = [b for b in text.split('\n    - name: ') if b.startswith('Look for a kept base\n')]
        self.assertIn('        FL_KEPT_DATA: ${{ inputs.keep-base }}\n', look)      # `no` and `off` are seen there
        for step, condition in (('restore', "if: steps.kept.outputs.dir != ''"), ('save', "if: always() && steps.run.outputs.kept-key != ''")):
            [block] = [b for b in text.split('\n    - name: ') if 'actions/cache/%s@' % step in b]
            self.assertIn(condition, block)
            self.assertIn('continue-on-error: true', block)
            self.assertIn('path: ${{ steps.kept.outputs.dir }}', block)
            self.assertRegex(block, r'actions/cache/%s@[0-9a-f]{40} # v' % step)


if __name__ == '__main__':
    unittest.main()
