"""tooling lane r31: `frostline recipe save NAME --last N` (the session journal as a recipe) and the strict tapOn-by-point
on a field that already has focus. The journal rows, the mapping to flow steps, the file text (deterministic, secrets as
${SECRET_n} placeholders, never a raw secret), overwrite protection, the CLI and client splits, and that a saved document
loads as a supported flow. Run: python3 canon/ci/pr_check.py --suite canon/stack/tools --only test_recipe_save"""
from _scratch import scratch_dir
import argparse
import importlib.util
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

TOOLS_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS_DIR))
os.environ.setdefault('FROSTLINE_HOME', str(TOOLS_DIR.parent))
os.environ.setdefault('FROSTLINE_STATE', scratch_dir(prefix='fl-rs-'))
sys.dont_write_bytecode = True
_argv = sys.argv
sys.argv = ['frostline']
import frostline as F           # noqa: E402
import frostline_project as P   # noqa: E402
import frostline_recipes as RC  # noqa: E402
sys.argv = _argv
_cspec = importlib.util.spec_from_file_location('frostline_client_rs', TOOLS_DIR / 'frostline_client_main.py')
FCL = importlib.util.module_from_spec(_cspec)
_cspec.loader.exec_module(FCL)


def row(cmd, result, argv=None):
    return {'t': 1.0, 'argv': argv or [cmd], 'result': dict(result, cmd=cmd)}


ROWS = [   # oldest first, as written
    row('up', {'ok': True, 'session': 's1'}),
    row('look', {'ok': True}),
    row('tap-label', {'ok': True, 'label': 'Connect', 'tap': [200.0, 300.0]}),
    row('tap', {'ok': True, 'x': 50.0, 'y': 100.0}),
    row('tap', {'ok': True, 'x': 60.0, 'y': 110.0, 'label': 'Add', 'ref': '@e3~s1'}),
    row('type', {'ok': False, 'text': 'typo'}),   # failed calls are never saved
    row('type', {'ok': True, 'text': 'hello', 'via': 'hid', 'field_secure': False}),
    row('type', {'ok': True, 'text': '<secret: 8 chars>', 'via': 'hid', 'field_secure': True}),
    row('screenshot', {'ok': True}),
    row('key', {'ok': True, 'key': 'return'}),
    row('back', {'ok': True, 'how': 'edge-swipe'}),
    row('rotate', {'ok': True}),   # an action with no flow step
    row('type', {'ok': True, 'text': 'pw', 'via': 'text',
                 'into': {'label': '<secure field>', 'tapped': True, 'secure': True}, 'submit': {'key': 'return', 'ok': True}}),
]


