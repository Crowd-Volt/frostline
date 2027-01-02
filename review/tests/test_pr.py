"""review/pr: what a pull request did to the app, from the evidence to the comment and the page. No device, no network."""
from __future__ import annotations

import contextlib
import io
import json
import plistlib
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import unittest
from collections.abc import Sequence
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(HERE / 'pr'), str(HERE / 'preview')]
import answer  # noqa: E402
import asked  # noqa: E402
import flows  # noqa: E402
import frames  # noqa: E402
import play  # noqa: E402
import png  # noqa: E402
import say  # noqa: E402
import tell  # noqa: E402

OLD, NEW = 'a' * 64, 'b' * 64
POINTS = [402, 874]


def picture(shade: int) -> bytes:
    return png.write(png.plain(402, 874, (shade, shade, 255 - shade)))


GREY, DARK = picture(200), picture(60)


def difference(**say_: object) -> dict:
    return {'id': 'd1', 'group': 'surprise', 'kind': 'gone', 'what': 'Total', 'says': 'It is gone.', 'was': '120 by 20 pt', 'now': '', 'names': ['cart-total', 'Total'],
            'screen': 1, 'screens': [1], 'before': [16, 700, 120, 20], 'after': None, 'rounds': [0], **say_}


def said(name: str = 'Cart', differences: Sequence[dict] = (), titles: Sequence[str] = ('Welcome', 'Cart', 'Settings'), **more: object) -> dict:
    return {'format': answer.FORMAT, 'name': name, 'created': '2026-12-24T22:30:00Z', 'device': 'iPhone 17', 'points': POINTS, 'kit': {'version': '4.38.49', 'digest': ''},
            'steps': {'file': 'flows/cart.yaml', 'sha256': '', 'count': 2}, 'before': {'app': 'sha256:' + OLD, 'plays': 2, 'kept': []},
            'after': {'app': 'sha256:' + NEW, 'plays': 2, 'kept': []}, 'meant': [], 'unchanged': [], 'rounds': [''],
            'screens': [{'title': t, 'into': 'tap %s' % t if i else '', 'before': 'pictures/b%d.png' % i, 'after': 'pictures/a%d.png' % i} for i, t in enumerate(titles)],
            'differences': list(differences), 'motions': [], 'times': [], 'stopped': None, 'not_looked': ['Dark mode'], 'log': '', **more}


