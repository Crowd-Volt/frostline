"""lab 4 L4-0220: Maestro compatibility in `frostline flow` on synthetic flows (no device): ${...} lookup order and the JS
subset, relative selectors, the recursive parser (runFlow file relative to the caller, inline commands, env, when,
retry, openLink, stopApp; cycle and depth guards), the executor's control flow (env passing, when, retry, optional,
assertTrue with copyTextFrom) on a mocked step runner, and the mode-600 env file with redaction."""
import collections
import json
import os
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path
from unittest import mock

from _scratch import scratch_dir

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
os.environ.setdefault('FROSTLINE_HOME', str(HERE.parent))
os.environ.setdefault('FROSTLINE_STATE', scratch_dir(prefix='fl-maestro-'))
sys.argv = ['frostline']
import frostline_core as F  # noqa: E402
import frostline_maestro as M  # noqa: E402

APP = 'dev.example.app'
ORIG = {k: getattr(F, k) for k in ('read_session', 'fixture', 'flow_step', 'live_session', 'get_tree')}


def restore():
    for k, v in ORIG.items():
        setattr(F, k, v)


def write(d, name, text):
    p = Path(d) / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(textwrap.dedent(text))
    return p


class Expressions(unittest.TestCase):
    def test_lookup_order(self):
        e = M.Env(cli={'A': 'cli'}, process={'A': 'proc', 'B': 'proc', 'C': 'proc'})
        h = e.child({'A': 'header', 'B': 'header'})
        r = h.child({'B': 'runflow'})
        self.assertEqual([r.get('A'), r.get('B'), r.get('C')], ['header', 'runflow', 'proc'])
        self.assertEqual(h.get('B'), 'header')
        self.assertEqual(e.child({}).get('A'), 'cli')
        with self.assertRaises(KeyError):
            r.get('NOPE')

    def test_substitution_and_types(self):
        e = M.Env(cli={'X': 'abc', 'N': '7'}, process={})
        self.assertEqual(M.substitute('id-${X}-${N}', e), 'id-abc-7')
        self.assertIs(M.substitute('${X === "abc"}', e), True)
        self.assertEqual(M.substitute({'k': ['${X}']}, e), {'k': ['abc']})
        self.assertEqual(M.substitute('${1 + 2}', e), 3)
        self.assertEqual(M.substitute('${"a" + 1}', e), 'a1')
        with self.assertRaises(M.ExprError):
            M.substitute('${MISSING}', e)

    def test_js_subset(self):
        e = M.Env(cli={'PHONE': '5551234567'}, process={})
        sc = {'maestro': {'copiedText': '(555) 123-4567', 'platform': 'ios'}}
        expr = '${String(maestro.copiedText).replace(/\\D/g, "") === String(PHONE)}'
        self.assertIs(M.substitute(expr, e, sc), True)
        sc['maestro']['copiedText'] = '(555) 123-0000'
        self.assertIs(M.substitute(expr, e, sc), False)
        ev = lambda s: M.evaluate(s, e, sc)   # noqa: E731
        self.assertEqual(ev('"a-b-c".replace("-", "+")'), 'a+b-c')
        self.assertEqual(ev('"AbC".toLowerCase().includes("bc") ? "y" : "n"'), 'y')
        self.assertEqual(ev('"" || "fallback"'), 'fallback')
        self.assertEqual(ev('!(1 == "1") || "x".length'), 1)
        self.assertEqual(ev('maestro.platform'), 'ios')
        self.assertEqual(ev('"a,b".split(",").length'), 2)
        self.assertIs(ev('parseInt("42px") === 42'), True)
        with self.assertRaises(M.ExprError):
            ev('require("fs")')   # a name that is not set and not a supported function
        with self.assertRaises(M.ExprError):
            ev('"x".codePointAt(0)')

    def test_relations_and_redact(self):
        a = {'f': [0, 100, 400, 40]}
        self.assertTrue(M.related({'f': [0, 150, 100, 20]}, a, 'below'))
        self.assertFalse(M.related({'f': [0, 50, 100, 20]}, a, 'below'))
        self.assertTrue(M.related({'f': [0, 50, 100, 20]}, a, 'above'))
        self.assertTrue(M.related({'f': [10, 105, 50, 20]}, a, 'childOf'))
        self.assertEqual(M.redact('token=s3cr3t!', ['s3cr3t!']), 'token=<redacted>')

    def test_names_used(self):
        self.assertEqual(M.names_used([{'openLink': {'link': 'app://x?t=${TOKEN}&r=${ROUTE}'}}]), {'TOKEN', 'ROUTE'})