class Mapping(unittest.TestCase):
    def steps(self, rows, last=20, **kw):
        return RC.steps_from_rows(list(reversed(rows)), last, **kw)

    def test_the_last_n_successful_actions_in_order(self):
        out = self.steps(ROWS, 4)   # key, back, rotate (no step), type --into --submit: newest 4 actions, oldest first
        self.assertEqual([[k, p] for k, p in out['items']],
                         [['step', {'pressKey': 'return'}], ['step', {'back': None}],
                          ['step', {'tapOn': '<secure field>'}], ['step', {'inputText': '${SECRET_1}'}], ['step', {'pressKey': 'return'}]])
        self.assertEqual(out['skipped'], {'unsupported': {'rotate': 1}})

    def test_selectors_are_kept_and_points_are_the_fallback(self):
        out = self.steps(ROWS, 20)
        steps = [p for k, p in out['items'] if k == 'step']
        self.assertIn({'tapOn': 'Connect'}, steps)          # tap-label keeps its label
        self.assertIn({'tapOn': {'point': '50,100'}}, steps)   # a bare tap X Y is a point
        self.assertIn({'tapOn': 'Add'}, steps)              # a ref tap keeps the label it resolved to
        self.assertEqual(out['skipped']['read_only'], 2)    # look + screenshot, not steps, not counted
        self.assertEqual(out['skipped']['session'], 1)      # up
        self.assertNotIn('failed', json.dumps(out))         # the failed type is nowhere

    def test_a_secret_is_a_placeholder_never_the_text(self):
        out = self.steps(ROWS)
        self.assertEqual(out['secrets'], ['SECRET_1', 'SECRET_2'])   # in recipe order: --secret first, then the secure field
        self.assertEqual([p for k, p in out['items'] if 'inputText' in p],
                         [{'inputText': 'hello'}, {'inputText': '${SECRET_1}'}, {'inputText': '${SECRET_2}'}])
        self.assertNotIn('8 chars', json.dumps(out['items']))
        self.assertNotIn('"pw"', json.dumps(out['items']))

    def test_text_typed_into_a_secure_field_is_a_placeholder_without_the_secret_flag(self):
        # review: `type 'pw' --into Password` journals the raw text; into.secure is what marks the field
        out = self.steps([row('type', {'ok': True, 'text': 'hunter2', 'via': 'text',
                                       'into': {'label': 'Password', 'tapped': True, 'secure': True}})])
        self.assertEqual(out['items'], [['step', {'tapOn': 'Password'}], ['step', {'inputText': '${SECRET_1}'}]])
        self.assertEqual(out['secrets'], ['SECRET_1'])
        self.assertNotIn('hunter2', json.dumps(out))
        plain = self.steps([row('type', {'ok': True, 'text': 'alice', 'field_secure': False,
                                         'into': {'label': 'Email', 'tapped': True, 'secure': False}})])
        self.assertIn(['step', {'inputText': 'alice'}], plain['items'])
        self.assertEqual(plain['secrets'], [])

    def test_keys_typed_after_a_secure_field_are_placeholders_until_the_focus_moves(self):
        rows = [row('type', {'ok': True, 'text': 'a', 'into': {'label': 'Password', 'tapped': True, 'secure': True}}),
                row('key', {'ok': True, 'key': 'x'}),            # a character into the still-focused secure field
                row('key', {'ok': True, 'key': 'return'}),       # a named key is not a character
                row('tap', {'ok': True, 'x': 1.0, 'y': 2.0}),    # focus moved
                row('key', {'ok': True, 'key': 'y'})]
        out = self.steps(rows)
        self.assertEqual([p for k, p in out['items']],
                         [{'tapOn': 'Password'}, {'inputText': '${SECRET_1}'}, {'inputText': '${SECRET_2}'},
                          {'pressKey': 'return'}, {'tapOn': {'point': '1,2'}}, {'pressKey': 'y'}])
        self.assertNotIn('"x"', json.dumps(out['items']))
        flagged = self.steps([row('key', {'ok': True, 'key': 'q', 'secure': True})])
        self.assertEqual(flagged['items'], [['step', {'inputText': '${SECRET_1}'}]])

    def test_plain_type_after_tapping_secure_field_never_leaks_plaintext(self):
        # review: compare=hash|length, bullet-only field, or prior tap-label '<secure field>' all redact plain `type`
        cases = [
            ('tap-xy-compare-hash', [
                row('tap', {'ok': True, 'x': 200.0, 'y': 350.0}),
                row('type', {'ok': True, 'text': 'hunter2', 'compare': 'hash'}),
            ]),
            ('tap-xy-compare-length', [
                row('tap', {'ok': True, 'x': 200.0, 'y': 350.0}),
                row('type', {'ok': True, 'text': 'hunter2', 'compare': 'length'}),
            ]),
            ('tap-xy-bullet-field', [
                row('tap', {'ok': True, 'x': 200.0, 'y': 350.0}),
                row('type', {'ok': True, 'text': 'hunter2', 'field': '\u2022\u2022\u2022\u2022\u2022\u2022\u2022'}),
            ]),
            ('tap-label-secure-field-focus', [
                row('tap-label', {'ok': True, 'tap': [200.0, 350.0]}, argv=['tap-label', '<secure field>']),
                row('type', {'ok': True, 'text': 'hunter2'}),
            ]),
        ]
        for name, rows in cases:
            with self.subTest(case=name):
                out = self.steps(rows)
                doc = RC.recipe_document('com.example.App', out['items'], out['secrets'])
                self.assertNotIn('hunter2', doc, doc)
                self.assertEqual(out['secrets'], ['SECRET_1'])
                self.assertIn(['step', {'inputText': '${SECRET_1}'}], out['items'])

    def test_fail_closed_field_secure_classification_and_last_window_exclusion(self):
        import argparse
        # 1. Fail-closed in _type_steps: only field_secure is False writes literal; unknown/missing/True all redact,
        # including when --last 1 excludes the earlier tap-label '<secure field>'.
        for label, result in [
            ('field_secure-unknown', {'ok': True, 'text': 'hunter2', 'via': 'hid', 'field_secure': 'unknown'}),
            ('field_secure-missing', {'ok': True, 'text': 'hunter2', 'via': 'hid'}),
            ('observer-no-verify-unknown', {'ok': True, 'text': 'hunter2', 'via': 'text', 'observer': 'ok', 'field_secure': 'unknown'}),
            ('field_secure-true', {'ok': True, 'text': 'hunter2', 'via': 'hid', 'field_secure': True}),
        ]:
            with self.subTest(receipt=label):
                rows = [row('tap-label', {'ok': True, 'tap': [200.0, 350.0]}, argv=['tap-label', '<secure field>']),
                        row('type', result)]
                # --last 1 drops the earlier tap-label completely; must STILL redact!
                out = self.steps(rows, last=1)
                doc = RC.recipe_document('com.example.App', out['items'], out['secrets'])
                self.assertNotIn('hunter2', doc, doc)
                self.assertEqual(out['secrets'], ['SECRET_1'])
                self.assertEqual(out['items'], [['step', {'inputText': '${SECRET_1}'}]])

        # 2. End-to-end through F._type_text: coordinate tap / existing focus on secure field, observer --via text
        # without verification, and tree unavailable all produce field_secure != False and never leak into a saved recipe.
        def run_type(text, via=None, focus=None, tree=None, tree_err=False):
            ns = argparse.Namespace(text=text, via=via, secret=False, verify=False, check=False,
                                    into=None, submit=None, replace=False)
            fake_s = {'id': 's1', 'frames': '/tmp/f'}
            def fake_text_cmd(s, cmd, *args, **kw):
                if cmd == 'query':
                    return focus or {'status': 'ok', 'still_first_responder': True, 'responder': 'UITextField'}
                return {'status': 'ok'}
            def fake_get_tree(s, **kw):
                if tree_err:
                    raise F.Fail('tree', 'unavailable')
                return tree
            with mock.patch.object(F, 'live_session', return_value=fake_s), \
                    mock.patch.object(F, 'text_cmd', side_effect=fake_text_cmd), \
                    mock.patch.object(F, 'get_tree', side_effect=fake_get_tree), \
                    mock.patch.object(F, 'send_plan', return_value=(1, {'status': 'done'})), \
                    mock.patch.object(F, 'expire_rows', lambda s: None):
                return F._type_text(ns)

        secure_tree = {'nodes': [{'i': 1, 'vis': True, 'cls': 'UITextField', 'field': True, 'secure': True}]}
        plain_tree = {'nodes': [{'i': 1, 'vis': True, 'cls': 'UITextField', 'field': True, 'secure': False}]}

        # (a) Coordinate tap / existing focus on secure UITextField -> field_secure True -> redacted
        r_sec = run_type('hunter2', via='hid', tree=secure_tree)
        self.assertIs(r_sec['field_secure'], True)
        self.assertNotIn('hunter2', RC.recipe_document('a', self.steps([row('type', r_sec)], last=1)['items'], ['SECRET_1']))

        # (b) Observer --via text without verification -> field_secure 'unknown' (fail closed, no extra tree cmd) -> redacted
        r_obs_sec = run_type('hunter2', via='text', tree=secure_tree)
        self.assertEqual(r_obs_sec['field_secure'], 'unknown')
        out_obs = self.steps([row('type', r_obs_sec)], last=1)
        self.assertNotIn('hunter2', RC.recipe_document('a', out_obs['items'], out_obs['secrets']))
        self.assertEqual(out_obs['items'], [['step', {'inputText': '${SECRET_1}'}]])

        # (c) Tree unavailable -> field_secure 'unknown' -> redacted (fail closed!)
        r_unavail = run_type('hunter2', via='hid', tree_err=True)
        self.assertEqual(r_unavail['field_secure'], 'unknown')
        out_unavail = self.steps([row('type', r_unavail)], last=1)
        self.assertNotIn('hunter2', RC.recipe_document('a', out_unavail['items'], out_unavail['secrets']))

        # (d) Observer --via text with tree unavailable -> field_secure 'unknown' -> redacted
        r_obs_unavail = run_type('hunter2', via='text', tree_err=True)
        self.assertEqual(r_obs_unavail['field_secure'], 'unknown')
        out_obs_u = self.steps([row('type', r_obs_unavail)], last=1)
        self.assertNotIn('hunter2', RC.recipe_document('a', out_obs_u['items'], out_obs_u['secrets']))

        # (e) Complete non-secure tree -> field_secure False -> literal text preserved
        r_plain = run_type('alice', via='hid', tree=plain_tree)
        self.assertIs(r_plain['field_secure'], False)
        out_plain = self.steps([row('type', r_plain)], last=1)
        self.assertEqual(out_plain['items'], [['step', {'inputText': 'alice'}]])
        self.assertEqual(out_plain['secrets'], [])

    def test_type_into_secure_field_round_trips_through_flow_load_and_flow_matches(self):
        secure_node = {'i': 5, 'vis': True, 'c': [201.0, 412.0], 'f': [20.0, 390.0, 360.0, 44.0],
                       'cls': 'UITextField', 'field': True, 'secure': True, 'label': '', 'text': ''}
        # Case 1: real cmd_type row with into['c'] -> emits point tapOn + ${SECRET_1} and parses via flow_load
        with_c = self.steps([row('type', {'ok': True, 'text': 'hunter2',
                                          'into': {'label': '<secure field>', 'tapped': True, 'secure': True, 'c': [201.0, 412.0]}})])
        self.assertEqual(with_c['items'], [['step', {'tapOn': {'point': '201,412'}}], ['step', {'inputText': '${SECRET_1}'}]])
        doc_c = RC.recipe_document('com.example.App', with_c['items'], with_c['secrets'])
        self.assertNotIn('hunter2', doc_c)
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 'sec-c.yaml'
            p.write_text(doc_c)
            with mock.patch.object(F, 'read_session', return_value=None):
                _, steps_c = F.flow_load(str(p), 'com.example.App')
        self.assertEqual((steps_c[0]['cmd'], steps_c[0]['arg']), ('tapOn', {'point': '201,412'}))
        self.assertEqual((steps_c[1]['cmd'], steps_c[1]['arg']), ('inputText', '${SECRET_1}'))

        # Case 2: without into['c'] -> emits tapOn '<secure field>', which flow_matches actually matches against secure_node
        no_c = self.steps([row('type', {'ok': True, 'text': 'hunter2',
                                        'into': {'label': '<secure field>', 'tapped': True, 'secure': True}})])
        doc_nc = RC.recipe_document('com.example.App', no_c['items'], no_c['secrets'])
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 'sec-nc.yaml'
            p.write_text(doc_nc)
            with mock.patch.object(F, 'read_session', return_value=None):
                _, steps_nc = F.flow_load(str(p), 'com.example.App')
        self.assertEqual(steps_nc[0]['cmd'], 'tapOn')
        self.assertEqual(F.flow_matches([secure_node], steps_nc[0]['arg']), [secure_node])

    def test_an_already_focused_into_is_not_a_tap_step(self):
        out = self.steps([row('type', {'ok': True, 'text': 'x', 'field_secure': False, 'into': {'label': 'Name', 'tapped': False}})])
        self.assertEqual(out['items'], [['step', {'inputText': 'x'}]])

    def test_replace_and_swipe_and_key_variants(self):
        rows = [row('type', {'ok': True, 'text': 'new', 'replaced': True, 'field_secure': False}),
                row('swipe', {'ok': True, 'from': [200.0, 700.0], 'to': [200.0, 200.0], 'duration_ms': 400}),
                row('key', {'ok': True, 'timeline': ['up'], 'total_ms': 5}),   # no single flow step
                row('hold', {'ok': True, 'at': [10.0, 20.0], 'hold_ms': 800}),
                row('hold', {'ok': True, 'at': [10.0, 20.0], 'to': [30.0, 40.0]}),   # a drag: no flow step
                row('double-tap', {'ok': True, 'x': 1.0, 'y': 2.0})]
        out = self.steps(rows)
        self.assertEqual([p for k, p in out['items']],
                         [{'eraseText': {'charactersToErase': 100}}, {'inputText': 'new'},
                          {'swipe': {'start': '200,700', 'end': '200,200', 'duration': 400}},
                          {'longPressOn': {'point': '10,20'}}, {'doubleTapOn': {'point': '1,2'}}])
        self.assertEqual(out['skipped']['unsupported'], {'key': 1, 'hold': 1})

    def test_reads_stay_in_place_as_comments_only_when_asked(self):
        rows = [row('tap', {'ok': True, 'x': 1, 'y': 2}), row('look', {'ok': True}), row('back', {'ok': True})]
        self.assertEqual(self.steps(rows)['items'], [['step', {'tapOn': {'point': '1,2'}}], ['step', {'back': None}]])
        with_reads = self.steps(rows, include_reads=True)['items']
        self.assertEqual(with_reads, [['step', {'tapOn': {'point': '1,2'}}], ['read', 'look'], ['step', {'back': None}]])

    def test_fewer_actions_than_asked_is_said(self):
        out = self.steps([row('back', {'ok': True})], 5)
        self.assertEqual(out['actions_found'], 1)


