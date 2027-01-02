"""review/pr/moment.py: the one answer about a change. No device, no network."""
from __future__ import annotations

import json
import sys
import time
import unittest
from pathlib import Path

sys.path[:0] = [str(Path(__file__).resolve().parents[1] / 'pr'), str(Path(__file__).resolve().parent)]
import answer  # noqa: E402
import flows  # noqa: E402
import memory  # noqa: E402
import moment  # noqa: E402
from test_pr import FLOW, Folder, difference, said  # noqa: E402

MARKS = {'whole': True, 'marks': [{'id': 'p0', 'file': 'src/pay.tsx', 'line': 7, 'in': 'Pay', 'code': 'goBack()'}, {'id': 'p1', 'file': 'src/pay.tsx', 'line': 9, 'in': 'Empty', 'code': 'return null'}]}
RAN = [[], ['p0'], []]


def shop(*differences: dict, places: tuple = (), tapped: dict | None = None, **more: object) -> dict:
    """an answer of three pages; PLACES are (old, new) for each, as the app names them"""
    a = said(differences=differences, **more)
    for i, s in enumerate(a['screens']):
        old, new = places[i] if i < len(places) else ('/%d' % i, '/%d' % i)
        s['words'] = [['at:' + old, 'Pay'], ['at:' + new, 'Pay']]
        if i:
            s['by'] = tapped or {'label': 'Pay', 'frame': [16, 700, 370, 50], 'point': [201, 725]}
    return a