class AppearanceDeadline(unittest.TestCase):
    def parse(self, arg):
        path = Path('flow.yaml')
        return F.flow_parse([{'extendedWaitUntil': arg}], path, [path], {},
                            {'commands': collections.Counter()}, {'appId': APP})[0]

    def run_wait(self, arg, tree_rows):
        now = 0
        nodes = iter(tree_rows)
        current = None

        def read():
            nonlocal current
            current = next(nodes, current)
            return {'nodes': current}

        def pause():
            nonlocal now
            now += 0.5

        tree_wait = mock.Mock(read=read, last=lambda: {'nodes': current}, pause=pause)
        with mock.patch.object(F, 'TreeWait', return_value=tree_wait), mock.patch.object(F.time, 'time', side_effect=lambda: now), \
                mock.patch.object(F, 'session_time_scale', return_value=1), mock.patch.dict(F.DUR_ECHO):
            return F._flow_step({}, self.parse(arg), None, {'session': {'id': 'fixture'}}), now

    def test_transition_waits_for_appearance_then_disappearance(self):
        node = {'i': 1, 'label': 'Loading', 'vis': True, 'c': [1, 1]}
        result, elapsed = self.run_wait({'notVisible': 'Loading', 'appearWithin': 2000}, [[], [node], []])
        self.assertEqual(result, {'absent': True, 'seen': True})
        self.assertEqual(elapsed, 1)

    def test_always_absent_fails_at_the_appearance_deadline(self):
        with self.assertRaisesRegex(F.StepFailed, 'did not appear within 1.0 app s'):
            self.run_wait({'notVisible': 'Loading', 'appearWithin': 1000, 'timeout': 10000}, [[]])

    def test_regular_disappearance_wait_can_still_pass_immediately(self):
        self.assertEqual(self.run_wait({'notVisible': 'Loading'}, [[]]), ({'absent': True}, 0))

    def test_visible_wait_does_not_accept_an_appearance_deadline(self):
        with self.assertRaisesRegex(F.FlowSpecError, 'appearWithin requires notVisible'):
            self.parse({'visible': 'Loading', 'appearWithin': 1000})

    def test_appearance_deadline_requires_a_positive_duration(self):
        with self.assertRaisesRegex(F.FlowSpecError, 'positive duration'):
            self.parse({'notVisible': 'Loading', 'appearWithin': 0})