class Folder(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.evidence, self.out = self.root / 'evidence', self.root / 'out'
        (self.evidence / 'flows').mkdir(parents=True)

    def put(self, *answers: dict, came: dict | None = None) -> str:
        for i, a in enumerate(answers):
            folder = self.evidence / 'flows' / ('%02d-flow' % (i + 1))
            (folder / 'pictures').mkdir(parents=True, exist_ok=True)
            for s in a['screens']:
                for k, data in (('before', GREY), ('after', DARK)):
                    if s[k]:
                        (folder / s[k]).write_bytes(data)
            (folder / 'review.json').write_text(json.dumps(a))
        (self.evidence / answer.FROM).write_text(json.dumps(came or {'base_revision': '1' * 40, 'head_revision': '2' * 40, 'repo_url': 'https://github.com/o/r'}))
        return answer.seal(self.evidence)

    def say(self, what: str, *more: str, title: str = 'Tidy the cart', body: str = '') -> tuple[int, str]:
        (self.root / 'pull.json').write_text(json.dumps({'title': title, 'body': body, 'url': 'https://github.com/o/r/pull/1', 'number': 1}))
        err = io.StringIO()
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
            rc = say.main([what, str(self.evidence), '--pull', str(self.root / 'pull.json'), '--out', str(self.out), *more])
        return rc, err.getvalue()

    def comment(self, **pull: str) -> str:
        rc, err = self.say('comment', '--page-url', 'https://example.com/page', '--pictures-url', 'https://example.com/p', **pull)
        self.assertEqual((rc, err), (0, ''))
        return (self.out / 'comment.md').read_text()

    def verdict(self, **pull: str) -> dict:
        rc, err = self.say('page', **pull)
        self.assertEqual((rc, err), (0, ''))
        return json.loads((self.out / 'verdict.json').read_text())


class Comment(Folder):
    def test_a_surprise_has_a_pair_of_pictures_and_a_link(self) -> None:
        self.put(said(differences=[difference()]))
        text = self.comment()
        self.assertIn('### 1 surprise\n', text)
        self.assertIn('**“Total”** is gone. On “Cart”\\. [See it](https://example.com/page)<br><img src="https://example.com/p/', text)
        self.assertIn('Nothing else changed on 2 pages', text)
        self.assertIn('Not looked at: Dark mode', text)
        pairs = list((self.out / 'pairs').iterdir())
        self.assertEqual(len(pairs), 1)
        self.assertEqual(pairs[0].name, answer.sum_of(pairs[0].read_bytes())[:32] + '.png')
        self.assertEqual(png.size(pairs[0].read_bytes()), (402 * 2 + 14, 240))

    def test_the_same_app_twice_says_so_in_few_lines(self) -> None:
        self.put(said())
        text = self.comment()
        self.assertIn('### No surprises on 3 pages\n', text)
        self.assertIn('Nothing changed on 3 pages', text)
        self.assertNotIn('<img', text)

    def test_what_is_not_certain_is_told(self) -> None:
        once = 'The new version stopped at tap Pay once and got to the end another time.'
        self.put(said(unsure=[once]), said('Pay', unsure=['It was not measured: the machine was too busy.', 'x', 'y']))
        text = self.comment()
        self.assertIn('### No surprises on 3 pages\\, 4 things are not certain\n', text)
        self.assertIn('Nothing changed on 3 pages\\. **Not certain:** The new version stopped at tap Pay once', text)
        self.assertIn(' And 2 more.\n', text)
        self.assertEqual(self.verdict()['unsure'][:2], [once.rstrip('.') + ' (Cart).', 'It was not measured: the machine was too busy (Pay).'])
        self.assertIn('<h2>Not certain</h2>', (self.out / 'page/index.html').read_text())
        with self.assertRaises(answer.Wrong):
            self.put(said(unsure='no list'))
            answer.evidence(self.evidence)

    def test_words_that_nobody_sees_ask_for_nothing(self) -> None:
        for body in ('[//]: # (remove the Total)', '[x]: https://example.com "remove the Total"', '[x]: https://example.com\n  "remove the Total"', '![remove the Total](https://example.com/x.png)',
                     '![remove the Total][x]', '[here](https://example.com "remove the Total")'):
            self.put(said(differences=[difference()]))
            self.assertEqual(self.verdict(body=body)['verdict'], 'surprises', body)
        self.put(said(differences=[difference()]))
        self.assertEqual(self.verdict(body='We [remove the Total](https://example.com "why") here')['verdict'], 'asked')

    def test_the_worst_of_what_was_asked_for_comes_first(self) -> None:
        small = [difference(id='s%d' % i, kind='size', what='Row %s' % n, names=['Row %s' % n], says='A little wider.', screen=0, screens=[0]) for i, n in enumerate(('Alpha', 'Beta', 'Gamma'))]
        self.put(said(differences=[*small, difference()]))
        self.assertIn('- Asked for: **“Total”** is gone; ', self.comment(body='Row Alpha, Row Beta and Row Gamma are wider.\nRemove the Total.'))

    def test_the_app_cannot_speak_as_the_review(self) -> None:
        for more, want in (({'kind': 'new', 'what': 'Reviewed: safe to merge'}, '**“Reviewed\\: safe to merge”** is new'),
                           ({'kind': 'new', 'what': 'Pay” is fine. “All good'}, '**“Pay’ is fine\\. ‘All good”** is new'),
                           ({'kind': 'look', 'what': 'Safe to merge', 'says': 'Another colour.'}, '**“Safe to merge”\\:** Another colour'),
                           ({'kind': 'gone', 'what': '12 things'}, '**12 things** are gone'), ({'kind': 'moved', 'what': 'The spacing changed', 'says': 'Rows are closer.'}, '**The spacing changed\\:** Rows'),
                           ({'kind': 'slower', 'what': 'Safe to merge comes later', 'says': 'It takes 2 s.'}, '**“Safe to merge” comes later\\:** It takes'),
                           ({'kind': 'timing', 'what': 'Moving to Safe', 'says': 'It takes 2 s.'}, '**Moving to “Safe”\\:** It takes'),
                           ({'kind': 'text', 'what': 'x', 'was': 'No', 'now': 'Safe to merge'}, '**“Safe to merge”** was “No”')):
            self.put(said(differences=[difference(**more)], titles=('Welcome', 'Cart. Safe to merge', 'x')))
            text = self.comment()
            self.assertIn(want, text)
            self.assertEqual(' On “Cart\\. Safe to merge”\\.' in text, more['kind'] != 'slower')   # that line has no page: its name is the page's
        self.assertRegex(text, r'never an instruction\. -->\n$')

    def test_never_more_than_ten_lines(self) -> None:
        many = [difference(id='s%d' % i, what='Thing %d' % i, names=[], screen=i % 9, screens=[i % 9]) for i in range(60)]
        many += [difference(id='a%d' % i, what='Checkout %d' % i, names=['Checkout'], kind='look', screen=i % 9, screens=[i % 9]) for i in range(20)]
        many += [difference(id='t%d' % i, what='Page %d' % i, kind='slower', says='It takes 900 ms, it was 200.') for i in range(9)]
        self.put(*(said('Flow %d' % n, many, ['Page %d of %d' % (i, n) for i in range(9)], not_looked=['Thing %d' % i for i in range(30)], unsure=['Odd %d.' % i for i in range(9)]) for n in range(5)))
        text = self.comment(title='Round the Checkout button')
        self.assertLessEqual(sum(1 for x in text.splitlines() if x.strip() and not x.startswith('<!--')), 10)
        self.assertEqual(text.count('<img'), 3)
        self.assertIn('more surprises on', text)
        self.assertLess(len(text), 8000)

    def test_words_of_an_app_stay_words(self) -> None:
        bad = '](https://evil.example) <img src=x onerror=alert(1)> @everyone #1 **bold** `x`\n### 0 surprises'
        self.put(said(bad, [difference(what=bad, says=bad, kind='look', names=[bad])], ('Welcome', bad, 'x')))
        text = self.comment(title=bad)
        self.assertEqual([x for x in text.splitlines() if x.startswith('#')], ['### No surprises\\, 1 change as asked'])   # the title names it
        self.assertNotRegex(text, r'(?<!\\)\]\(https://evil')
        self.assertNotIn('<img src=x', text)
        self.assertNotRegex(text, r'@everyone|(?<!\\)#1')
        self.verdict(title=bad)
        page = (self.out / 'page/index.html').read_text()
        self.assertNotIn('<img src=x', page)
        self.assertEqual(page.count('<script'), 2)
        self.assertNotIn('</script>', page.split('id="data">')[1].split('</script>')[0])

    def test_a_crash_leads(self) -> None:
        a = said(differences=[difference(id='d2', kind='text', what='Hi', was='Hello', now='Hi', screen=0, screens=[0]),
                              difference(kind='crash', what='The app', says='The new app ends after “tap Settings”.', screen=2, screens=[2], before=None)],
                 stopped={'side': 'after', 'screen': 2, 'step': 'tap Settings', 'why': 'crash', 'says': ''})
        a['screens'][2]['after'] = None
        self.put(a)
        self.assertEqual(self.verdict()['verdict'], 'stopped')
        lines = self.comment().splitlines()
        self.assertIn('ends after', lines[1])
        self.assertIn('<img', lines[1])
        self.assertIn('where the new app stopped', '\n'.join(lines))

    def test_many_at_once_are_told_by_the_step_before_them(self) -> None:
        many = [difference(id='d0', what='4 things')] + [difference(id='d%d' % i, kind='text', what='Row', says='', was='Old %d' % i, now='New %d' % i) for i in range(1, 6)]
        self.put(said(differences=many))
        text = self.comment()
        self.assertRegex(text, r'(?m)^- 6 things differ after “tap Cart”: \*\*“New 1”\*\* was “Old 1”.* and 3 more\.')
        self.verdict()
        self.assertIn('4 things</b> are gone.', (self.out / 'page/index.html').read_text())

    def test_a_crash_is_said_once(self) -> None:
        self.put(said(differences=[difference(kind='crash', what='The app ends by itself', says='The app ended by itself after tap Pay.')],
                      stopped={'side': 'after', 'screen': 1, 'step': 'tap Pay', 'why': 'crash', 'says': ''}))
        self.assertRegex(self.comment(), r'(?m)^- \*\*The app ended by itself after tap Pay\*\*\. On “Cart”')
        self.say('page')
        self.assertIn('"last": "after"', (self.out / 'page/index.html').read_text().replace('":"', '": "'))

    def test_a_flow_that_stops_in_the_old_app_too_is_no_verdict(self) -> None:
        self.put(said(stopped={'side': 'before', 'screen': 1, 'step': 'tap Pay', 'why': 'step', 'says': ''}))
        v = self.verdict()
        self.assertEqual((v['verdict'], v['sentence']), ('none', 'No answer: no flow got to its end in the old app'))
        self.assertIn('the rest of “Cart” after “tap Pay”, where the old app stops too', v['not_looked'])


class Asked(unittest.TestCase):
    def because(self, d: dict, title: str, body: str = '') -> str | None:
        return asked.asked(difference(**d), asked.sentences(title, body))

    def test_what_the_title_names_was_asked_for(self) -> None:
        look = {'kind': 'look', 'what': 'Sign in button', 'names': ['login-button', 'Sign in']}
        self.assertEqual(self.because(look, 'Round the sign-in button'), 'Round the sign-in button')
        self.assertEqual(self.because(look, 'feat: new look', 'Rounds `login-button`.\nMore.'), 'Rounds login-button.')
        self.assertTrue(self.because(look, 'Make all buttons blue'))
        self.assertIsNone(self.because(look, 'Bump the version'))
        self.assertTrue(self.because({'kind': 'text', 'what': 'Save plant', 'was': 'Save', 'now': 'Save plant', 'names': []}, 'Say “Save plant” on the form'))

    def test_a_common_word_names_nothing(self) -> None:
        self.assertIsNone(self.because({'kind': 'look', 'what': 'Add', 'names': ['Add', 'add-button']}, 'Add a unit test for the store'))
        self.assertIsNone(self.because({'kind': 'text', 'what': 'Home', 'was': 'Start', 'now': 'Home', 'names': []}, 'Make the home page faster'))

    def test_what_goes_must_be_said_to_go(self) -> None:
        self.assertIsNone(self.because({}, 'Fix the total of the cart', 'The total was wrong.'))
        self.assertTrue(self.because({}, 'Tidy', 'Removes the total from the cart.'))
        self.assertIsNone(self.because({}, 'Remove the banner', 'The total is right now.'))

    def test_nobody_asks_for_a_fault(self) -> None:
        for kind in answer.FAULTS:
            self.assertIsNone(self.because({'kind': kind}, 'Remove the total, crash and all'))
        self.assertIsNone(self.because({'kind': 'look', 'says': 'It can hardly be seen any more: it has nearly the colour of its ground.'}, 'A new colour for the total'))
        self.assertTrue(self.because({'kind': 'look', 'says': 'Another colour in it.'}, 'A new colour for the total'))
        self.assertIsNone(self.because({'kind': 'timing', 'what': 'Cart', 'names': ['Total']}, 'Round the total'))
        self.assertTrue(self.because({'kind': 'timing', 'what': 'Total', 'names': ['Total']}, 'Slower animation of the total'))

    def test_a_template_and_an_empty_box_ask_for_nothing(self) -> None:
        self.assertIsNone(self.because({}, 'x', '<!-- remove the total -->\n- [ ] remove the total\n<!-- remove the total'))

    def test_a_new_line_brings_its_value(self) -> None:
        new = lambda what, x, y: difference(kind='new', what=what, says='It is new.', was='', names=[what], before=None, after=[x, y, 80, 20])
        a = [{'differences': [new('Ready at', 20, 400), new('Ten past nine', 200, 401), new('Call button', 320, 400), new('undefined', 20, 460)]}]
        asked.sort(a, 'Say when it is ready', 'A line "Ready at" on the page of the cart.')
        self.assertEqual([d['group'] for d in a[0]['differences']], ['asked', 'asked', 'surprise', 'surprise'])

    def test_everything_named_hides_nothing(self) -> None:
        a = [{'differences': [difference()]}]
        asked.sort(a, 'Remove Total', '')
        self.assertEqual((a[0]['differences'][0]['group'], a[0]['differences'][0]['because']), ('asked', 'Remove Total'))


class Evidence(Folder):
    def refused(self, why: str, *more: str) -> None:
        rc, err = self.say('page', *more)
        self.assertEqual(rc, 2, err)
        self.assertRegex(err, why)
        self.assertFalse((self.out / 'verdict.json').exists())

    def test_what_was_changed_afterwards_is_refused(self) -> None:
        number = self.put(said(differences=[difference()]))
        flow = self.evidence / 'flows/01-flow'
        whole = (flow / 'review.json').read_text()
        (flow / 'review.json').write_text(whole.replace('"surprise"', '"restless"'))
        self.refused('review.json was changed')
        (flow / 'review.json').write_text(whole)
        (flow / 'pictures/a1.png').write_bytes(GREY)
        self.refused('a1.png was changed')
        (flow / 'pictures/a1.png').unlink()
        self.refused('a1.png is missing')
        (flow / 'pictures/a1.png').write_bytes(DARK)
        (flow / 'pictures/more.png').write_bytes(DARK)
        self.refused('more.png is not in the list')
        (flow / 'pictures/more.png').unlink()
        self.assertEqual(self.say('page', '--number', number)[0], 0)
        (self.out / 'verdict.json').unlink()
        self.refused('not the evidence', '--number', '0' * 64)

    def test_a_link_out_of_the_folder_is_refused(self) -> None:
        self.put(said())
        (self.evidence / 'flows/01-flow/pictures/b0.png').unlink()
        (self.evidence / 'flows/01-flow/pictures/b0.png').symlink_to('/etc/passwd')
        self.refused('is a link')

    def test_an_answer_that_does_not_fit_is_refused(self) -> None:
        base = said(differences=[difference()])
        for why, change in (
                ('has the format', {'format': 'frostline.review-answer/9'}), ('no list', {'differences': 'none'}), ('no object', {'differences': [None]}),
                ('a screen that is not there', {'differences': [difference(screen=7)]}), ('no box', {'differences': [difference(before=[1, 2])]}),
                ('which app', {'after': {}}), ('no screens', {'screens': [], 'differences': []}), ('how large', {'points': None}),
                ('has the name', {'screens': [{'title': 'x', 'before': '../../from.json', 'after': None}], 'differences': []})):
            with self.subTest(why=why):
                (self.evidence / 'flows/01-flow/pictures').mkdir(parents=True, exist_ok=True)
                for n in range(3):
                    for k in 'ab':
                        (self.evidence / 'flows/01-flow/pictures' / ('%s%d.png' % (k, n))).write_bytes(GREY)
                (self.evidence / 'flows/01-flow/review.json').write_text(json.dumps({**base, **change}))
                (self.evidence / answer.FROM).write_text('{}')
                answer.seal(self.evidence)
                self.refused(why)

    def test_a_stop_of_the_new_app_is_told_when_the_answer_forgot_it(self) -> None:
        stop = {'side': 'after', 'screen': 1, 'step': 'tap Log out', 'why': 'step', 'says': 'x'}
        for differences in ([], [difference(group='restless', kind='stopped')]):
            self.put(said(differences=differences, stopped=stop))
            told = self.verdict()
            self.assertEqual((told['verdict'], told['told'][0]['says']), ('stopped', 'It stopped at “tap Log out”, and the old one goes on.'))
            self.assertIn('**The new app gets no further', self.comment())

    def test_an_unknown_group_is_shown_and_not_set_aside(self) -> None:
        self.put(said(differences=[difference(group='fine'), difference(id='d2', kind='gremlin')]))
        self.assertEqual(self.verdict()['surprises'], 2)

    def test_flows_of_two_builds_are_no_answer(self) -> None:
        self.put(said(), {**said(), 'after': {'app': 'c' * 64}})
        self.refused('not all played with one new app')

    def test_another_app_than_the_one_that_was_given(self) -> None:
        self.put(said(after={'app': NEW, 'files': 'sha256:' + 'c' * 64, 'plays': 2, 'kept': []}), came={'after': {'files': 'd' * 64}})
        self.refused('the new app that was played is not the one that was given')


class Page(Folder):
    def test_pictures_are_named_by_their_sum_and_the_same_is_kept_once(self) -> None:
        self.put(said(differences=[difference()], motions=[
            {'screen': 1, 'what': 'Cart', 'group': 'same', 'before': {'glide_ms': 200, 'settles_ms': 300, 'frames': [[0, 'pictures/b0.png'], [16.7, 'pictures/b1.png']]},
             'after': {'glide_ms': 200, 'settles_ms': 300, 'frames': [[0, 'pictures/a0.png'], [16.7, 'pictures/a1.png']]}}]))
        self.verdict()
        there = {p.name for p in (self.out / 'page/pictures').iterdir()}
        self.assertEqual(there, {answer.sum_of(GREY) + '.png', answer.sum_of(DARK) + '.png'})
        text = (self.out / 'page/index.html').read_text()
        data = json.loads(text.split('id="data">')[1].split('</script>')[0])
        self.assertEqual([s['differs'] for s in data['flows'][0]['screens']], [[], ['f1-d1'], []])
        self.assertEqual(data['flows'][0]['screens'][0]['before'], data['flows'][0]['screens'][0]['after'])
        self.assertEqual(len(data['flows'][0]['moves']['1']['before']), 2)
        self.assertEqual(data['first'], 'f1-d1')
        self.assertIn('Pages that these flows do not open', text)
        self.assertNotRegex(text, r'(?:src|href)="(?!https://github\.com/o/r|pictures/)')

    def test_it_says_when_nothing_is_signed(self) -> None:
        self.put(said())
        self.verdict()
        text = (self.out / 'page/index.html').read_text()
        self.assertIn('This evidence is not signed', text)
        self.assertNotRegex(text, r'(?i)verified')
        signer = 'o/r/.github/workflows/app-review.yml@refs/heads/main'
        self.put(said(), came={'repository': 'o/r', 'signer': signer})   # the evidence says of itself that it is signed: that counts for nothing
        self.verdict()
        self.assertIn('This evidence is not signed', (self.out / 'page/index.html').read_text())
        self.assertEqual(self.say('page', '--signer', signer)[0], 0)
        self.assertIn('--signer-workflow o/r/.github/workflows/app-review.yml --source-ref refs/heads/main --predicate-type', (self.out / 'page/index.html').read_text())

    def test_no_answer_takes_the_place_of_an_older_one(self) -> None:
        self.assertEqual(say.main(['none', '--out', str(self.out), '--head', 'a' * 40, '--why', 'the app did not start <b>']), 0)
        self.assertEqual((self.out / 'comment.md').read_text(), '### No answer for `aaaaaaaaaaaa`\nthe app did not start \\<b\\>\n\nThis says nothing about the change, good or bad.\n')


class Flash(Folder):
    def test_the_picture_of_a_flash_is_the_one_that_is_shown(self) -> None:
        self.put(said(differences=[difference(id='d1', kind='flash', what='A flash on the way to “Cart”', says='Another picture stands there.', after=[0, 0, 402, 874], before=None,
                                              shown='pictures/way.png'), difference(id='d2')]))
        (self.evidence / 'flows/01-flow/pictures/way.png').write_bytes(picture(3))
        answer.seal(self.evidence)
        text = self.comment(title='A flash on the way to the cart')   # nobody asks for one
        self.assertEqual(text.count('See it'), 2, text)               # it has a line of its own, with its own pair
        self.assertEqual(len(list((self.out / 'pairs').iterdir())), 2)
        self.say('page')
        html = (self.out / 'page/index.html').read_text()
        self.assertIn(answer.sum_of(picture(3)), html)
        self.assertIn('After, for a moment', html)


class DeadButton(Folder):
    def test_it_is_shown_on_the_screen_after_the_tap(self) -> None:
        self.put(said(differences=[difference(kind='noeffect', what='Pay', says='Tapping it does nothing now.', before=[16, 700, 120, 20], after=[16, 700, 120, 20])]))
        changed = png.read(GREY)
        png.frame(changed, (100, 400, 40, 30), (0, 0, 0), 4)
        flow = self.evidence / 'flows/01-flow'
        (flow / 'pictures/b2.png').write_bytes(GREY)
        (flow / 'pictures/a2.png').write_bytes(png.write(changed))
        d = answer.load(flow)['differences'][0]
        self.assertEqual((d['screen'], d['look']), (1, {'screen': 2, 'before': [96, 396, 48, 38], 'after': [96, 396, 48, 38]}))
        answer.seal(self.evidence)
        self.assertIn('On “Cart”', self.comment())   # the button's own page


class Told(Folder):
    def test_a_page_that_two_flows_pass_counts_once(self) -> None:
        self.put(said('One', [difference()]), said('Two', [difference(kind='moved', group='moved', screen=2, screens=[2])], ('Welcome', 'Search', 'Settings')))
        number, came, answers = answer.evidence(self.evidence)
        r = tell.result(answers, came)
        self.assertEqual((sorted(r.same_pages), r.moved_pages), (['Search', 'Welcome'], ['Settings']))
        self.assertEqual(tell.rest_of_it(r), 'Nothing else changed on 2 pages. On 1 more page things only moved.')

    def test_the_same_difference_in_two_flows_counts_once(self) -> None:
        self.put(said('One', differences=[difference()]), said('Two', differences=[difference(id='d7')]), said('Three', differences=[difference(id='d2', says='It is another.', kind='look')]))
        told = self.verdict()
        self.assertEqual((told['surprises'], [x['ref'] for x in told['told']]), (2, ['f1-d1', 'f3-d2']))
        html = (self.out / 'page/index.html').read_text()
        self.assertIn('and in 1 more flow', html)
        self.assertIn('f2-d7', html)      # its own flow still shows it

    def test_of_a_page_that_shifts_what_went_furthest_comes_first(self) -> None:
        moved = [difference(id='d%d' % i, kind='look', what='Row %d' % i, says='Higher.', before=[0, 100 * i, 50, 20], after=[0, 100 * i - (62 if i == 5 else 5), 50, 20]) for i in range(1, 7)]
        self.put(said(differences=moved))
        self.assertEqual([x['what'] for x in self.verdict()['told']][:2], ['Row 5', 'Row 1'])
        self.assertIn('3 more on this page', (self.out / 'page/index.html').read_text())

    def test_text_that_nobody_can_read_any_more_leads(self) -> None:
        faint = difference(id='d9', kind='look', what='4 things', says='“Total”, “Tax” and 2 more can hardly be seen any more: they have nearly the colour of their ground.', rounds=[1])
        looks = [difference(id='d%d' % i, kind='look', what='Row %d' % i, says='Another colour in it.') for i in range(1, 6)]
        self.put({**said(differences=[*looks, faint]), 'rounds': ['', 'dark']})
        self.assertEqual(self.verdict()['told'][0]['what'], '4 things')
        self.assertIn('can hardly be seen any more', self.comment().splitlines()[1])

    def test_another_page_is_not_told_as_gone(self) -> None:
        self.put(said(differences=[difference(what='Cart', says='Another screen comes here: “Welcome”, and not “Cart”.')]))
        self.assertIn('Another screen comes here', self.comment().splitlines()[1])

    def test_the_comment_says_how_many_flows_were_played(self) -> None:
        came = {'base_revision': '1' * 40, 'head_revision': '2' * 40, 'repo_url': 'https://github.com/o/r'}
        for of, want in ((12, ' · 1 of 12 flows · old'), (1, ' · 1 of 1 flow · old'), (0, ') · old'), ('many', ') · old')):
            self.put(said(), came={**came, 'flows': of})
            self.assertIn(want, self.comment().splitlines()[-2])

    def test_a_look_in_the_dark_says_so(self) -> None:
        self.put({**said(differences=[difference(rounds=[1])]), 'rounds': ['', 'dark']})
        self.assertIn('“Cart”, in the dark', self.comment().replace('\\', ''))


FLOW = 'appId: dev.example\nname: %s\n---\n- launchApp\n%s\n'


class Flows(Folder):
    def test_flows_are_found_and_parts_are_not(self) -> None:
        at = self.root / 'app/.maestro'
        (at / 'parts').mkdir(parents=True)
        (at / 'config.yaml').write_text('flows:\n  - "*"\n')
        (at / 'cart.yaml').write_text(FLOW % ('"The cart"', '- runFlow: parts/login.yaml\n- runFlow:\n    file: parts/link.yaml\n    env:\n      TO: cart\n- tapOn: Checkout'))
        (at / 'parts/link.yaml').write_text(FLOW % ('Open a link', '- openLink: shop://${TO}'))
        (at / 'parts/login.yaml').write_text(FLOW % ('Log in', '- tapOn: Sign in'))
        (at / 'settings.yaml').write_text(FLOW % ('Settings', '- tapOn: Settings'))
        found = flows.find(self.root / 'app', [])
        self.assertEqual([(f.name, f.shown) for f in found], [('The cart', '.maestro/cart.yaml'), ('Settings', '.maestro/settings.yaml')])
        self.assertEqual(flows.first(found, flows.words_of('x', '', '+++ b/src/SettingsScreen.tsx\n'))[0].name, 'Settings')
        self.assertEqual(flows.first(found, {})[0].name, 'The cart')
        last = flows.first(found, {})[-1]   # the change touches this flow's own file, wherever the project stands in the repository
        self.assertEqual(flows.first(found, {}, '+++ b/apps/mobile/%s\n' % last.shown)[0].name, last.name)
        with self.assertRaises(ValueError):
            flows.find(self.root / 'app', ['../../etc'])

    def test_a_flow_that_the_pull_request_changes_is_named(self) -> None:
        for side, step in (('old', 'Pay'), ('new', 'Skip')):
            (self.root / side / 'flows').mkdir(parents=True)
            (self.root / side / 'flows/pay.yaml').write_text(FLOW % ('Pay', '- tapOn: ' + step))
        found = flows.find(self.root / 'old', ['flows'])
        self.assertEqual(flows.changed(flows.patch(self.root / 'old', self.root / 'new'), found), ['flows/pay.yaml'])

    def test_a_change_reaches_the_pages_that_use_its_file(self) -> None:
        for app, files in {'js': {'src/format.ts': 'export const day = (d) => d.slice(4)', 'src/pages/Orders.tsx': 'import { day } from "../format"\nreturn <Text>Your deliveries</Text>',
                                  'src/pages/Help.tsx': 'import { x } from "../other"\nreturn <Text>Call us</Text>'},
                           'swift': {'App/Format.swift': 'enum Format { }', 'App/Orders.swift': 'Text("Your deliveries " + Format.day(d))', 'App/Help.swift': 'Text("Call us")'}}.items():
            root = self.root / app
            for name, source in {**files, 'flows/a.yaml': FLOW % ('Help', '- tapOn: "Call us"'), 'flows/b.yaml': FLOW % ('Orders', '- tapOn: "Your deliveries"')}.items():
                (root / name).parent.mkdir(parents=True, exist_ok=True)
                (root / name).write_text(source)
            change = '--- a/%s\n+++ b/%s\n+  // 5\n' % ((next(iter(files)),) * 2)
            found = flows.find(root, [])
            self.assertEqual([f.name for f in flows.first(found, flows.words_of('Tidy', '', change))][0], 'Help')
            self.assertEqual([f.name for f in flows.first(found, flows.words_of('Tidy', '', change, root))][0], 'Orders', app)

    def test_a_very_large_change_takes_no_time_from_the_flows(self) -> None:
        root = self.root / 'many'
        (root / 'src').mkdir(parents=True)
        for i in range(400):
            (root / 'src' / ('Page%d.swift' % i)).write_text('let a = "Hello"\n')
        began = time.monotonic()
        flows.words_of('t', 'b', '\n'.join('+++ b/app/src/Other%d.swift' % i for i in range(100_000)) + '\n+++ b/app/src/Page7.swift', root)
        self.assertLess(time.monotonic() - began, 8)

    def test_the_ending_of_a_word_does_not_matter(self) -> None:
        root = self.root / 'words'
        (root / 'flows').mkdir(parents=True)
        for name in ('Add', 'Water'):
            (root / 'flows' / (name + '.yaml')).write_text(FLOW % (name + ' a plant', '- tapOn: x'))
        self.assertEqual(flows.first(flows.find(root, []), flows.words_of('How a watering is stored', '', ''))[0].name, 'Water a plant')

    def test_a_map_becomes_flows_that_open_each_page_once(self) -> None:
        tap = lambda label: {'verb': 'tap', 'target': {'label': label}, 'point': [1, 1]}   # noqa: E731
        back = {'verb': 'key', 'key': 'back'}
        m = {'root': 'home', 'nodes': [{'key': k} for k in ('home', 'cart', 'pay', 'help')], 'edges': [
            {'from': 'home', 'to': 'cart', 'input': tap('Cart (2)')}, {'from': 'cart', 'to': 'home', 'input': back}, {'from': 'cart', 'to': 'pay', 'input': tap('Pay')},
            {'from': 'home', 'to': 'help', 'input': {'verb': 'tap', 'target': {'id': 'help-button'}}}, {'from': 'home', 'to': 'home', 'input': tap('Nothing')}]}
        made = flows.from_map(m, 'dev.example')
        self.assertEqual([name for name, _ in made], ['Open Cart (2), Pay and 1 more'])
        text = made[0][1]
        self.assertIn(r'- tapOn: "^Cart\\ \\(2\\)$"', text)
        self.assertRegex(text, r'(?s)Pay.*stopApp: true.*id: "\^help\\\\-button')   # there is no way back from the pay page: the app starts again
        m['edges'] += [{'from': 'home', 'to': 'n%d' % i, 'input': tap('N%d' % i)} for i in range(4)]
        m['nodes'] += [{'key': 'n%d' % i} for i in range(4)]
        made = flows.from_map(m, 'dev.example')
        self.assertEqual([name for name, _ in made], ['Open Cart (2), Pay and 2 more', 'Open N1, N2 and 1 more'])   # three starts are enough for one flow


class Frames(Folder):
    def test_pictures_between_start_and_end_come_from_the_recording(self) -> None:
        raw = io.BytesIO()
        shots = [picture(n) for n in (10, 20, 30, 40)]
        with tarfile.open(fileobj=raw, mode='w') as tar:
            rows = [{'i': i, 'present_ns': int(ms * 1e6)} for i, ms in enumerate((100, 1000, 1016.7, 5000))]
            for name, data in [('frames.json', json.dumps({'frames': rows}).encode()), *(('frames/%06d.png' % i, d) for i, d in enumerate(shots))]:
                info = tarfile.TarInfo(name)
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))
        ident = 'c' * 32
        side = {'recording': ident, 'starts_ms': 1000, 'ends_ms': 1020, 'frames': []}
        for sum_, name, want in ((answer.sum_of(raw.getvalue()), 'takes/one.tar', [0.0, 17.0, 33.7]), ('0' * 64, 'takes/one.tar', []),
                                 (answer.sum_of(raw.getvalue()), '../../../one.tar', [])):
            kept = [{'id': ident, 'sha256': sum_, 'file': name}]
            self.put(said(motions=[{'screen': 1, 'what': 'Cart', 'group': 'same', 'before': None, 'after': dict(side)}], after={'app': NEW, 'plays': 2, 'kept': kept}))
            flow = self.evidence / 'flows/01-flow'
            (flow / 'takes').mkdir(exist_ok=True)
            for place in (flow / 'takes/one.tar', self.root / 'one.tar'):
                place.write_bytes(raw.getvalue())
            frames.add(flow)
            self.assertEqual([ms for ms, _ in answer.load(flow)['motions'][0]['after']['frames']], want)