class Journal(unittest.TestCase):
    def test_rows_from_journal_newest_first_and_tail(self):
        d = Path(scratch_dir(prefix='fl-rs-j-'))
        f = d / 'agent-calls.jsonl'
        f.write_text('\n'.join(json.dumps(r) for r in ROWS) + '\n' + 'not json\n')
        rows, scanned, complete = RC.rows_from_journal(f)
        self.assertEqual([r['result']['cmd'] for r in rows], [r['result']['cmd'] for r in reversed(ROWS)])
        self.assertTrue(complete)
        rows, scanned, complete = RC.rows_from_journal(f, tail=120)
        self.assertFalse(complete)
        self.assertLess(len(rows), len(ROWS))
        self.assertEqual(RC.rows_from_journal(d / 'missing.jsonl'), ([], 0, True))


class Document(unittest.TestCase):
    def payload(self):
        return RC.steps_from_rows(list(reversed(ROWS)), 20, include_reads=True)

    def test_deterministic_and_loadable_as_a_flow(self):
        payload = self.payload()
        text = RC.recipe_document('com.example.App', payload['items'], payload['secrets'])
        self.assertEqual(text, RC.recipe_document('com.example.App', payload['items'], payload['secrets']))
        self.assertTrue(text.startswith(RC.SAVE_MARKER + '\n'))
        self.assertIn('appId: com.example.App', text)
        self.assertIn('SECRET_1', text)
        self.assertIn('# frostline look   (read-only: not a recipe step)', text)
        self.assertNotIn('null', text)
        d = Path(scratch_dir(prefix='fl-rs-d-'))
        f = d / 'saved.yaml'
        f.write_text(text)
        # no ambient session (under the full suite another file's fake session may share FROSTLINE_STATE)
        with mock.patch.object(F, 'read_session', lambda: None):
            header, steps = F.flow_load(str(f), 'com.example.App')   # every emitted step is in the supported subset
        self.assertEqual(header.get('appId'), 'com.example.App')
        self.assertEqual([st['cmd'] for st in steps],
                         ['tapOn', 'tapOn', 'tapOn', 'inputText', 'inputText', 'pressKey', 'back', 'tapOn', 'inputText', 'pressKey'])

    def test_no_app_id_and_no_secrets_is_a_header_of_nothing(self):
        text = RC.recipe_document(None, [['step', {'back': None}]], [])
        self.assertEqual(text, '%s\n---\n- back\n' % RC.SAVE_MARKER)


