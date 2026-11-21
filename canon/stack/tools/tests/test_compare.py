"""r28: `frostline compare`: options, native-change refusal, noise left out, approvals, exit codes, the files, and the order of the verbs
it runs. Pictures are small synthetic PNGs; the verbs are a fake; refs live in a temporary git repository."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
import frostline_compare as C            # noqa: E402
import frostline_compare_images as IMG   # noqa: E402
import frostline_lookdiff as LD          # noqa: E402

W, H = 96, 160


def shot(dots=(), bg=200):
    px = bytearray(bytes([bg, bg, bg, 255]) * (W * H))
    for (x, y) in dots:
        for dx in range(8):
            for dy in range(8):
                i = ((y + dy) * W + x + dx) * 4
                px[i:i + 3] = bytes([10, 10, 10])
    return IMG.write_png(W, H, bytes(px))


def step(n, labels, dots=(), cmd='tapOn'):
    return {'png': shot(dots), 'meta': {'n': n, 'cmd': cmd, 'w': W, 'h': H},
            'labels': [{'label': l, 'x': float(x), 'y': float(y)} for l, x, y in labels]}


HOME = [('Feed', 40, 60), ('Profile', 40, 100)]


class Steps(unittest.TestCase):
    def test_nothing_changed_is_same_and_noise_is_left_out(self):
        a1 = {1: step(1, HOME + [('12:01', 40, 20)], [(10, 50)])}
        a2 = {1: step(1, HOME + [('12:02', 40, 20)], [(10, 50), (70, 100)])}   # a clock label and a blinking dot
        b = {1: step(1, HOME + [('12:03', 40, 20)], [(10, 50), (70, 100)])}
        steps, noise = C.compare_steps(a1, a2, b)
        self.assertEqual([s['verdict'] for s in steps], [C.SAME], steps)
        self.assertEqual(noise, 1)

    def test_a_label_and_a_region_that_only_the_head_changed_are_a_change(self):
        a = {1: step(1, HOME, [(10, 50)])}
        b = {1: step(1, HOME + [('Buy', 40, 120)], [(10, 50), (60, 120)])}
        steps, _ = C.compare_steps(a, dict(a), b)
        s = steps[0]
        self.assertEqual(s['verdict'], C.CHANGED)
        self.assertEqual(s['tree']['added'], ['Buy'])
        self.assertTrue(s['pixels']['regions'])

    def test_pixels_off_compares_rows_only(self):
        a = {1: step(1, HOME)}
        b = {1: step(1, HOME, [(60, 120)])}
        steps, _ = C.compare_steps(a, dict(a), b, pixels='off')
        self.assertEqual(steps[0]['verdict'], C.SAME)

    def test_a_step_only_one_side_ran_is_a_change(self):
        a = {1: step(1, HOME), 2: step(2, HOME)}
        steps, _ = C.compare_steps(a, dict(a), {1: step(1, HOME)})
        self.assertEqual([s['verdict'] for s in steps], [C.SAME, C.CHANGED])
        self.assertIn('base only', steps[1]['why'])


class Shapes(unittest.TestCase):
    def test_a_number_that_moved_between_the_two_base_runs_is_noise_in_whatever_value_the_head_shows(self):
        a12 = {'added': ['clock 20:42:11'], 'removed': ['clock 20:42:09'], 'moved': []}
        noise = C.noise_label_set(a12)
        head = {'added': ['clock 20:42:20', 'Welcome'], 'removed': ['clock 20:42:09'], 'moved': []}
        self.assertEqual(C.tree_change(head, noise)['added'], ['Welcome'])
        self.assertEqual(C.tree_change(head, noise)['removed'], [])
        # a number that was stable on the base and changed on the head is a change
        self.assertEqual(C.tree_change({'added': ['Count 4'], 'removed': ['Count 3'], 'moved': []}, noise)['added'], ['Count 4'])


class Approve(unittest.TestCase):
    def changed(self):
        a = {1: step(1, HOME, [(10, 50)])}
        b = {1: step(1, HOME + [('Buy', 40, 120)], [(10, 50), (60, 120)])}
        return C.compare_steps(a, dict(a), b)[0][0]

    def test_a_step_wide_approval_covers_everything(self):
        self.assertTrue(C.approve(self.changed(), [{'step': 1}]))
        self.assertFalse(C.approve(self.changed(), [{'step': 2}]))

    def test_region_and_labels_must_cover_every_change(self):
        s = self.changed()
        self.assertFalse(C.approve(s, [{'step': 1, 'region': [0, 0, W, H]}]))             # the new label is not named
        self.assertFalse(C.approve(s, [{'step': 1, 'labels': ['Buy']}]))                  # the pixels are not covered
        self.assertTrue(C.approve(s, [{'step': 1, 'region': [0, 0, W, H], 'labels': ['Buy']}]))
        self.assertFalse(C.approve(s, [{'step': 1, 'region': [0, 0, 20, 20], 'labels': ['Buy']}]))

    def test_the_file_is_checked(self):
        with tempfile.TemporaryDirectory() as t:
            p = Path(t) / 'a.json'
            p.write_text(json.dumps({'approve': [{'step': 1}]}))
            self.assertEqual(C.load_approvals(p), [{'step': 1}])
            p.write_text('{"approve": [{"step": "one"}]}')
            with self.assertRaises(C.CompareError):
                C.load_approvals(p)
            with self.assertRaises(C.CompareError):
                C.load_approvals(Path(t) / 'missing.json')


class Options(unittest.TestCase):
    def test_trust_source_is_given_per_commit_and_reaches_only_its_pass(self):
        o = C.parse(['--base', 'main', '--head', 'feat', '--recipe', 'r', '--trust-source', 'ABC123', '--trust-source', 'def456'])
        self.assertEqual(o['trust_source'], ['abc123', 'def456'])
        self.assertEqual(C.trust_flags(o, 'abc123' + '0' * 34), ['--trust-source', 'abc123' + '0' * 34])
        self.assertEqual(C.trust_flags(o, 'def456' + '1' * 34), ['--trust-source', 'def456' + '1' * 34])
        self.assertEqual(C.trust_flags(o, '999999' + '2' * 34), [])   # a commit nobody named is not trusted
        self.assertEqual(C.trust_flags(o, None), [])

    def test_head_ready_reaches_only_the_head_pass(self):
        o = C.parse(['--base', 'main', '--head', 'feat', '--recipe', 'r', '--head-ready', 'New headline'])
        self.assertEqual(o['head_ready'], 'New headline')
        calls = []
        with tempfile.TemporaryDirectory() as t:
            from unittest import mock
            with mock.patch.object(C, 'read_pass', return_value={'1': {}}):
                C.passes(o, lambda a: (calls.append(a), (0, {'ok': True}))[1], t, lambda s: None)
        devs = [c for c in calls if c[0] == 'dev']
        self.assertEqual(['--expect-visible' in c for c in devs], [False, False, True])

    def test_deadline_and_timeout_are_the_same_limit(self):
        for word in ('--deadline', '--timeout'):
            o = C.parse(['--base', 'a', '--head', 'b', '--recipe', 'r', word, '900'])
            self.assertEqual(o['deadline'], 900.0)
        for bad in ('0', '-3', 'soon'):
            with self.assertRaises(C.CompareError):
                C.parse(['--base', 'a', '--head', 'b', '--recipe', 'r', '--deadline', bad])

    def test_parse(self):
        o = C.parse(['--base', 'main', '--head=feat', '--recipe', 'open-feed', '--report-only', '--pixels', 'off'])
        self.assertEqual((o['base'], o['head'], o['recipe'], o['report_only'], o['pixels']), ('main', 'feat', 'open-feed', True, 'off'))
        for bad in (['--base', 'a'], ['--base', 'a', '--head', 'b', '--recipe', 'x', '--nope'], ['--base', 'a', '--head', 'b', '--recipe', '../x'],
                    ['--base', 'a', '--head', 'b', '--recipe', 'x', '--pixels', 'pinned'], ['--base']):
            with self.assertRaises(C.CompareError, msg=bad):
                C.parse(bad)


class Repo(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.r = Path(self.tmp.name) / 'repo'
        self.r.mkdir()
        self.git('init', '-q', '-b', 'main')
        (self.r / 'App.js').write_text('one\n')
        (self.r / 'package.json').write_text(json.dumps({'dependencies': {'react': '1'}}))
        self.commit('base')
        self.git('checkout', '-q', '-b', 'js')
        (self.r / 'App.js').write_text('two\n')
        self.commit('js')
        self.git('checkout', '-q', '-b', 'native', 'main')
        (self.r / 'ios').mkdir()
        (self.r / 'ios' / 'Podfile').write_text('x\n')
        self.commit('native')
        self.git('checkout', '-q', '-b', 'dep', 'main')
        (self.r / 'package.json').write_text(json.dumps({'dependencies': {'react': '1', 'expo-camera': '2'}}))
        self.commit('dep')
        self.out = Path(self.tmp.name) / 'out'

    def git(self, *a):
        subprocess.run(['git', '-c', 'user.name=t', '-c', 'user.email=t@t', *a], cwd=self.r, check=True, capture_output=True)

    def commit(self, msg):
        self.git('add', '-A')
        self.git('commit', '-q', '-m', msg)

    def opts(self, head='js', **kw):
        return dict(C.parse(['--base', 'main', '--head', head, '--recipe', 'open-feed']), out=str(self.out), **kw)

    def test_native_and_package_changes_are_refused_with_the_list(self):
        for head, word in (('native', 'ios/Podfile'), ('dep', 'package expo-camera')):
            with self.assertRaises(C.CompareError) as e:
                C.compare(self.opts(head), None, lambda s: None, cwd=self.r, runs={})
            self.assertEqual(e.exception.code, 2)
            self.assertIn(word, e.exception.message)
            self.assertIn('native', e.exception.message)

    def test_same_changed_approved_and_report_only(self):
        home = {1: step(1, HOME, [(10, 50)])}
        moved = {1: step(1, HOME + [('Buy', 40, 120)], [(10, 50), (60, 120)])}
        code, res = C.compare(self.opts(), None, lambda s: None, cwd=self.r, runs={'a1': home, 'a2': dict(home), 'b': dict(home)})
        self.assertEqual((code, res['verdict']), (0, 'same'))
        self.assertTrue((self.out / 'result.json').is_file() and (self.out / 'report.md').is_file())
        code, res = C.compare(self.opts(), None, lambda s: None, cwd=self.r, runs={'a1': home, 'a2': dict(home), 'b': moved})
        self.assertEqual((code, res['verdict'], res['changed_steps']), (41, 'changed', [1]))
        for name in ('base.png', 'head.png', 'diff.png', 'side-by-side.png'):
            self.assertTrue(LD.decode_png((self.out / 'steps/01' / name).read_bytes()), name)
        self.assertIn('+ Buy', (self.out / 'steps/01/tree.txt').read_text())
        self.assertTrue(LD.decode_png((self.out / 'contact-sheet.png').read_bytes()))
        self.assertLessEqual(len((self.out / 'report.md').read_text().splitlines()), 30)
        self.assertEqual(json.loads((self.out / 'result.json').read_text())['artifacts']['bytes'], res['artifacts']['bytes'])
        ap = Path(self.tmp.name) / 'approve.json'
        ap.write_text(json.dumps([{'step': 1}]))
        code, res = C.compare(self.opts(approve=str(ap)), None, lambda s: None, cwd=self.r, runs={'a1': home, 'a2': dict(home), 'b': moved})
        self.assertEqual((code, res['verdict']), (0, 'approved'))
        code, res = C.compare(self.opts(report_only=True), None, lambda s: None, cwd=self.r, runs={'a1': home, 'a2': dict(home), 'b': moved})
        self.assertEqual((code, res['verdict']), (0, 'changed'))


class Passes(unittest.TestCase):
    def test_order_of_the_verbs_and_the_failure_codes(self):
        calls = []
        with tempfile.TemporaryDirectory() as t:
            def cli(args):
                calls.append(args)
                if args[0] == 'recipe':
                    d = Path(args[args.index('--output') + 1]) / 'observe'
                    d.mkdir(parents=True)
                    (d / '001.png').write_bytes(shot())
                    (d / '001.json').write_text(json.dumps({'n': 1, 'cmd': 'launchApp', 'rows': [{'label': 'Feed', 'role': 'text', 'c': [40, 60]}]}))
                return 0, {'ok': True}
            o = C.parse(['--base', 'main', '--head', 'feat', '--recipe', 'r', '--app', 'App', '--backend', 'https://api.example.test/v1'])
            seen = C.passes(o, cli, t, lambda s: None)
            self.assertEqual(sorted(seen), ['a1', 'a2', 'b'])
            verbs = [(c[0], c[2] if c[0] == 'dev' else None) for c in calls]
            self.assertEqual(verbs, [('dev', 'main'), ('relaunch', None), ('recipe', None), ('dev', 'main'), ('relaunch', None), ('recipe', None),
                                     ('dev', 'feat'), ('relaunch', None), ('recipe', None)])
            self.assertIn('--clear-state', calls[1])
            self.assertIn('--observe', calls[2])
            self.assertIn('--backend', calls[0])
            self.assertIn('--no-recipe', calls[0])
            self.assertEqual(calls[0][-2:], ['--backend', 'https://api.example.test/v1'])
            self.assertEqual(calls[2][:2], ['recipe', 'r'])
        with tempfile.TemporaryDirectory() as t:
            with self.assertRaises(C.CompareError) as e:
                C.passes(o, lambda a: (11, {'message': 'step 3 failed'}) if a[0] == 'recipe' else (0, {'ok': True}), t, lambda s: None)
            self.assertEqual((e.exception.kind, e.exception.code), ('recipe-failed', 11))
            with self.assertRaises(C.CompareError) as e:
                C.passes(o, lambda a: (1, {'ok': False, 'stopped_at': 'services'}), t, lambda s: None)
            self.assertEqual((e.exception.kind, e.exception.code), ('infra', 40))
            with self.assertRaises(C.CompareError) as e:   # the recipe passed but wrote no pictures: an old kit
                C.passes(o, lambda a: (0, {'ok': True}), t, lambda s: None)
            self.assertEqual(e.exception.code, 40)


if __name__ == '__main__':
    unittest.main()