class Moment(Folder):
    def one(self, *answers: dict, marks: dict | None = None, known: memory.Known | None = None, title: str = 'Tidy', came: dict | None = None) -> dict:
        self.put(*answers, came=came)
        _, where, read = answer.evidence(self.evidence)
        return moment.moment(read, where, {'title': title}, marks, 'at:', known)

    def test_another_page_is_one_change_and_all_that_follows_belongs_to_it(self) -> None:
        late = [difference(id='d1', screen=1, screens=[1]), difference(id='d2', screen=2, screens=[2], what='Tax'), difference(id='d3', kind='new', screen=2, screens=[2], what='Help')]
        got = self.one(shop(*late, places=(('/', '/'), ('/home?section=wallet', '/support-chat'), ('/a', '/b'))))
        self.assertEqual((got['state'], len(got['changes'])), ('changed', 1))
        m = got['changes'][0]
        self.assertEqual((m['kind'], m['step'], m['says']), ('place', 1, 'After “Pay” the new version goes to Support chat. The old one goes to Wallet.'))
        self.assertEqual((m['act']['label'], m['act']['point'], m['part']), ('Pay', [201.0, 725.0], {'before': None, 'after': None}))
        self.assertEqual((m['before']['place'], m['after']['picture']), ('/home?section=wallet', 'flows/01-flow/pictures/a1.png'))
        self.assertEqual(m['with'], ['“Total” is gone.', '“Tax” is gone.', '“Help” is new.'])

    def test_a_change_that_never_ran_is_said_and_nothing_else(self) -> None:
        got = self.one({**shop(difference()), 'ran': [[], [], []]}, marks=MARKS)
        self.assertEqual((got['state'], got['changes'], got['reached']['yes'], got['reached']['known']), ('not_reached', [], False, True))
        self.assertEqual([x['in'] for x in got['reached']['never']], ['Pay', 'Empty'])
        self.assertEqual(got['set_aside'][0]['why'], 'nothing that the change wrote had run before it')

    def test_a_change_that_ran_in_part_is_not_called_looked_at(self) -> None:
        got = self.one({**shop(), 'ran': RAN}, marks=MARKS)
        self.assertEqual((got['state'], got['reached']['ran'], [x['in'] for x in got['reached']['never']]), ('part', 1, ['Empty']))
        self.assertEqual(self.one({**shop(), 'ran': [[], ['p0', 'p1'], []]}, marks=MARKS)['state'], 'same')

    def test_words_that_the_steps_miss_on_a_full_page_do_not_stop_a_person(self) -> None:
        stop = {'side': 'after', 'step': 'openUrl shop:///pay', 'why': 'step', 'says': '“Total” is not on the screen.', 'on_screen': [], 'screen': 1}
        def page(new: list[str], *more: dict) -> dict:
            a = shop(difference(id='d1', screen=1, screens=[1]), *more, stopped=stop)
            a['screens'][1]['words'] = [['at:/1', 'Total', 'Pay', 'Card'], ['at:/1', *new]]
            return a
        got = self.one(page(['Sum', 'Pay', 'Card']))
        self.assertEqual((got['state'], got['changes'][0]['kind'], got['changes'][0]['says']), ('changed', 'gone', '“Total” is gone.'))
        for broken in (page([]), page(['Sum', 'Pay', 'Card'], difference(id='d2', screen=1, screens=[1], what='Total button'))):   # an empty page; a button that is gone
            self.assertEqual(self.one(broken)['changes'][0]['kind'], 'stuck')

    def test_both_stopped_is_not_the_old_version_alone(self) -> None:
        a = shop(stopped={'side': 'before', 'step': 'tap Pay', 'why': 'step', 'says': 'no “Pay”', 'screen': 2, 'on_screen': []})
        ran = {'ran': [[], ['p0', 'p1'], []]}
        got = self.one({**a, **ran}, marks=MARKS)
        self.assertEqual((got['changes'], got['reached']['stopped']['side'], got['state']), ([], 'both', 'part'))
        self.assertEqual(self.one({**a, **ran}, {**shop(name='Other'), **ran}, marks=MARKS)['state'], 'same')   # other steps got to their end
        self.assertEqual(self.one({**a, **ran}, {**shop(name='Other'), 'ran': [[], [], []]}, marks=MARKS)['state'], 'part')   # and never ran it

    def test_a_place_that_uses_the_change_is_not_the_change(self) -> None:
        marks = {'whole': True, 'marks': [{**MARKS['marks'][0], 'why': 'uses PRICES'}]}
        got = self.one({**shop(), 'ran': RAN}, marks=marks)
        self.assertEqual((got['state'], got['reached']['uses']), ('part', True))
        marks['marks'][0]['why'] = 'changed'
        self.assertEqual(self.one({**shop(), 'ran': RAN}, marks=marks)['state'], 'same')

    def test_what_comes_and_goes_and_is_what_the_change_is_about_is_told(self) -> None:
        d = difference(kind='look', group='restless', what='In cart', names=['In cart'], says='It looks different.', screen=1, screens=[1])
        a = {**shop(d, {**d, 'id': 'd2', 'what': 'Night out', 'names': ['Night out']}), 'ran': RAN}
        got = self.one(a, marks=MARKS, title='fix: the In cart badge never blanks')
        self.assertEqual((got['changes'], [x['what'] for x in got['sometimes']]), ([], ['“In cart”: It looks different.']))
        self.assertEqual(self.one({**a, 'ran': [[], [], ['p0']]}, marks=MARKS, title='fix: the In cart badge never blanks')['sometimes'], [])

    def test_the_old_version_that_ends_is_said_to_end(self) -> None:
        a = shop(stopped={'side': 'before', 'step': 'openUrl shop:///week', 'why': 'crash', 'says': 'it exited', 'screen': 1, 'on_screen': []})
        a['screens'][2]['before'] = None
        self.assertEqual(self.one(a)['changes'][0]['says'], 'The old version ends by itself at “openUrl shop:///week”. The new one goes on.')

    def test_a_name_that_did_not_fit_is_not_one_that_never_ran(self) -> None:
        got = self.one({**shop(difference()), 'ran': [['x1', 'x2', '...'], [], []]}, marks=MARKS)
        self.assertEqual((got['state'], got['reached']['known'], len(got['changes'])), ('changed', False, 1))
        self.assertIn('which changed places ran: the app named more than an answer holds', got['not_checked'])

    def test_an_app_that_nobody_hears_has_not_said_that_nothing_ran(self) -> None:
        deaf, heard = {**shop(difference()), 'ran': [[], [], []]}, {**shop(difference()), 'ran': [['on'], ['on'], ['on']]}
        got = self.one(deaf, marks={**MARKS, 'sign': 'on'})
        self.assertEqual((got['state'], got['reached']['known'], len(got['changes'])), ('changed', False, 1))
        self.assertIn('which changed places ran: nothing was heard from the app', got['not_checked'])
        got = self.one(heard, marks={**MARKS, 'sign': 'on'})
        self.assertEqual((got['state'], got['reached']['known'], got['reached']['ran']), ('not_reached', True, 0))

    def test_what_shows_before_the_change_ran_is_not_its_doing(self) -> None:
        first, then = difference(id='d1', screen=0, screens=[0], what='A toast', kind='new'), difference(id='d2')
        got = self.one({**shop(first, then), 'ran': RAN}, marks=MARKS)
        self.assertEqual([m['says'] for m in got['changes']], ['“Total” is gone.'])
        self.assertEqual([x['what'] for x in got['set_aside']], ['“A toast” is new.'])
        self.assertEqual((got['reached']['ran'], got['reached']['never'][0]['code']), (1, 'return null'))
        # when some of the change could not be marked nobody knows what ran first, so it is told
        self.assertEqual(len(self.one({**shop(first, then), 'ran': RAN}, marks={**MARKS, 'whole': False})['changes']), 2)

    def test_it_ran_and_nothing_differs(self) -> None:
        self.assertEqual(self.one({**shop(), 'ran': [[], ['p0', 'p1'], []]}, marks=MARKS)['state'], 'same')
        self.assertEqual(self.one(shop())['reached']['known'], False)

    def test_the_words_of_a_flow_are_no_label(self) -> None:
        a = shop(places=(('/', '/'), ('/a', '/b')), tapped={'label': '', 'frame': None, 'point': [38, 84]})
        a['screens'][1]['into'] = 'tap pay-button-id'
        m = self.one(a)['changes'][0]
        self.assertEqual((m['act']['label'], m['says']), ('', 'Here the new version goes to B. The old one goes to A.'))

    def test_the_worst_comes_first_and_the_same_on_two_paths_is_one(self) -> None:
        end = {'side': 'after', 'step': 'tap Pay', 'why': 'step', 'says': 'no “Paid” there', 'screen': 2, 'on_screen': []}
        got = self.one(shop(difference(kind='moved', group='moved', says='Higher.')), shop(difference(kind='text', was='Old', now='New')), shop(difference(kind='text', was='Old', now='New'), name='Other'), shop(stopped=end))
        self.assertEqual(([m['kind'] for m in got['changes']], got['state']), (['stuck', 'text', 'moved'], 'broke'))
        self.assertEqual(got['changes'][1]['also'], ['Other'])
        self.assertEqual(got['reached']['stopped']['step'], 2)

    def test_a_path_that_only_the_new_version_has(self) -> None:
        a = shop(stopped={'side': 'before', 'step': 'tap Pay', 'why': 'step', 'says': 'no “Pay”', 'screen': 1, 'on_screen': []})
        a['screens'][2]['before'] = None
        m = self.one(a)['changes'][0]
        self.assertEqual((m['kind'], m['step']), ('only_new', 1))

    def test_a_picture_that_differs_in_no_way_with_a_name_is_set_aside(self) -> None:
        got = self.one(shop(difference(kind='look', says='It looks different.')))
        self.assertEqual((got['state'], got['set_aside'][0]['why']), ('same', 'only a picture differs, and nothing says how'))