class WriteDest(unittest.TestCase):
    def setUp(self):
        self.root = Path(scratch_dir(prefix='fl-rs-w-')).resolve()
        self.repo = self.root / 'repo'
        (self.repo / '.frostline').mkdir(parents=True)

    def test_dest_project_box_out_and_name_rules(self):
        sm = P.summary(self.repo, home=self.root / 'home')
        dest, where = RC.save_dest(sm, 'login')
        self.assertEqual((dest, where), (self.repo / '.frostline' / 'recipes' / 'login.yaml', 'project'))
        dest, where = RC.save_dest(None, 'login')
        self.assertEqual((dest.name, where), ('login.yaml', 'box'))
        dest, where = RC.save_dest(sm, 'login', str(self.root / 'elsewhere.yml'))
        self.assertEqual((dest, where), (self.root / 'elsewhere.yml', 'out'))
        for bad in ('a/b', '..', '-x', 'save', 'list', ''):
            with self.assertRaises(RC.RecipeError, msg=bad):
                RC.save_dest(sm, bad)
        with self.assertRaises(RC.RecipeError):
            RC.save_dest(sm, 'login', str(self.repo))   # a folder is not a file

    def test_a_hand_written_recipe_is_never_overwritten_a_saved_one_is(self):
        dest = self.repo / '.frostline' / 'recipes' / 'login.yaml'
        RC.write_recipe(dest, RC.recipe_document('x', [['step', {'back': None}]], []))
        RC.write_recipe(dest, RC.recipe_document('x', [['step', {'scroll': None}]], []))   # a saved file is replaced
        self.assertIn('scroll', dest.read_text())
        dest.write_text('# hand written\nappId: x\n---\n- back\n')
        with self.assertRaises(RC.RecipeError) as c:
            RC.write_recipe(dest, RC.recipe_document('x', [['step', {'back': None}]], []))
        self.assertEqual(c.exception.kind, 'exists')
        self.assertIn('hand written', dest.read_text())

    def test_a_dangling_or_live_symlink_is_never_written_through(self):
        recipes = self.repo / '.frostline' / 'recipes'
        recipes.mkdir(parents=True)
        outside = self.root / 'outside.yaml'
        text = RC.recipe_document('x', [['step', {'back': None}]], [])
        dangling = recipes / 'a.yaml'
        dangling.symlink_to(outside)   # the target does not exist: read_text used to fail and the write created it
        with self.assertRaises(RC.RecipeError) as c:
            RC.write_recipe(dangling, text)
        self.assertEqual(c.exception.kind, 'exists')
        self.assertFalse(outside.exists())
        outside.write_text(RC.SAVE_MARKER + '\nold\n')   # even a marked target behind a link is kept
        with self.assertRaises(RC.RecipeError):
            RC.write_recipe(dangling, text)
        self.assertEqual(outside.read_text(), RC.SAVE_MARKER + '\nold\n')
        real = self.root / 'realdir'
        real.mkdir()
        linked = self.root / 'linkdir'
        linked.symlink_to(real)
        with self.assertRaises(RC.RecipeError):
            RC.write_recipe(linked / 'b.yaml', text)   # the folder itself is a link
        self.assertEqual(list(real.iterdir()), [])
        link_recipes = self.repo / 'proj2' / '.frostline'
        link_recipes.mkdir(parents=True)
        (link_recipes / 'recipes').symlink_to(real)
        with self.assertRaises(RC.RecipeError):
            RC.write_recipe(link_recipes / 'recipes' / 'c.yaml', text)   # a symlinked recipes folder
        self.assertEqual(list(real.iterdir()), [])

    def test_the_write_is_atomic_in_the_same_folder_and_leaves_no_temporary_file(self):
        dest = self.repo / '.frostline' / 'recipes' / 'login.yaml'
        text = RC.recipe_document('x', [['step', {'back': None}]], [])
        RC.write_recipe(dest, text)
        self.assertEqual(dest.read_text(), text)
        self.assertEqual([p.name for p in dest.parent.iterdir()], ['login.yaml'])
        real_replace = os.replace
        with mock.patch('os.replace', side_effect=OSError('disk')):
            with self.assertRaises(OSError):
                RC.write_recipe(dest, text.replace('back', 'scroll'))
        self.assertEqual(dest.read_text(), text)   # the old file is intact
        self.assertEqual([p.name for p in dest.parent.iterdir()], ['login.yaml'])   # and the temporary file is gone
        self.assertIs(os.replace, real_replace)

    def test_the_size_cap_names_the_fix(self):
        with self.assertRaises(RC.RecipeError) as c:
            RC.write_recipe(self.root / 'big.yaml', 'x' * (P.MAX_RECIPE_BYTES + 1))
        self.assertIn('--last', c.exception.extra['next'])