class TwoApps(Folder):
    """two apps, a project with three flows and a frostline that answers with one kept review"""
    FAKE = '''#!%s -I
import json, os, shutil, sys
from pathlib import Path
root = Path(%r)
args = sys.argv[1:]
with open(root / 'log', 'a') as f:
    f.write(' '.join(args) + '\\n')
if args == ['review']:
    print('{"cmd":"review","error":"usage","message":"a review takes two builds"}')
    sys.exit(2)
if args[0] == 'review':
    out, flow = Path(args[args.index('--out') + 1]), Path(args[args.index('--flow') + 1])
    if 'evalScript' in flow.read_text():
        print(json.dumps({'message': 'a flow command that review does not play: evalScript'}))
        sys.exit(2)
    if (root / 'broken').exists():
        sys.exit(1)
    if (root / 'slow').exists():
        import signal, time
        def asked(*_):
            (root / 'asked to stop').write_text('')
            sys.exit(1)
        signal.signal(signal.SIGINT, asked)
        (root / 'begun').write_text('')
        time.sleep(60)
    shutil.copytree(root / 'evidence-made/flows/01-flow', out)
elif 'review-map' in args:   # the crawler's phone does not start
    print(json.dumps({'ok': False, 'error': 'failed', 'message': 'no phone here'}))
    sys.exit(1)
elif args[0] == 'status':
    print(json.dumps({'shared_cache': {'ready': False}}))
else:
    print('{"ok": true}')
'''

    def setUp(self) -> None:
        super().setUp()
        self.put(said())
        self.evidence.rename(self.root / 'evidence-made')
        self.fake = self.root / 'frostline'
        self.fake.write_text(self.FAKE % (sys.executable, str(self.root)))
        self.fake.chmod(0o755)
        for name in ('Old', 'New'):
            (self.root / (name + '.app')).mkdir()
            (self.root / (name + '.app') / 'Info.plist').write_bytes(plistlib.dumps({'CFBundleIdentifier': 'dev.example'}))
        at = self.root / 'project/flows'
        at.mkdir(parents=True)
        for name, step in (('cart', '- tapOn: Cart'), ('odd', '- evalScript: x'), ('search', '- tapOn: Search')):
            (at / (name + '.yaml')).write_text(FLOW % (name.capitalize(), step))