class ObserverStall(unittest.TestCase):
    """ci-proof-01: a tree read still queued behind a busy main thread is "not visible yet" until the step's timeout."""

    def run_wait(self, arg: dict, reads: list) -> tuple:
        now = 0
        script = iter(reads)
        current = None

        def read() -> dict:
            nonlocal now, current
            r = next(script, current)
            if isinstance(r, Exception):
                now += 10   # the observer's own wait
                raise r
            current = r
            return {'nodes': current}

        def pause() -> None:
            nonlocal now
            now += 0.5

        tree_wait = mock.Mock(read=read, last=lambda: read() if current is None else {'nodes': current}, pause=pause)
        parsed = F.flow_parse([{'extendedWaitUntil': arg}], Path('flow.yaml'), [Path('flow.yaml')], {},
                              {'commands': collections.Counter()}, {'appId': APP})[0]
        with mock.patch.object(F, 'TreeWait', return_value=tree_wait), mock.patch.object(F.time, 'time', side_effect=lambda: now), \
                mock.patch.object(F, 'session_time_scale', return_value=1), mock.patch.dict(F.DUR_ECHO):
            return F._flow_step({}, parsed, None, {'session': {'id': 'fixture'}}), now

    @staticmethod
    def stall() -> 'F.Fail':
        return F.Fail('timeout', 'no observer result for text command 3 (tree): the app\'s main thread has not started '
                      'the read after 10.0 s (busy or blocked)', text_cmd=3)

    def test_a_stalled_read_inside_the_timeout_keeps_waiting(self) -> None:
        node = {'i': 1, 'label': 'visual-route:/', 'vis': True, 'c': [1, 1]}
        result, elapsed = self.run_wait({'visible': {'text': 'visual-route:/'}, 'timeout': 45000},
                                        [self.stall(), self.stall(), [node]])
        self.assertEqual(len(result['matched']), 1)
        self.assertEqual(elapsed, 20)

    def test_stalls_until_the_deadline_fail_the_step_with_the_observer_reason(self) -> None:
        with self.assertRaisesRegex(F.StepFailed, r'still not visible after 25.0 s: no observer result .*busy or blocked'):
            self.run_wait({'visible': {'text': 'visual-route:/'}, 'timeout': 25000}, [self.stall()] * 5)

    def test_an_app_that_is_gone_still_fails_at_once(self) -> None:
        with self.assertRaises(F.Fail) as e:
            self.run_wait({'visible': {'text': 'visual-route:/'}, 'timeout': 45000}, [F.Fail('gone', 'the app exited', text_cmd=3)])
        self.assertEqual(e.exception.kind, 'gone')


class Parse(unittest.TestCase):
    tearDown = staticmethod(restore)

    def setUp(self):
        self.d = scratch_dir(self.addCleanup)
        F.read_session = lambda: {'app': {'bundle_id': APP + '.dev'}}
        F.fixture = lambda cur: None

    def test_runflow_tree_and_counts(self):
        write(self.d, 'common/login.yaml', '''
            appId: dev.example.app
            ---
            - tapOn:
                id: login
            - runFlow: settle.yaml
            ''')
        write(self.d, 'common/settle.yaml', '''
            - waitForAnimationToEnd
            ''')
        main = write(self.d, 'main.yaml', '''
            appId: dev.example.app
            env:
              GREETING: hi
            ---
            - launchApp:
                clearState: true
                clearKeychain: true
                permissions: { all: allow }
            - runFlow:
                file: common/login.yaml
                env:
                  USER: ${GREETING}
            - runFlow:
                when:
                  visible:
                    id: banner
                commands:
                  - tapOn: { id: close, enabled: true }
            - retry:
                maxRetries: 2
                commands:
                  - assertVisible:
                      id: total
                      below: { id: header }
            - openLink: app://route/${ROUTE}
            - copyTextFrom: { id: phone }
            - assertTrue: ${maestro.copiedText.length > 3}
            - longPressOn: { id: item }
            - doubleTapOn: { text: Map }
            - startRecording: take
            - stopRecording
            - stopApp
            ''')
        header, steps = F.flow_load(main)
        self.assertEqual(header['_alias']['why'][:9], 'a variant')     # dev.example.app.dev runs dev.example.app flows
        self.assertEqual(header['_stats']['files'], 3)
        self.assertEqual(header['_stats']['commands']['runFlow'], 3)
        login = steps[1]
        self.assertEqual(Path(login['file']).name, 'login.yaml')
        self.assertEqual(Path(login['sub'][1]['file']).name, 'settle.yaml')   # relative to login.yaml, not main.yaml
        self.assertEqual(steps[2]['arg']['when']['visible'], {'id': 'banner'})
        self.assertEqual(steps[3]['arg']['maxRetries'], 2)
        self.assertEqual(steps[3]['sub'][0]['arg']['below'], {'id': 'header'})
        self.assertEqual(steps[4]['arg'], {'link': 'app://route/${ROUTE}'})

    def test_cycle_depth_and_bad_input(self):
        write(self.d, 'a.yaml', '- runFlow: b.yaml\n')
        write(self.d, 'b.yaml', '- runFlow: a.yaml\n')
        main = write(self.d, 'm.yaml', 'appId: dev.example.app\n---\n- runFlow: a.yaml\n')
        with self.assertRaisesRegex(F.FlowSpecError, 'cycle'):
            F.flow_load(main)
        for body, msg in (('- retry:\n    maxRetries: 9\n    commands: [back]\n', 'maxRetries'),
                          ('- runFlow:\n    when: { color: red }\n    commands: [back]\n', 'when'),
                          ('- runFlow: {}\n', 'file or commands'),
                          ('- evalScript: [x]\n', 'takes JavaScript'),
                          ('- stopApp: other.app\n', 'one app per session')):
            p = write(self.d, 'x.yaml', 'appId: dev.example.app\n---\n' + body)
            with self.assertRaisesRegex(F.FlowSpecError, msg):
                F.flow_load(p)

    def test_app_id_rules(self):
        p = write(self.d, 'o.yaml', 'appId: other.app\n---\n- back\n')
        with self.assertRaisesRegex(F.FlowSpecError, '--app-id'):
            F.flow_load(p)
        self.assertEqual(F.flow_load(p, app_id=APP + '.dev')[0]['_alias']['why'], '--app-id')

    def test_an_ended_session_holds_no_flow_to_its_app(self) -> None:
        # seal audit 12-04: `test flow app.yaml --dry-run` on a fresh box was refused because the last, ended session ran Settings
        p = write(self.d, 'e.yaml', 'appId: other.app\n---\n- back\n')
        with mock.patch.object(F, 'read_session', return_value={'state': 'ended', 'app': {'bundle_id': APP + '.dev'}}):
            self.assertIsNone(F.flow_load(p)[0]['_alias'])
        with mock.patch.object(F, 'read_session', return_value={'state': 'ready', 'app': {'bundle_id': APP + '.dev'}}):
            with self.assertRaisesRegex(F.FlowSpecError, 'this session runs'):
                F.flow_load(p)