class Answers(unittest.TestCase):
    def test_save_answer_and_lines(self):
        payload = RC.steps_from_rows(list(reversed(ROWS)), 20)
        out = RC.save_answer('login', Path('/r/.frostline/recipes/login.yaml'), 'project', payload, 'com.x')
        self.assertEqual((out['ok'], out['cmd'], out['action'], out['steps']), (True, 'recipe', 'save', 10))
        self.assertEqual(out['recipe']['appId'], 'com.x')
        self.assertEqual(out['secrets'], ['SECRET_1', 'SECRET_2'])
        self.assertTrue(out['unchecked'])   # no assert step was recorded
        self.assertIn('--dry-run', out['next'])
        text = '\n'.join(RC.saved_lines(out))
        self.assertIn('+ saved recipe login: 10 steps', text)
        self.assertIn('skipped: 2 read-only, 1 rotate (no flow step)', text)
        self.assertIn('${SECRET_1}', text)

    def test_split_save_args(self):
        self.assertEqual(RC.split_save_args(['login', '--last', '8']), ('login', {'last': 8}))
        self.assertEqual(RC.split_save_args(['login', '--out=/x.yaml', '--include-reads', '--app-id', 'com.x']),
                         ('login', {'last': 20, 'out': '/x.yaml', 'include_reads': True, 'app_id': 'com.x'}))
        for bad in ([], ['a', 'b'], ['a', '--nope'], ['a', '--last'], ['a', '--last', 'x'], ['a', '--last', '0'],
                    ['a', '--last', str(RC.SAVE_LAST_MAX + 1)]):
            with self.assertRaises(RC.RecipeError, msg=str(bad)):
                RC.split_save_args(bad)