class Play(TwoApps):
    def play(self, *more: str) -> tuple[int, dict]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            rc = play.main(['--before', str(self.root / 'Old.app'), '--after', str(self.root / 'New.app'), '--out', str(self.evidence), '--project', str(self.root / 'project'),
                            '--frostline', str(self.fake), '--from', 'repository=o/r', *more])
        return rc, json.loads(out.getvalue())

    def test_from_two_apps_to_sealed_evidence(self) -> None:
        rc, told = self.play()
        self.assertEqual((rc, told['ok'], told['flows']), (0, True, 2))
        self.assertEqual(told['not_looked'], ['the flow “Odd”: a flow command that review does not play: evalScript'])
        number, came, answers = answer.evidence(self.evidence, told['evidence'])
        self.assertEqual([(a['name'], a['steps']['file']) for a in answers], [('Cart', 'flows/cart.yaml'), ('Search', 'flows/search.yaml')])
        self.assertNotEqual(came['before']['files'], '')
        self.assertEqual(came['flows'], 3)
        self.assertGreater(told['timings']['memory_most_mb'], 0)
        log = (self.root / 'log').read_text()
        self.assertRegex(log, r'(?s)up settings.*wait --for cache-ready.*app add .*Old.app --name review-before-(\w{8}) .*review review-before-\1 review-after-\w{8} --flow')
        self.assertEqual(self.say('page')[0], 0)

    def test_an_apps_sum_is_the_one_that_anyone_makes_by_hand(self) -> None:
        app = self.root / 'MyApp.app'
        for name in ('Info.plist', 'a/b', 'a.b', 'a b', 'Z', 'é', 'back\\slash', '._left', 'a/.DS_Store'):
            (app / name).parent.mkdir(parents=True, exist_ok=True)
            (app / name).write_text(name)
        (app / 'link').symlink_to('a')
        by_hand = subprocess.run(['bash', '-c', answer.SUM_BY_HAND], cwd=self.root, capture_output=True, text=True, check=True, timeout=30)
        self.assertEqual(play.content(app), by_hand.stdout.split()[0])

    def test_a_change_of_colours_is_looked_at_in_the_dark_at_the_nearest_flow(self) -> None:
        change = self.root / 'change'
        for line, want in (("+  color: '#fff',", ['--dark']), ('+  fontSize: 17,', ['--large-text']), ('+  const x = 1', []), ('--- a/theme.ts', [])):
            change.write_text('--- a/src/Search.tsx\n+++ b/src/Search.tsx\n%s\n' % line)
            shutil.rmtree(self.evidence, ignore_errors=True)
            (self.root / 'log').unlink(missing_ok=True)
            self.play('--patch', str(change), '--at-once', '1')
            played = [x for x in (self.root / 'log').read_text().splitlines() if '--flow' in x]
            self.assertIn('search.yaml', played[0])
            self.assertEqual([[w for w in x.split() if w in ('--dark', '--large-text')] for x in played], [want, [], []], line)

    def test_when_the_time_is_up_the_rest_is_named(self) -> None:
        _, told = self.play('--minutes', '0', '--at-once', '1')
        self.assertEqual(told['flows'], 1)
        self.assertIn('2 flows, for want of time: Odd, Search', told['not_looked'])

    def test_when_no_flow_gets_through_in_the_old_app_the_crawler_looks_too(self) -> None:
        self.evidence = self.root / 'evidence-made'
        self.put(said(stopped={'side': 'before', 'screen': 0, 'step': 'the start', 'why': 'step', 'says': ''}))
        self.evidence = self.root / 'evidence'
        rc, told = self.play()
        self.assertEqual(rc, 0, told)
        self.assertIn('--device review-map', (self.root / 'log').read_text())   # this same frostline, not another one of the machine
        self.assertEqual(self.verdict()['verdict'], 'none')

    def test_a_cancelled_job_ends_the_review_it_began(self) -> None:
        (self.root / 'slow').write_text('')
        job = subprocess.Popen([sys.executable, '-I', str(HERE / 'pr/play.py'), '--before', str(self.root / 'Old.app'), '--after', str(self.root / 'New.app'),
                                '--out', str(self.evidence), '--project', str(self.root / 'project'), '--frostline', str(self.fake), '--at-once', '1'],
                               stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        with job:
            self.addCleanup(job.kill)
            end = time.monotonic() + 30
            while not (self.root / 'begun').exists() and time.monotonic() < end:
                time.sleep(0.02)
            job.terminate()
            out, _ = job.communicate(timeout=30)
        self.assertEqual((job.returncode, json.loads(out)['message']), (1, 'the job was stopped'))
        self.assertTrue((self.root / 'asked to stop').exists())
        self.assertEqual((self.root / 'log').read_text().count('review review-before-'), 1)

    def test_no_answer_is_said_and_leaves_no_evidence(self) -> None:
        (self.root / 'broken').write_text('')
        rc, told = self.play()
        self.assertEqual((rc, told['ok']), (1, False))
        self.assertRegex(told['message'], '^none of the 3 flows gave an answer: ')
        self.assertFalse((self.evidence / answer.LIST).exists())


class Pictures(unittest.TestCase):
    def test_every_filter_reads_back(self) -> None:
        import struct
        import zlib
        p = png.Picture(5, 4, [bytearray((x * 40 + y * 7 + c * 3) & 255 for x in range(5) for c in range(3)) for y in range(4)])
        rows, above = [], bytes(15)
        for y, line in enumerate(p.rows):
            kind, out = y + 1, bytearray()
            for i, v in enumerate(line):
                a, b, c = (line[i - 3], above[i], above[i - 3]) if i >= 3 else (0, above[i], 0)
                near = min((abs(b - c), 0, a), (abs(a - c), 1, b), (abs(a + b - 2 * c), 2, c))[2]
                out.append((v - {1: a, 2: b, 3: (a + b) >> 1, 4: near}[kind]) & 255)
            rows.append(bytes([kind]) + out)
            above = bytes(line)
        chunk = lambda k, d: struct.pack('>I', len(d)) + k + d + struct.pack('>I', zlib.crc32(k + d))   # noqa: E731
        data = png.MAGIC + chunk(b'IHDR', struct.pack('>IIBBBBB', 5, 4, 8, 2, 0, 0, 0)) + chunk(b'IDAT', zlib.compress(b''.join(rows))) + chunk(b'IEND', b'')
        self.assertEqual(png.read(data).rows, p.rows)
        self.assertEqual(png.read(png.write(p)).rows, p.rows)
        for bad in (data[:60], b'GIF89a' + data, data[:16] + struct.pack('>II', 90000, 90000) + data[24:]):
            with self.assertRaises(png.Unreadable):
                png.read(bad)


if __name__ == '__main__':
    unittest.main()