class Run(unittest.TestCase):
    """the executor on a mocked flow_step: what ran, in which order, with which substituted arguments"""
    tearDown = staticmethod(restore)

    def setUp(self):
        self.d = scratch_dir(self.addCleanup)
        F.read_session = lambda: {'app': {'bundle_id': APP}}
        F.fixture = lambda cur: None
        self.calls, self.fail_times = [], {}
        self.visible = set()

        def fake_step(s, st, out_dir, state):
            self.calls.append((st['cmd'], json.loads(json.dumps(st['arg']))))
            key = json.dumps([st['cmd'], st['arg']], sort_keys=True)
            if self.fail_times.get(key, 0) > 0:
                self.fail_times[key] -= 1
                raise F.StepFailed('mock failure for %s' % st['arg'])
            if st['cmd'] == 'copyTextFrom':
                state['copied'] = '(555) 123-4567'
            return {}
        F.flow_step = fake_step
        F.live_session = lambda need_ready=True: {'run': self.d, 'variant': ''}
        F.get_tree = lambda s, *a, **k: {'nodes': [{'vis': True, 'c': [1, 1], 'f': [0, 0, 10, 10], 'id': i, 'i': n}
                                                  for n, i in enumerate(sorted(self.visible))]}

    def run_flow(self, text, cli=None):
        header, steps = F.flow_load(write(self.d, 'f.yaml', text))
        r = F._FlowRun(lambda cmd: Path(self.d), M.Env(cli or {}))
        env = M.Env(cli or {}).child(header.get('env') or {})
        try:
            r.run(steps, env)
            return r, None
        except F._FlowStop as stop:
            return r, stop.row

    def test_env_when_retry_assert(self):
        write(self.d, 'sub.yaml', 'appId: dev.example.app\nenv:\n  WHO: ${WHO || "default"}\n---\n- inputText: ${WHO}-${TOKEN}\n')
        self.fail_times[json.dumps(['tapOn', {'id': 'flaky'}], sort_keys=True)] = 1
        r, failed = self.run_flow('''
            appId: dev.example.app
            env:
              ROUTE: home
            ---
            - runFlow: sub.yaml
            - runFlow:
                file: sub.yaml
                env: { WHO: "${ROUTE}" }
            - runFlow:
                when: { visible: { id: banner } }
                commands: [ { tapOn: { id: never } } ]
            - runFlow:
                when: { platform: iOS, true: "${ROUTE == 'home'}" }
                commands: [ { tapOn: { id: ios-only } } ]
            - retry:
                maxRetries: 1
                commands: [ { tapOn: { id: flaky } } ]
            - copyTextFrom: { id: phone }
            - assertTrue: ${String(maestro.copiedText).replace(/\\D/g, "") === String(PHONE)}
            ''', cli={'TOKEN': 'tok-123', 'PHONE': '5551234567'})
        self.assertIsNone(failed, failed)
        inputs = [a for c, a in self.calls if c == 'inputText']
        self.assertEqual(inputs, ['default-tok-123', 'home-tok-123'])   # header env default, then runFlow env
        taps = [a['id'] for c, a in self.calls if c == 'tapOn']
        self.assertEqual(taps, ['ios-only', 'flaky', 'flaky'])          # banner not visible: skipped; flaky retried once
        skipped = [x for x in r.rows if x.get('status') == 'skipped']
        self.assertEqual(len(skipped), 1)
        self.assertEqual([x['status'] for x in r.rows if x['n'].startswith('5.1.')], ['retried'])
        self.assertNotIn('tok-123', json.dumps(r.rows))                  # -e values are redacted in every row

    def test_flow_failure_surfaces_named_forward_down(self) -> None:
        self.fail_times[json.dumps(['tapOn', {'id': 'gone'}], sort_keys=True)] = 1
        path = write(self.d, 'failed.yaml', 'appId: dev.example.app\n---\n- tapOn: {id: gone}\n')
        args = F.parser().parse_args(['test', 'flow', str(path), '--output', self.d])
        with mock.patch.object(F, 'forward_failure_indicators', return_value=['forward-down: metro.test']), \
                mock.patch.object(F, 'frame_bytes', return_value=None), self.assertRaises(F.Fail) as failure:
            F.cmd_flow(args)
        self.assertEqual(failure.exception.extra['forward_down'], ['forward-down: metro.test'])
        self.assertIn('forward-down: metro.test', failure.exception.message)

    def test_failure_optional_and_unset(self):
        self.fail_times[json.dumps(['tapOn', {'id': 'x', 'optional': True}], sort_keys=True)] = 1
        r, failed = self.run_flow('''
            appId: dev.example.app
            ---
            - tapOn: { id: x, optional: true }
            - runFlow:
                optional: true
                commands: [ { assertTrue: "${1 === 2}" } ]
            - inputText: ${NOT_SET}
            - back
            ''')
        self.assertEqual([x['status'] for x in r.rows[:2]], ['warned', 'warned'])
        self.assertEqual(failed['n'], '3')
        self.assertIn('NOT_SET is not set', failed['error'])
        self.assertNotIn('back', [c for c, _ in self.calls])

    def test_retry_exhausted_names_last_error(self):
        self.fail_times[json.dumps(['tapOn', {'id': 'gone'}], sort_keys=True)] = 9
        r, failed = self.run_flow('appId: dev.example.app\n---\n- retry:\n    maxRetries: 2\n    commands: [ { tapOn: { id: gone } } ]\n')
        self.assertEqual(failed['n'], '1')
        self.assertIn('all 3 attempts failed', failed['error'])
        self.assertEqual(len([c for c, _ in self.calls if c == 'tapOn']), 3)


    def test_repeat_times_and_while(self) -> None:
        self.visible = {'more'}
        orig = F.flow_step

        def step(s: object, st: dict, out_dir: object, state: dict) -> object:
            out = orig(s, st, out_dir, state)
            if st['cmd'] == 'tapOn' and len([c for c, _ in self.calls if c == 'tapOn']) >= 3:
                self.visible.discard('more')   # the third tap makes the button go away
            return out
        with mock.patch.object(F, 'flow_step', step):
            r, failed = self.run_flow('''
            appId: dev.example.app
            ---
            - repeat:
                times: 2
                commands: [ { inputText: x } ]
            - repeat:
                while: { visible: { id: more } }
                commands: [ { tapOn: { id: more } } ]
            - repeat:
                times: 5
                while: { true: "${1 === 2}" }
                commands: [ { inputText: never } ]
            ''')
        self.assertIsNone(failed, failed)
        self.assertEqual([a for c, a in self.calls if c == 'inputText'], ['x', 'x'])
        self.assertEqual(len([c for c, _ in self.calls if c == 'tapOn']), 3)
        self.assertEqual([x['detail'].get('rounds') for x in r.rows if x['cmd'] == 'repeat'], [2, 3, 0])
        self.assertEqual([x['n'] for x in r.rows if x['cmd'] == 'inputText'], ['1.1.1', '1.2.1'])

    def test_repeat_needs_commands_and_a_bound(self) -> None:
        for body in ('- repeat: { times: 2 }', '- repeat: { commands: [ back ] }', '- repeat: { times: -1, commands: [ back ] }',
                     '- repeat: { while: { enabled: true }, commands: [ back ] }', '- repeat: { while: {}, commands: [ back ] }'):
            with self.assertRaises(F.FlowSpecError, msg=body):
                F.flow_load(write(self.d, 'bad.yaml', 'appId: dev.example.app\n---\n' + body + '\n'))

    def test_kill_clear_paste(self) -> None:
        r, failed = self.run_flow('''
            appId: dev.example.app
            ---
            - copyTextFrom: { id: phone }
            - pasteText
            - killApp
            - launchApp
            - clearState
            - launchApp
            ''')
        self.assertIsNone(failed, failed)
        self.assertEqual([a for c, a in self.calls if c == 'inputText'], ['(555) 123-4567'])
        self.assertEqual([c for c, _ in self.calls][-3:], ['stopApp', 'launchApp', 'launchApp'])   # killApp runs as stopApp
        self.assertTrue([a for c, a in self.calls if c == 'launchApp'][1].get('clearState'))   # clearState: fresh data at launchApp
        self.assertEqual(r.rows[-2]['detail'].get('cleared'), 'at the next launchApp')

    def test_paste_without_copy_and_unsupported_names(self) -> None:
        r, failed = self.run_flow('appId: dev.example.app\n---\n- pasteText\n')
        self.assertIn('nothing was copied', failed['error'])
        r, failed = self.run_flow('appId: dev.example.app\n---\n- clearState\n- openLink: myapp://x\n')
        self.assertIn('run launchApp first', failed['error'])
        with self.assertRaises(F.FlowSpecError) as e:
            F.flow_load(write(self.d, 'js.yaml', 'appId: dev.example.app\n---\n- toggleAirplaneMode\n'))
        self.assertIn("toggleAirplaneMode is not supported by frostline test flow: a device has the host's network", str(e.exception))
        with self.assertRaises(F.FlowSpecError):
            F.flow_load(write(self.d, 'k.yaml', 'appId: dev.example.app\n---\n- killApp: com.other.app\n'))

class EnvFile(unittest.TestCase):
    def test_mode_600_only(self):
        d = scratch_dir(self.addCleanup)
        p = Path(d) / 'flow.env'
        p.write_text('# secrets\nTOKEN="abc def"\nPHONE=555\n')
        os.chmod(p, 0o644)
        with self.assertRaisesRegex(F.Fail, 'mode 600'):
            F.flow_env_file(p)
        spaced = p.with_name('my flow.env')
        spaced.write_text('A=1\n')
        spaced.chmod(0o644)
        with self.assertRaises(F.Fail) as e:
            F.flow_env_file(spaced)
        self.assertIn(f"(chmod 600 '{spaced}')", str(e.exception))
        os.chmod(p, 0o600)
        self.assertEqual(F.flow_env_file(p), {'TOKEN': 'abc def', 'PHONE': '555'})
        p.write_text('not a pair\n')
        with self.assertRaises(F.Fail):
            F.flow_env_file(p)


if __name__ == '__main__':
    unittest.main()