class Cli(unittest.TestCase):
    """cmd_recipe_save in frostline.py: the session journal in, the file (or the emit-steps payload) out"""
    def setUp(self):
        self.run = Path(scratch_dir(prefix='fl-rs-c-'))
        (self.run / 'agent-calls.jsonl').write_text('\n'.join(json.dumps(r) for r in ROWS) + '\n')
        self.session = {'run': str(self.run), 'app': {'bundle_id': 'com.example.App'}, 'state': 'ready'}
        self.out = Path(scratch_dir(prefix='fl-rs-o-')) / 'login.yaml'
        ps = [mock.patch.object(F, 'MULTI', False), mock.patch.object(F, 'read_session', lambda: self.session)]
        for p in ps:
            p.start()
            self.addCleanup(p.stop)

    def ns(self, **kw):
        base = dict(name='save', save_name='login', last=None, out=str(self.out), include_reads=False,
                    app_id=None, emit_steps=False)
        base.update(kw)
        return argparse.Namespace(**base)

    def test_save_writes_the_file_and_the_answer(self):
        out = F.cmd_recipe_save(self.ns())
        self.assertEqual((out['ok'], out['action'], out['steps']), (True, 'save', 10))
        self.assertEqual(out['recipe']['appId'], 'com.example.App')   # the session's app
        text = self.out.read_text()
        self.assertTrue(text.startswith(RC.SAVE_MARKER))
        self.assertIn('appId: com.example.App', text)
        self.assertEqual(out['journal'], {'scanned_bytes': out['journal']['scanned_bytes'], 'complete': True})

    def test_emit_steps_writes_nothing_and_names_no_file(self):
        out = F.cmd_recipe_save(self.ns(emit_steps=True, save_name=None, out=None, last=3))
        self.assertEqual(out['action'], 'save-steps')
        self.assertEqual(len([1 for k, _ in out['items'] if k == 'step']), 4)   # 3 actions, one is a type --into + submit
        self.assertFalse(self.out.exists())

    def test_last_is_bounded_and_an_empty_journal_is_no_session(self):
        with self.assertRaises(F.Fail):
            F.cmd_recipe_save(self.ns(last=0))
        (self.run / 'agent-calls.jsonl').write_text('')
        with self.assertRaises(F.Fail) as c:
            F.cmd_recipe_save(self.ns())
        self.assertEqual(c.exception.kind, 'no-session')

    def test_save_flags_without_save_are_a_usage_error(self):
        a = F.parser().parse_args(['recipe', 'open-dev', '--last', '3'])
        with mock.patch.object(F, 'MULTI', False):
            with self.assertRaises(F.Fail) as c:
                F.cmd_recipe(a)
        self.assertEqual(c.exception.kind, 'usage')
        parsed = F.parser().parse_args(['recipe', 'save', 'login', '--last', '8', '--out', '/tmp/x.yaml', '--include-reads'])
        self.assertEqual((parsed.name, parsed.save_name, parsed.last, parsed.out, parsed.include_reads),
                         ('save', 'login', 8, '/tmp/x.yaml', True))