class Memory(Folder):
    def read(self, *differences: dict) -> dict:
        self.put(shop(*differences))
        return answer.evidence(self.evidence)[2][0]

    def test_a_habit_of_the_old_version_is_known_the_third_time(self) -> None:
        toast, now = difference(kind='new', group='restless', what='Offer 12'), time.time()
        here = self.root / 'memory'
        for n, want in ((1, None), (2, 'in 2 earlier runs')):
            memory.add(here, self.read(toast), now - 86400 * n)
            self.assertEqual(memory.Known(here, now).times(self.read(), {**self.read(difference(kind='gone', what='Offer 3'))['differences'][0]}), want)
        known = memory.Known(here, now)
        self.assertIsNone(known.times(self.read(), self.read(difference(kind='crash', what='Offer 3'))['differences'][0]))
        self.assertIsNone(memory.Known(here, now + 86400 * 40).times(self.read(), self.read(difference(kind='new', what='Offer 3'))['differences'][0]))
        got = Moment.one(self, shop(difference(kind='new', what='Offer 3')), known=known)   # type: ignore[arg-type]
        self.assertEqual((got['state'], got['set_aside'][0]['why']), ('same', 'it has come and gone by itself on the old version in 2 earlier runs'))

    def test_what_only_the_new_version_did_once_is_not_learned(self) -> None:
        here = self.root / 'memory'
        for _ in range(3):
            memory.add(here, self.read(difference(kind='new', group='restless', once=True)))
        self.assertEqual([json.loads(p.read_text()) for p in here.iterdir()], [{}])


class Added(Folder):
    def test_the_flows_a_pull_request_brings(self) -> None:
        for side, names in (('old', ('pay',)), ('new', ('pay', 'refund', 'unrelated'))):
            (self.root / side / 'flows').mkdir(parents=True)
            for n in names:
                (self.root / side / 'flows' / (n + '.yaml')).write_text(FLOW % (n, '- tapOn: x'))
        patch = '--- /dev/null\n+++ b/apps/shop/flows/refund.yaml\n--- a/apps/shop/flows/pay.yaml\n+++ b/apps/shop/flows/pay.yaml\n'
        self.assertEqual([f.name for f in flows.added(self.root / 'new', flows.find(self.root / 'old', []), patch)], ['refund'])


if __name__ == '__main__':
    unittest.main()