class Client(unittest.TestCase):
    """the installed client: the service emits steps, the caller writes the file into its own repository"""
    def setUp(self):
        self.d = Path(scratch_dir(prefix='fl-rs-cl-')).resolve()
        self.repo = self.d / 'repo'
        (self.repo / '.frostline').mkdir(parents=True)
        self.cwd = os.getcwd()
        os.chdir(self.repo)
        self.addCleanup(os.chdir, self.cwd)
        home = mock.patch.dict(os.environ, {'HOME': str(self.d / 'home')})
        home.start()
        self.addCleanup(home.stop)
        (self.d / 'home').mkdir()
        payload = {'ok': True, 'cmd': 'recipe', 'action': 'save-steps', 'app_id': 'com.example.App',
                   'items': [['step', {'tapOn': 'Connect'}], ['step', {'inputText': '${SECRET_1}'}]],
                   'secrets': ['SECRET_1'], 'skipped': {'read_only': 1}}
        run = mock.patch.object(FCL.subprocess, 'run',
                                return_value=mock.Mock(returncode=0, stdout=(json.dumps(payload) + '\n').encode()))
        self.run = run.start()
        self.addCleanup(run.stop)

    def test_the_service_argv_and_the_caller_file(self):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out):
            rc = FCL.recipe_as_caller(['recipe', 'save', 'login', '--last', '5'], True, False)
        self.assertEqual(rc, 0)
        argv = self.run.call_args[0][0]
        self.assertEqual([x for x in argv if x in ('recipe', 'save', '--emit-steps', '--last', '5')],
                         ['recipe', 'save', '--emit-steps', '--last', '5'])
        f = self.repo / '.frostline' / 'recipes' / 'login.yaml'
        text = f.read_text()
        self.assertIn('appId: com.example.App', text)
        self.assertIn('${SECRET_1}', text)
        answer = json.loads(out.getvalue().splitlines()[-1])
        self.assertEqual((answer['ok'], answer['recipe']['where'], answer['steps']), (True, 'project', 2))
        self.assertEqual(str(answer['recipe']['file']), str(f))

    def test_a_service_failure_is_passed_through(self):
        self.run.return_value = mock.Mock(returncode=2, stdout=b'{"ok": false, "error": "no-session"}\n')
        out = io.StringIO()
        with redirect_stdout(out):
            rc = FCL.recipe_as_caller(['recipe', 'save', 'login'], True, False)
        self.assertEqual(rc, 2)
        self.assertFalse((self.repo / '.frostline' / 'recipes' / 'login.yaml').exists())


class StrictPointTap(unittest.TestCase):
    """flow --strict: a tapOn by point on the field that already has focus is a redundant focus tap, not a no-effect failure"""
    FIELD = {'cls': 'UITextField', 'field': True, 'f': [100, 250, 200, 60], 'i': 1, 'vis': True, 'c': [200.0, 280.0]}
    FOCUS = {'status': 'ok', 'still_first_responder': True, 'responder': 'UITextField'}

    def run_tap(self, nodes, focus, strict=True):
        raw = bytes(F.FB_BYTES)
        ps = [mock.patch.object(F, '_control_check', lambda s: None),
              mock.patch.object(F, 'read_session', lambda: None),
              mock.patch.object(F, 'live_session', lambda **k: {}),
              mock.patch.object(F, 'send_plan', lambda s, plan, **k: (1, {'status': 'done'})),
              mock.patch.object(F, 'flow_settle', lambda s, *a, **k: None),
              mock.patch.object(F, 'get_tree', lambda s, *a, **k: {'nodes': nodes}),
              mock.patch.object(F, 'text_cmd', lambda s, *a, **k: focus),
              mock.patch.object(F, 'frame_bytes', lambda s: raw)]
        for p in ps:
            p.start()
        try:
            return F.flow_step(None, {'cmd': 'tapOn', 'arg': {'point': '200,300'}}, None, {'strict': strict})
        finally:
            for p in ps:
                p.stop()

    def test_point_tap_on_the_focused_field_passes_with_a_receipt(self):
        out = self.run_tap([self.FIELD], self.FOCUS)
        self.assertEqual(out['effect'], {'screen_changed': False, 'already_focused': True, 'note': F.FOCUSED_TAP_NOTE})

    def test_point_tap_off_any_field_still_fails_and_without_strict_never_asks(self):
        with self.assertRaises(F.StepFailed) as c:
            self.run_tap([], self.FOCUS)
        self.assertIn('no effect', str(c.exception))
        other = dict(self.FIELD, f=[100, 500, 200, 60])   # a field, but not under the point
        with self.assertRaises(F.StepFailed):
            self.run_tap([other], self.FOCUS)
        out = self.run_tap([], {'status': 'ok', 'still_first_responder': False}, strict=False)
        self.assertNotIn('effect', out)

    def test_field_at_point(self):
        with mock.patch.object(F, 'get_tree', lambda s, *a, **k: {'nodes': [self.FIELD]}):
            self.assertEqual(F.flow_field_at_point({}, 200, 300)['i'], 1)
            self.assertIsNone(F.flow_field_at_point({}, 200, 100))
            self.assertIsNone(F.flow_field_at_point({}, 200, 400))


if __name__ == '__main__':
    unittest.main()
